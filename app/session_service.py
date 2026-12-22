"""SQLite-backed review sessions; background workers never call Streamlit APIs."""

import hashlib
import json
import os
import re
import sqlite3
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from agent.checkpointer import DEFAULT_DB_PATH, get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.logger import AgentLogger
from agent.presentation_vi import review_summary_vi
from agent.review_policy import display_scope
from agent.severity import normalize_severity
from agent.workflow import (
    DEFAULT_TASK_DESCRIPTION,
    Analyzer,
    HumanDecision,
    LLMEngine,
    ReviewWorkflow,
    can_reopen_pr_review,
)
from app.review import validate_diff
from github_integration.tools import publish_accepted_issues
from tools.rag_tools import KnowledgeRetrieverTool

THREAD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")


class SessionBusyError(ValueError):
    pass


@dataclass
class SessionView:
    thread_id: str
    status: str
    issues: list[dict[str, Any]] = field(default_factory=list)
    knowledge: list[dict[str, Any]] = field(default_factory=list)
    completed_files: list[str] = field(default_factory=list)
    skipped_files: list[dict[str, str]] = field(default_factory=list)
    budget_stop: str | None = None
    total_files: int = 0
    summary: str = ""
    token_usage: dict[str, int] = field(default_factory=dict)
    complete: bool = True
    unsupported_count: int = 0
    verdict: str | None = None
    report: str | None = None
    error: str | None = None
    github_pr: dict[str, Any] | None = None
    multi_agent_findings: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    review_source: dict[str, Any] = field(default_factory=dict)
    published_comments: list[dict[str, Any]] = field(default_factory=list)
    attempted_files: list[str] = field(default_factory=list)
    file_coverage: dict[str, dict] = field(default_factory=dict)
    review_revision: int = 0
    approval_deadline: str | None = None
    can_reopen_pr_review: bool = False


@dataclass
class _Job:
    pause: threading.Event = field(default_factory=threading.Event)
    future: Future | None = None
    error: str | None = None


def validate_thread_id(thread_id: str) -> str:
    value = thread_id.strip()
    if not THREAD_ID.fullmatch(value):
        raise ValueError("Thread ID cần 1–80 ký tự: chữ, số, dấu gạch ngang hoặc gạch dưới.")
    return value


def build_decision(issues: list[dict], choices: list[str], fixes: list[str], *,
                   reviewer: str, comment: str = "", merge_blocked: bool | None = None,
                   reject_all: bool = False) -> HumanDecision:
    """Translate issue-level UI choices without changing issue indices."""
    if len(choices) != len(issues) or len(fixes) != len(issues):
        raise ValueError("Danh sách quyết định không khớp các issue đang chờ duyệt.")
    if not reviewer.strip():
        raise ValueError("Vui lòng nhập tên người duyệt.")
    updates = []
    for index, (choice, fix) in enumerate(zip(choices, fixes, strict=True)):
        if choice == "Dismiss":
            updates.append({"index": index, "dismiss": True})
        elif choice == "Edit":
            if not fix.strip() and not reject_all:
                raise ValueError(f"Khuyến nghị sửa cho issue {index + 1} không được để trống.")
            updates.append({"index": index, "suggested_fix": fix.strip()})
        elif choice != "Accept":
            raise ValueError("Quyết định không hợp lệ.")
    return HumanDecision(action="reject" if reject_all else ("edit" if updates else "approve"),
                         updates=[] if reject_all else updates, reviewer=reviewer.strip(),
                         comment=comment.strip(), merge_blocked=merge_blocked)


