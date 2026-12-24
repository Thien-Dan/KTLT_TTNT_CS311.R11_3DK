"""Durable, idempotent chat turns; model work stays off HTTP/UI threads."""

import hashlib
import json
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict

from agent.conversation import (
    SECRET,
    ConversationAgent,
    ConversationCancelled,
    SnapshotIndex,
)
from agent.intent import classify_intent, discuss_intent
from agent.review_output import AnalysisFailure
from agent.state import TokenUsage
from rag.query import words

PROCESS = uuid.uuid4().hex
ACTIVE = ("queued", "running")


class ConversationConflict(ValueError):
    pass


class ConversationService:
    def __init__(self, host, engine=None, intent_engine=None):
        self.host, self.engine = host, engine
        self.intent_engine = intent_engine if intent_engine is not None else discuss_intent if engine is not None else None
        self.owner = uuid.uuid4().hex
        self.stops, self.lock = {}, threading.RLock()
        self.executor = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="review-chat"
        )
        with self.db() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS review_conversations (
                    thread_id TEXT PRIMARY KEY, diff TEXT NOT NULL, sha256 TEXT NOT NULL,
                    source TEXT NOT NULL, github_pr TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS conversation_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL,
                    request_id TEXT NOT NULL, message TEXT NOT NULL, intent TEXT NOT NULL,
                    status TEXT NOT NULL, answer TEXT, error TEXT, progress TEXT,
                    owner TEXT NOT NULL, process TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(thread_id,request_id));
                CREATE INDEX IF NOT EXISTS chat_thread_order ON conversation_turns(thread_id,id);
                CREATE TABLE IF NOT EXISTS deleted_review_sessions (
                    thread_id TEXT PRIMARY KEY, deleted_at TEXT DEFAULT CURRENT_TIMESTAMP);
            """)
            conn.execute(
                "UPDATE conversation_turns SET status='interrupted',error=? WHERE process<>? AND status IN ('queued','running')",
                (
                    "Máy chủ đã khởi động lại trước khi câu trả lời hoàn tất. Bạn có thể gửi lại câu hỏi.",
                    PROCESS,
                ),
            )

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.host.db_path, timeout=20)
        conn.row_factory = sqlite3.Row
        conn.create_function("py_casefold", 1, lambda s: s.casefold() if isinstance(s, str) else "")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def prepare(self, *, diff="", source=None, github_pr=None, thread_id=None):
        thread_id = thread_id or f"review-{uuid.uuid4().hex[:12]}"
        sha = hashlib.sha256(diff.encode()).hexdigest()
        source = source or {"kind": "general", "label": "Cuộc thảo luận mới"}
        encoded = json.dumps(source, sort_keys=True, ensure_ascii=False)
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute('SELECT 1 FROM deleted_review_sessions WHERE thread_id=?',(thread_id,)).fetchone():
                raise ConversationConflict('Phiên này đã bị xóa. Hãy tạo cuộc trò chuyện mới.')
            old = conn.execute(
                "SELECT * FROM review_conversations WHERE thread_id=?", (thread_id,)
            ).fetchone()
            if old:
                if old["sha256"] != sha or old["source"] != encoded:
                    raise ConversationConflict(
                        "Mã phiên đã gắn với một bản thay đổi khác."
                    )
                return thread_id
            conn.execute(
                "INSERT INTO review_conversations(thread_id,diff,sha256,source,github_pr) VALUES(?,?,?,?,?)",
                (
                    thread_id,
                    diff,
                    sha,
                    encoded,
                    json.dumps(github_pr) if github_pr else None,
                ),
            )
        return thread_id

    def draft(self, thread_id):
        with self.db() as conn:
            row = conn.execute(
                "SELECT * FROM review_conversations WHERE thread_id=?", (thread_id,)
            ).fetchone()
        return self.decode_snapshot(row) if row else None

    @staticmethod
    def decode_snapshot(row):
        return {
            "thread_id": row["thread_id"],
            "diff": row["diff"],
            "sha256": row["sha256"],
            "source": json.loads(row["source"]),
            "github_pr": json.loads(row["github_pr"]) if row["github_pr"] else None,
        }

    def snapshot(self, thread_id):
        if self.is_deleted(thread_id):
            raise ValueError('Phiên đã bị xóa.')
        existing = self.draft(thread_id)
        if existing:
            return existing
        state = self.host.saved_state(thread_id)
        if not state:
            raise ValueError("Không tìm thấy phiên thảo luận.")
        self.prepare(
            diff=state.get("diff", ""),
            source=state.get("review_source")
            or {"kind": "patch", "label": "Bản vá đã phân tích"},
            github_pr=state.get("github_pr"),
            thread_id=thread_id,
        )
        return self.draft(thread_id)

    def is_deleted(self, thread_id):
        with self.db() as conn:
            return bool(conn.execute('SELECT 1 FROM deleted_review_sessions WHERE thread_id=?',(thread_id,)).fetchone())

    def metadata(self, snapshot):
        return {
            "thread_id": snapshot["thread_id"],
            "sha256": snapshot["sha256"],
            "source": snapshot["source"],
            "has_snapshot": bool(snapshot["diff"]),
            "file_count": len(SnapshotIndex(snapshot["diff"]).blocks),
        }

    @staticmethod
    def decode_turn(row):
        return {
            key: row[key]
            for key in (
                "id",
                "request_id",
                "message",
                "intent",
                "status",
                "error",
                "progress",
                "created_at",
            )
        } | {"answer": json.loads(row["answer"]) if row["answer"] else None}

    def history(self, thread_id, before=None, limit=30):
        snapshot = self.snapshot(thread_id)
        with self.db() as conn:
            rows = conn.execute(
                "SELECT * FROM conversation_turns WHERE thread_id=? AND id<? ORDER BY id DESC LIMIT ?",
                (thread_id, before or 9223372036854775807, limit + 1),
            ).fetchall()
        return {
            "snapshot": self.metadata(snapshot),
            "turns": [self.decode_turn(row) for row in reversed(rows[:limit])],
            "has_more": len(rows) > limit,
        }

    def search_history(self, thread_id, query, *, before, limit=3):
        """Bounded lexical recall, isolated by session and current turn boundary."""
        self.snapshot(thread_id)
        if not isinstance(query, str) or not query.strip() or len(query) > 160 or not 1 <= limit <= 3:
            raise ValueError('Truy vấn lịch sử không hợp lệ.')
        identifiers = [word for word in words(query) if '_' in word and word.isidentifier()]
        stop = {'tôi','bạn','của','trong','phiên','trước','quy','ước','nhắc','lại','đúng','đã','nêu','lịch','sử','đầu','thì','với','không','the','and'}
        terms = list(dict.fromkeys(t.casefold() for t in (identifiers or [word for word in words(query) if len(word) >= 3]) if t.casefold() not in stop))[:8]
        if not terms:
            return []
        score = '+'.join("(instr(py_casefold(message || ' ' || COALESCE(answer,'')),?)>0)" for _ in terms)
        with self.db() as conn:
            rows = conn.execute(
                f"SELECT *,({score}) AS relevance FROM conversation_turns WHERE thread_id=? AND id<? AND status IN ('completed','failed') AND ({score})>0 ORDER BY relevance DESC,id ASC LIMIT ?",
                (*terms,thread_id,before,*terms,limit)).fetchall()
        return [self.decode_turn(row) for row in rows]

    def submit(self, thread_id, *, message, request_id, intent="auto"):
        if (
            not isinstance(message, str)
            or not message.strip()
            or len(message) > 6000
            or SECRET.search(message)
        ):
            raise ValueError(
                "Câu hỏi cần 1–6000 ký tự và không được chứa khóa truy cập. Dùng ô kết nối riêng cho mã GitHub."
            )
        if intent not in ("auto", "discuss", "review"):
            raise ValueError("Chế độ gửi không hợp lệ.")
        if self.host._closed:
            raise ValueError("Dịch vụ đã đóng.")
        snapshot = self.snapshot(thread_id)
        with self.db() as conn:
            old = conn.execute(
                "SELECT * FROM conversation_turns WHERE thread_id=? AND request_id=?",
                (thread_id, request_id),
            ).fetchone()
        if old:
            if (
                old["message"] != message
                or intent != "auto"
                and intent != old["intent"]
            ):
                raise ConversationConflict("Mã gửi lại không khớp câu hỏi ban đầu.")
            return self.decode_turn(old)
        view = self.host.get_session(thread_id)
        review = intent == 'review'
        if review and (not snapshot['diff'] or view.status != 'draft'):
            raise ConversationConflict('Chỉ bắt đầu phân tích với bản thay đổi mới đã đính kèm.')
        if not review and self.engine is None and self.intent_engine is None and not self.host.config.api_key:
            raise ValueError('Chưa cấu hình khóa mô hình để trả lời câu hỏi.')
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute('SELECT 1 FROM deleted_review_sessions WHERE thread_id=?',(thread_id,)).fetchone():
                raise ConversationConflict('Phiên đã bị xóa. Hãy tạo cuộc trò chuyện mới.')
            old = conn.execute(
                "SELECT * FROM conversation_turns WHERE thread_id=? AND request_id=?",
                (thread_id, request_id),
            ).fetchone()
            if old:
                if (
                    old["message"] != message
                    or intent != "auto"
                    and old["intent"] != intent
                ):
                    raise ConversationConflict("Mã gửi lại không khớp câu hỏi ban đầu.")
                return self.decode_turn(old)
            if conn.execute(
                "SELECT 1 FROM conversation_turns WHERE thread_id=? AND status IN ('queued','running')",
                (thread_id,),
            ).fetchone():
                raise ConversationConflict(
                    "Trợ lý đang trả lời câu hỏi trước. Chờ hoàn tất hoặc dừng câu trả lời đó."
                )
            cursor = conn.execute(
                "INSERT INTO conversation_turns(thread_id,request_id,message,intent,status,owner,process) VALUES(?,?,?,?,?,?,?)",
                (
                    thread_id,
                    request_id,
                    message,
                    intent,
                    "queued",
                    self.owner,
                    PROCESS,
                ),
            )
            conn.execute(
                "UPDATE review_conversations SET updated_at=CURRENT_TIMESTAMP WHERE thread_id=?",
                (thread_id,),
            )
            turn_id = cursor.lastrowid
        stop = threading.Event()
        with self.lock:
            self.stops[turn_id] = stop
        activity=(*self.host._activity_key(thread_id),turn_id)
        with self.host._activity_lock:
            deleted=self.is_deleted(thread_id)
            if not deleted:
                self.host._active_chats.add(activity)
        if deleted:
            with self.lock:
                self.stops.pop(turn_id,None)
            raise ConversationConflict('Phiên đã bị xóa.')
        def release_activity(_):
            with self.host._activity_lock:
                self.host._active_chats.discard(activity)
        try:
            future=self.executor.submit(self.run, thread_id, turn_id, stop)
            future.add_done_callback(release_activity)
        except RuntimeError:
            with self.lock:
                self.stops.pop(turn_id, None)
            release_activity(None)
            self.update(
                turn_id,
                status="failed",
                error="Dịch vụ đã đóng; hãy gửi lại sau khi kết nối.",
            )
        return self.turn(thread_id, turn_id)

    def turn(self, thread_id, turn_id):
        self.snapshot(thread_id)
        with self.db() as conn:
            row = conn.execute(
                "SELECT * FROM conversation_turns WHERE thread_id=? AND id=?",
                (thread_id, turn_id),
            ).fetchone()
        if not row:
            raise ValueError("Không tìm thấy lượt trao đổi.")
        return self.decode_turn(row)

    def update(self, turn_id, *, force=False, **values):
        allowed = {"status", "answer", "error", "progress", "intent"}
        assert values.keys() <= allowed
        with self.db() as conn:
            conn.execute(
                "UPDATE conversation_turns SET "
                + ",".join(key + "=?" for key in values)
                + ",updated_at=CURRENT_TIMESTAMP WHERE id=?"
                + ("" if force else " AND status IN ('queued','running')"),
                (*values.values(), turn_id),
            )

    def run(self, thread_id, turn_id, stop):
        def cancelled():
            return (
                stop.is_set() or self.turn(thread_id, turn_id)["status"] == "cancelled"
            )

        routing_usage = TokenUsage()
        try:
            if cancelled():
                return
            self.update(
                turn_id, status="running", progress="Đang đọc ngữ cảnh cuộc trò chuyện"
            )
            current = self.turn(thread_id, turn_id)
            snapshot = self.snapshot(thread_id)
            route = 'review' if current['intent'] == 'review' else 'discuss'
            view = self.host.get_session(thread_id)
            if current['intent'] == 'auto':
                decision, routing_usage = classify_intent(current['message'], asdict(view), self.host.config, self.intent_engine)
                if cancelled():
                    raise ConversationCancelled(routing_usage)
                route = decision.action
            if route == 'review' and (not snapshot['diff'] or view.status != 'draft'):
                raise ConversationConflict('Chỉ bắt đầu phân tích với bản thay đổi mới đã đính kèm.')
            if route == 'pause' and view.status not in {'running', 'pause_requested'}:
                raise ConversationConflict('Chỉ tạm dừng được phiên đang phân tích.')
            if route == 'resume' and view.status != 'paused':
                raise ConversationConflict('Chỉ tiếp tục được phiên đã tạm dừng.')
            if route == 'retry' and (view.complete or not view.file_coverage or view.status not in {'incomplete', 'awaiting_review', 'failed'}):
                raise ConversationConflict('Chưa có phần thiếu có thể thử lại hoặc phiên đang chạy.')
            self.update(turn_id, intent=route)
            if route in {'pause', 'resume', 'retry'}:
                action = {'pause': self.host.pause, 'resume': self.host.resume_processing, 'retry': self.host.retry_incomplete}[route]
                try:
                    action(thread_id)
                except ValueError as exc:
                    raise ConversationConflict(str(exc)) from exc
                answer = {'answer': {'pause': 'Đã yêu cầu tạm dừng sau bước đang xử lý.',
                                     'resume': 'Đã tiếp tục phần phân tích đang chờ.',
                                     'retry': 'Đã yêu cầu phân tích lại các phần chưa hoàn tất.'}[route],
                          'system_action': route + '_requested', 'citations': [], 'token_usage': {}}
            elif route == "review":
                self.host.start_conversation_review(thread_id, current["message"])
                answer = {
                    "answer": "Đã bắt đầu phân tích bản thay đổi theo yêu cầu của bạn.",
                    "citations": [],
                    "suggestions": [],
                    "suggested_edits": [],
                    "system_action": "review_started",
                    "token_usage": {},
                }
            else:
                with self.db() as conn:
                    rows = conn.execute(
                        "SELECT * FROM conversation_turns WHERE thread_id=? AND id<? AND status='completed' ORDER BY id DESC LIMIT 20",
                        (thread_id, turn_id),
                    ).fetchall()
                history = [self.decode_turn(row) for row in reversed(rows)]
                view = asdict(self.host.get_session(thread_id))
                agent = ConversationAgent(
                    config=self.host.config,
                    retriever=self.host.retriever,
                    llm_engine=self.engine,
                    github_client=self.host.github_client,
                    history_reader=lambda before, limit: self.history(thread_id, before=min(before or turn_id, turn_id), limit=limit),
                    history_search=lambda query, limit: self.search_history(thread_id, query, before=turn_id, limit=limit),
                )
                answer = agent.answer(
                    snapshot=snapshot,
                    review=view,
                    intent=route,
                    question=current["message"],
                    history=history,
                    turn_id=f"{thread_id}_{turn_id}",
                    cancelled=cancelled,
                    progress=lambda message: self.update(turn_id, progress=message),
                )
            if cancelled() and route != "review":
                raise ConversationCancelled(
                    TokenUsage.model_validate(answer["token_usage"])
                )
            spent = TokenUsage.model_validate(answer.get('token_usage') or {})
            spent.add(routing_usage.prompt_tokens, routing_usage.completion_tokens)
            answer['token_usage'] = spent.model_dump()
            self.update(
                turn_id,
                status="completed",
                answer=json.dumps(answer, ensure_ascii=False),
                progress=None,
            )
        except ConversationCancelled as exc:
            self.update(
                turn_id,
                force=True,
                status="cancelled",
                error="Đã dừng trả lời. Kết quả phân tích không thay đổi.",
                answer=json.dumps({"token_usage": exc.token_usage.model_dump()}),
                progress=None,
            )
        except Exception as exc:  # noqa: BLE001 -- never serialize provider requests/credentials
            message = (
                str(exc)
                if isinstance(exc, (AnalysisFailure, ConversationConflict))
                else "Chưa trả lời được câu hỏi. Kiểm tra kết nối mô hình hoặc thử câu hỏi cụ thể hơn."
            )
            usage = exc.token_usage.model_copy() if isinstance(exc, AnalysisFailure) else TokenUsage()
            usage.add(routing_usage.prompt_tokens, routing_usage.completion_tokens)
            self.update(
                turn_id,
                status="failed",
                error=message,
                answer=json.dumps({"token_usage": usage.model_dump()}),
                progress=None,
            )
        finally:
            with self.lock:
                self.stops.pop(turn_id, None)

    def cancel(self, thread_id, turn_id):
        turn = self.turn(thread_id, turn_id)
        if turn["status"] not in ACTIVE:
            return turn
        if turn["intent"] == "review":
            raise ConversationConflict(
                "Dùng nút tạm dừng phân tích; dừng câu trả lời không hủy lượt phân tích."
            )
        with self.lock:
            stop = self.stops.get(turn_id)
            if stop:
                stop.set()
        self.update(
            turn_id, status="cancelled", error="Đã dừng trả lời.", progress=None
        )
        return self.turn(thread_id, turn_id)

    def close(self, wait=True):
        with self.lock:
            for stop in self.stops.values():
                stop.set()
        with self.db() as conn:
            conn.execute(
                "UPDATE conversation_turns SET status='cancelled',error=? WHERE owner=? AND status IN ('queued','running')",
                ("Kết nối đã đóng trước khi câu trả lời hoàn tất.", self.owner),
            )
        self.executor.shutdown(wait=wait, cancel_futures=True)