class ReviewSessionService:
    """One process owns jobs; checkpoints remain resumable after process restart.

    This is a local/shared-workspace application, not an authenticated multi-tenant
    service. Duplicate operations for the same thread are rejected in this process.
    """

    _activity_lock=threading.RLock()
    _active_reviews: ClassVar[dict[tuple[str,str],_Job]]={}
    _active_chats: ClassVar[set[tuple[str,str,int]]]=set()

    def _activity_key(self, thread_id):
        return (os.path.normcase(str(Path(self.db_path).resolve())),thread_id)

    def _review_active(self, activity_key):
        job=self._active_reviews.get(activity_key)
        return bool(job and (job.future is None or not job.future.done()))

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH, *, config: AgentConfig | None = None,
                 llm_engine: LLMEngine | None = None, analyzer: Analyzer | None = None,
                 repo_root: str = ".", max_workers: int = 2, publisher=None, github_client=None,
                 trace_roles: tuple[str, ...] = (), conversation_engine=None, intent_engine=None) -> None:
        self.db_path = str(db_path)
        self.config = config or AgentConfig()
        self.llm_engine = llm_engine
        self.analyzer = analyzer
        self.repo_root = repo_root
        self.github_client = github_client
        self.trace_roles = trace_roles
        self.retriever = KnowledgeRetrieverTool()
        self.publisher = publisher if publisher is not None else (
            publish_accepted_issues if os.getenv("GITHUB_TOKEN") else None)
        self._lock = threading.RLock()
        self._jobs: dict[str, _Job] = {}
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="code-review")
        self._closed = False
        self._translations_vi = {}
        # Initialize the database before a sidebar read or a queued job.
        saver = get_sqlite_checkpointer(self.db_path)
        saver.conn.close()
        from app.conversation_service import ConversationService
        self.conversations = ConversationService(self, engine=conversation_engine, intent_engine=intent_engine)

    def saved_state(self, thread_id):
        thread_id = validate_thread_id(thread_id)
        if self.conversations.is_deleted(thread_id):
            return {}
        with self._workflow() as workflow:
            return dict(workflow.graph.get_state(workflow._config(thread_id)).values or {})

    def prepare_conversation(self, *, diff='', source=None, github_pr=None, thread_id=None):
        thread_id = validate_thread_id(thread_id or f'review-{uuid.uuid4().hex[:12]}')
        if diff:
            diff = validate_diff(diff)
            if not diff.startswith('diff --git '):
                raise ValueError('Bản thay đổi cần ở định dạng unified git diff.')
        with self._lock:
            if self._closed:
                raise ValueError('Dịch vụ đã đóng.')
            if self.saved_state(thread_id):
                self.conversations.snapshot(thread_id)
            return self.conversations.prepare(diff=diff, source=source, github_pr=github_pr, thread_id=thread_id)

    def start_conversation_review(self, thread_id, instruction):
        snapshot = self.conversations.snapshot(thread_id)
        return self.start(snapshot['diff'], thread_id=thread_id, task_description=instruction,
                          review_source=snapshot['source'], github_pr=snapshot['github_pr'])

    @contextmanager
    def _workflow(self):
        # A reader or worker owns its own connection; never share one connection
        # between the render thread and a graph that is writing checkpoints.
        saver = get_sqlite_checkpointer(self.db_path)
        try:
            yield ReviewWorkflow(checkpointer=saver, config=self.config, llm_engine=self.llm_engine,
                                 analyzer=self.analyzer, repo_root=self.repo_root, retriever=self.retriever,
                                 publisher=self.publisher, github_client=self.github_client)
        finally:
            saver.conn.close()

    def _check_live_config(self) -> None:
        if (self.analyzer is None and self.llm_engine is None
                and (not self.config.api_key or self.config.api_key == "your_deepseek_api_key_here")):
            raise ValueError("Cần cấu hình DEEPSEEK_API_KEY trong .env để chạy review với LLM.")

    def is_running(self, thread_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(thread_id)
            return bool(job and job.future and not job.future.done())

    def _submit(self, thread_id: str, diff: str | None = None, *,
                task_description: str = DEFAULT_TASK_DESCRIPTION, pause_after_files: int | None = None,
                github_pr: dict[str, Any] | None = None, review_source: dict | None = None, retry_missing: bool = False) -> None:
        if self._closed:
            raise ValueError("Dịch vụ review đã dừng.")
        if self.is_running(thread_id):
            raise ValueError("Phiên này đang xử lý; không thể chạy trùng.")
        activity_key=self._activity_key(thread_id)
        job = _Job()
        with self._activity_lock:
            if self._review_active(activity_key):
                raise ValueError('Phiên đang xử lý ở một kết nối khác.')
            if self.conversations.is_deleted(thread_id):
                raise ValueError('Phiên đã bị xóa.')
            self._active_reviews[activity_key]=job
        self._jobs[thread_id] = job

        def process():
            try:
                if self.conversations.is_deleted(thread_id):
                    return
                with self._workflow() as workflow:
                    if diff is not None:
                        def pause_signal(state):
                            if job.pause.is_set():
                                return True
                            if pause_after_files is None:
                                return False
                            return len(state.get("completed_files", [])) >= pause_after_files
                        workflow.start(diff, thread_id=thread_id, pause_signal=pause_signal,
                                       skip_empty_review=not bool(github_pr),
                                       continue_on_file_error=True,
                                       task_description=task_description, github_pr=github_pr, review_source=review_source)
                    elif retry_missing:
                        workflow.retry_incomplete(thread_id, pause_signal=job.pause.is_set)
                    else:
                        workflow.resume_processing(thread_id, pause_signal=job.pause.is_set)
            except Exception as exc:  # noqa: BLE001 -- isolate worker failures from the UI thread
                # Provider messages may contain request data. UI gets only a safe
                # diagnostic; durable successful nodes remain available to retry.
                with self._lock:
                    job.error = f"Xử lý gặp lỗi ({type(exc).__name__}). Kiểm tra cấu hình và checkpoint trước khi thử lại."

        def release_activity(_):
            with self._activity_lock:
                if self._active_reviews.get(activity_key) is job:
                    self._active_reviews.pop(activity_key,None)
        try:
            job.future = self._executor.submit(process)
            job.future.add_done_callback(release_activity)
        except RuntimeError:
            self._jobs.pop(thread_id, None)
            release_activity(None)
            raise

    def start(self, diff: str, *, thread_id: str | None = None,
              task_description: str = DEFAULT_TASK_DESCRIPTION, pause_after_files: int | None = None,
              github_pr: dict[str, Any] | None = None, review_source: dict | None = None) -> str:
        diff = validate_diff(diff)
        thread_id = validate_thread_id(thread_id or f"review-{uuid.uuid4().hex[:12]}")
        if pause_after_files is not None and pause_after_files < 1:
            raise ValueError("Số file trước khi tạm dừng phải lớn hơn 0.")
        self._check_live_config()
        with self._lock:
            if self.conversations.is_deleted(thread_id):
                raise ValueError('Phiên đã bị xóa. Hãy tạo cuộc trò chuyện mới.')
            if thread_id in self._jobs:
                raise ValueError("Thread ID đã tồn tại; mở lại phiên hoặc chọn ID mới.")
            with self._workflow() as workflow:
                if workflow.graph.get_state(workflow._config(thread_id)).values:
                    raise ValueError("Thread ID đã tồn tại; mở lại phiên hoặc chọn ID mới.")
            draft = self.conversations.draft(thread_id)
            if draft and (draft['diff'] != diff or draft['github_pr'] != github_pr or draft['source'] != (review_source or {})):
                raise ValueError('Không thể thay bản thay đổi đã gắn với cuộc thảo luận.')
            self._submit(thread_id, diff, task_description=task_description,
                         pause_after_files=pause_after_files, github_pr=github_pr, review_source=review_source)
        return thread_id

    def pause(self, thread_id: str) -> None:
        with self._lock:
            if not self.is_running(thread_id):
                raise ValueError("Chỉ có thể tạm dừng phiên đang xử lý.")
            self._jobs[thread_id].pause.set()

    def resume_processing(self, thread_id: str) -> None:
        thread_id = validate_thread_id(thread_id)
        self._check_live_config()
        with self._lock:
            if self.is_running(thread_id):
                raise ValueError("Phiên này đang xử lý; không thể chạy trùng.")
            view = self.get_session(thread_id)
            if view.status != "paused":
                raise ValueError("Chỉ Resume phiên tạm dừng; phiên chờ duyệt cần gửi quyết định HITL.")
            self._submit(thread_id)

    def retry_incomplete(self, thread_id: str) -> None:
        thread_id = validate_thread_id(thread_id)
        self._check_live_config()
        with self._lock:
            view = self.get_session(thread_id)
            if view.status not in {'incomplete', 'awaiting_review', 'failed'} or view.complete or not view.file_coverage:
                raise ValueError('Phiên chưa có phần thiếu có thể phân tích lại.')
            self._submit(thread_id, retry_missing=True)

    def review(self, thread_id: str, decision: HumanDecision) -> SessionView:
        thread_id = validate_thread_id(thread_id)
        with self._lock:
            if self.is_running(thread_id):
                raise ValueError("Chờ phiên xử lý xong trước khi gửi quyết định.")
            with self._workflow() as workflow:
                workflow.resume(thread_id, decision)
            return self.get_session(thread_id)

    def get_session(self, thread_id: str) -> SessionView:
        thread_id = validate_thread_id(thread_id)
        if self.conversations.is_deleted(thread_id):
            raise ValueError('Không tìm thấy phiên với Thread ID này.')
        with self._lock:
            job = self._jobs.get(thread_id)
            running = self.is_running(thread_id)
            requested = bool(job and job.pause.is_set())
            job_error = job.error if job else None
        with self._workflow() as workflow:
            state = workflow.graph.get_state(workflow._config(thread_id)).values
            if not state:
                if running or job_error:
                    status = "pause_requested" if requested and running else (
                        "running" if running else "failed")
                    return SessionView(thread_id, status, error=job_error)
                draft = self.conversations.draft(thread_id)
                if draft:
                    from agent.conversation import SnapshotIndex
                    return SessionView(thread_id, 'draft', complete=False,
                        total_files=len(SnapshotIndex(draft['diff']).blocks),
                        summary='Đã lưu bản thay đổi để thảo luận; chưa chạy phân tích toàn bộ.' if draft['diff'] else 'Cuộc thảo luận chưa đính kèm bản thay đổi.',
                        review_source=draft['source'], github_pr=draft['github_pr'])
                raise ValueError("Không tìm thấy phiên với Thread ID này.")
            result = workflow.get_result(thread_id)
            state = display_scope(state)
        return SessionView(thread_id=thread_id,
                           status=("pause_requested" if requested else "running") if running else result.status,
                           issues=[dict(row, severity=normalize_severity(row.get('severity', 'minor')),
                                        confidence=row.get('confidence')) for row in result.issues], knowledge=state.get("knowledge", []),
                           completed_files=result.completed_files, total_files=result.total_files,
                           attempted_files=result.attempted_files, file_coverage=result.file_coverage,
                           review_revision=result.review_revision,
                           approval_deadline=result.approval_deadline,
                           can_reopen_pr_review=(not running and result.status in {'completed', 'incomplete'}
                                                and can_reopen_pr_review(state)),
                           skipped_files=state.get("skipped_files", []),
                           budget_stop=state.get('budget_stop'),
                           summary=review_summary_vi(state), token_usage=state.get("token_usage", {}),
                           complete=state.get("analysis_complete", True),
                           unsupported_count=state.get("unsupported_count", 0), verdict=result.verdict,
                           report=result.report, error=job_error or result.error,
                           github_pr=state.get("github_pr"),
                           multi_agent_findings=state.get("multi_agent_findings", {}),
                           review_source=state.get("review_source", {}), published_comments=state.get("published_comments", []))

    def finish_empty_review(self, thread_id: str) -> SessionView:
        thread_id = validate_thread_id(thread_id)
        with self._lock:
            if self.is_running(thread_id):
                raise ValueError('Phiên vẫn đang phân tích; chưa thể hoàn tất.')
            with self._workflow() as workflow:
                workflow.finish_empty_review(thread_id)
            return self.get_session(thread_id)

    def open_pr_review(self, thread_id: str) -> SessionView:
        thread_id = validate_thread_id(thread_id)
        with self._lock:
            if self.is_running(thread_id):
                raise ValueError('Phiên vẫn đang phân tích; chưa thể mở duyệt.')
            with self._workflow() as workflow:
                workflow.open_pr_review(thread_id)
            return self.get_session(thread_id)

    def translate_findings_vi(self, thread_id: str):
        from agent.translation import translate_findings
        view = self.get_session(thread_id)
        prose = [(issue['description'], issue.get('suggested_fix') or '') for issue in view.issues]
        digest = hashlib.sha256(json.dumps(prose, ensure_ascii=False).encode()).hexdigest()
        with self._lock:
            if digest in self._translations_vi:
                return self._translations_vi[digest]
        translated = translate_findings(self.config, view.issues)
        with self._lock:
            if len(self._translations_vi) >= 32:
                self._translations_vi.pop(next(iter(self._translations_vi)))
            self._translations_vi[digest] = translated
        return translated

    def list_sessions(self, limit: int = 100) -> list[SessionView]:
        # SqliteSaver does not expose distinct thread listing. Only IDs are read
        # here; graph state/result interpretation stays in ReviewWorkflow.
        with closing(sqlite3.connect(self.db_path)) as conn:
            rows = conn.execute("SELECT thread_id, MAX(checkpoint_id) AS latest FROM checkpoints "
                                "WHERE checkpoint_ns = '' GROUP BY thread_id ORDER BY latest DESC LIMIT ?",
                                (limit,)).fetchall()
        with self._lock:
            active_ids = [key for key in self._jobs if self.is_running(key)]
        with self.conversations.db() as conn:
            drafts = conn.execute('SELECT thread_id FROM review_conversations ORDER BY updated_at DESC, rowid DESC LIMIT ?', (limit,)).fetchall()
        ids = list(dict.fromkeys(active_ids + [row[0] for row in drafts] + [row[0] for row in rows]))[:limit]
        views = []
        for thread_id in ids:
            try:
                views.append(self.get_session(thread_id))
            except (ValueError, KeyError):
                # Pre-Phase-2/non-review checkpoints are not UI review sessions.
                continue
        return views

    def get_trace(self, thread_id: str) -> list[dict[str, Any]]:
        thread_id = validate_thread_id(thread_id)
        records = [record for path in self._trace_paths(thread_id).values()
                   for record in AgentLogger.load_trace(str(path))]
        return sorted(records, key=lambda record: record.get("timestamp", ""))[-100:]

    def delete_session(self, thread_id: str) -> None:
        """Delete only this workspace's session; running work must finish first."""
        thread_id=validate_thread_id(thread_id)
        with self._lock, self.conversations.lock, self._activity_lock:
            if self.conversations.is_deleted(thread_id):
                return
            self.get_session(thread_id)
            activity_key=self._activity_key(thread_id)
            if self.is_running(thread_id) or self._review_active(activity_key):
                raise SessionBusyError('Phiên đang phân tích. Hãy tạm dừng và chờ xử lý dừng trước khi xóa.')
            if any(key[:2]==activity_key for key in self._active_chats):
                raise SessionBusyError('Trợ lý vẫn đang xử lý câu trả lời. Hãy chờ xử lý dừng trước khi xóa.')
            with self.conversations.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                turns=conn.execute('SELECT id,status FROM conversation_turns WHERE thread_id=?',(thread_id,)).fetchall()
                if any(row['status'] in ('queued','running') or row['id'] in self.conversations.stops for row in turns):
                    raise SessionBusyError('Trợ lý vẫn đang xử lý câu trả lời. Hãy dừng trả lời và chờ hoàn tất trước khi xóa.')
                conn.execute('INSERT INTO deleted_review_sessions(thread_id) VALUES(?)',(thread_id,))
                for table in ('writes','checkpoints','conversation_turns','review_conversations'):
                    conn.execute(f'DELETE FROM {table} WHERE thread_id=?',(thread_id,))
            self._jobs.pop(thread_id,None)
            from agent.specialist_cache import SpecialistCache
            owner = getattr(self.analyzer, '__self__', None)
            if owner is not None and hasattr(owner, 'cache'):
                owner.cache.delete_thread(thread_id)
            costs = Path(self.config.log_dir) / 'analysis_costs.db'
            if costs.exists():
                SpecialistCache(costs).delete_thread(thread_id)
            paths=list(self._trace_paths(thread_id).values())
            paths.append(Path(self.config.log_dir)/f'graph_{thread_id}_scan.jsonl')
            paths.extend(Path(self.config.log_dir)/f'chat_{thread_id}_{row["id"]}.jsonl' for row in turns)
            for path in paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    # A diagnostic file held by another reader must not restore
                    # a deleted session or turn a successful DB deletion into 500.
                    continue

    def _trace_paths(self, thread_id: str) -> dict[str, Path]:
        thread_id = validate_thread_id(thread_id)
        root = Path(self.config.log_dir)
        return {"main": root / f"graph_{thread_id}.jsonl", **{
            role: root / f"graph_{thread_id}_{role}.jsonl" for role in self.trace_roles}}

    def validate_trace_cursor(self, positions: dict) -> None:
        if (not isinstance(positions, dict) or set(positions) - {"main", *self.trace_roles}
                or any(type(offset) is not int or offset < 0 for offset in positions.values())):
            raise ValueError("Invalid trace cursor")

    def get_trace_since(self, thread_id: str, positions: dict[str, int]):
        """Read complete appended JSONL lines; cursors are byte offsets per role.

        A partial last line remains unread until its newline arrives. Cursor
        snapshots accompany each record for EventSource reconnection.
        """
        self.validate_trace_cursor(positions)
        cursor = dict(positions)
        for source, path in self._trace_paths(thread_id).items():
            if not path.exists():
                continue
            with path.open("rb") as trace:
                offset = cursor.get(source, 0)
                trace.seek(offset if offset <= path.stat().st_size else 0)
                while True:
                    line = trace.readline()
                    if not line or not line.endswith(b"\n"):
                        break
                    cursor[source] = trace.tell()
                    try:
                        record = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if isinstance(record, dict):
                        yield dict(record, trace_source=source), dict(cursor)

    def wait_for_idle(self, thread_id: str, timeout: float = 10) -> None:
        """Join a submitted job for deterministic tests or application shutdown."""
        with self._lock:
            future = self._jobs[thread_id].future
        if future:
            future.result(timeout=timeout)

    def close(self, *, wait: bool = True) -> None:
        with self._lock:
            self._closed = True
            for job in self._jobs.values():
                job.pause.set()
        self._executor.shutdown(wait=wait, cancel_futures=True)
        self.conversations.close(wait=wait)
