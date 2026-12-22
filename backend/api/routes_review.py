"""Review endpoints: start review, get status, submit human decision, pause/resume, SSE trace."""

import asyncio
import base64
import hashlib
import json
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from agent.workflow import HumanDecision, IssueUpdate
from app.review import fetch_pr_snapshot, parse_pr_url
from app.session_service import ReviewSessionService, SessionBusyError, SessionView
from backend.api.deps import get_github_client, get_session_service
from backend.api.routes_github import github_error
from backend.github_selection import GitHubSelection, resolve_selection
from github_integration.github_client import GitHubMCPClient
from pr_tools.client import MCPGitHubClient

router = APIRouter(prefix="/reviews", tags=["reviews"])
SessionDependency = Annotated[ReviewSessionService, Depends(get_session_service)]
GitHubDependency = Annotated[GitHubMCPClient | None, Depends(get_github_client)]

_TERMINAL_STATUSES = frozenset({"completed", "failed", "awaiting_review", "paused", "incomplete"})
_EVENT_TYPE_MAP: dict[str, str] = {
    "session_start": "session_start",
    "step": "step",
    "thought": "thought",
    "action": "action",
    "observation": "observation",
    "guardrail_stop": "guardrail_stop",
    "final_answer": "final_answer",
    "error": "error",
    "node": "node",
    "arbitration": "arbitration",
}


def _require_session(svc, thread_id):
    try:
        return svc.get_session(thread_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


def _mcp_repo_scope(svc, github_pr) -> str | None:
    if not github_pr or not isinstance(svc.github_client, MCPGitHubClient):
        return None
    try:
        return svc.github_client.repo_scope(github_pr["owner"], github_pr["repo"])
    except ValueError:
        return None


def _can_publish_pr(svc, github_pr) -> bool:
    if not github_pr or svc.publisher is None:
        return False
    if isinstance(svc.github_client, MCPGitHubClient):
        return _mcp_repo_scope(svc, github_pr) == "read_write"
    return True


def _cursor_id(positions):
    return base64.urlsafe_b64encode(json.dumps(positions, separators=(",", ":")).encode()).decode()


class StartReviewRequest(BaseModel):
    """Request payload to start a new code review session."""

    diff: str | None = Field(
        default=None,
        description="Unified git diff hoặc patch text cần review.",
    )
    github_selection: GitHubSelection | None = None
    expected_diff_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    pr_url: str | None = Field(
        default=None,
        description=(
            "GitHub PR URL để tự động tải diff (ví dụ: https://github.com/owner/repo/pull/42). "
            "Yêu cầu GITHUB_TOKEN trong .env cho private repo."
        ),
        examples=["https://github.com/octocat/Hello-World/pull/1"],
    )
    thread_id: str | None = Field(default=None, description="Thread ID tuỳ chọn.")
    task_description: str | None = Field(default=None, description="Hướng dẫn review tuỳ chọn.")
    pause_after_files: int | None = Field(default=None, description="Tạm dừng sau N files.", ge=1)

    def model_post_init(self, __context: Any, /) -> None:
        if not self.diff and not self.pr_url and not self.github_selection:
            raise ValueError("Phải cung cấp 'diff' (patch text) hoặc 'pr_url' (GitHub PR URL).")
        if sum(bool(value) for value in (self.diff, self.pr_url, self.github_selection)) != 1:
            raise ValueError("Chỉ cung cấp một trong 'diff' hoặc 'pr_url', không dùng cả hai.")


class StartReviewResponse(BaseModel):
    """Response returned when a review session starts successfully."""

    thread_id: str
    status: str
    message: str = "Review started successfully."


class SessionSummary(BaseModel):
    """Summary view of a review session."""

    thread_id: str
    status: str
    completed_files: list[str]
    total_files: int
    verdict: str | None
    issues_count: int
    error: str | None


class SessionDetail(BaseModel):
    """Detailed state and findings of a review session."""

    thread_id: str
    status: str
    issues: list[dict[str, Any]]
    knowledge: list[dict[str, Any]]
    completed_files: list[str]
    skipped_files: list[dict[str, str]] = Field(default_factory=list)
    budget_stop: str | None = None
    attempted_files: list[str] = Field(default_factory=list)
    file_coverage: dict[str, dict] = Field(default_factory=dict)
    review_revision: int = 0
    total_files: int
    summary: str
    token_usage: dict[str, int]
    complete: bool
    unsupported_count: int
    verdict: str | None
    report: str | None
    error: str | None
    multi_agent_findings: dict[str, list[dict[str, Any]]] | None = None
    github_pr: dict[str, Any] | None = None
    review_source: dict[str, Any] = Field(default_factory=dict)
    published_comments: list[dict[str, Any]] = Field(default_factory=list)
    publishing_available: bool = False
    mcp_repo_scope: str | None = None
    can_reopen_pr_review: bool = False
    approval_deadline: str | None = None


class IssueUpdatePayload(BaseModel):
    index: int | None = Field(default=None, ge=0)
    finding_id: str | None = None
    dismiss: bool = False
    severity: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1, strict=True, allow_inf_nan=False)
    category: str | None = None
    description: str | None = None
    suggested_fix: str | None = None
    suggestion: str | None = Field(default=None, max_length=16000)


class HumanDecisionRequest(BaseModel):
    action: Literal["approve", "reject", "edit"] = Field(..., description="'approve' | 'reject' | 'edit'")
    reviewer: str = Field(default="human", description="Tên người duyệt")
    comment: str = Field(default="", description="Ghi chú của reviewer")
    updates: list[IssueUpdatePayload] = Field(default_factory=list)
    merge_blocked: bool | None = Field(default=None, description="PR-only review recommendation; does not merge or block a PR on GitHub.")
    publish_to_github: bool = False
    github_review: Literal['COMMENT', 'REQUEST_CHANGES', 'APPROVE'] | None = None
    github_check: Literal['failure', 'success'] | None = None
    expected_revision: int | None = Field(default=None, ge=0)


class DecisionResponse(BaseModel):
    """Response returned after submitting a human-in-the-loop decision."""

    thread_id: str
    status: str
    verdict: str | None
    report: str | None


@router.post(
    "",
    response_model=StartReviewResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Bắt đầu một phiên review mới",
)
async def start_review(
    payload: StartReviewRequest,
    svc: SessionDependency,
    github: GitHubDependency,
) -> StartReviewResponse:
    diff_text = payload.diff
    github_pr = None
    review_source = {"kind": "patch", "label": "Patch review"}

    if payload.github_selection:
        if github is None:
            raise HTTPException(status_code=503, detail="GitHub client chưa sẵn sàng")
        try:
            snapshot = await resolve_selection(payload.github_selection, github)
            diff_text, github_pr = snapshot["diff"], snapshot["github_pr"]
            review_source = {"kind": payload.github_selection.kind, "label": snapshot["label"],
                             "sha256": snapshot["sha256"], "selection": snapshot["selection"],
                             "github_context": snapshot["github_context"]}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise github_error(exc) from exc

    if payload.pr_url:
        try:
            owner, repo, number = parse_pr_url(payload.pr_url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail='pr_url không đúng định dạng GitHub PR.') from exc
        if github is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="GitHub client chưa sẵn sàng. Kiểm tra GITHUB_TOKEN trong .env.",
            )
        try:
            diff_text, github_pr = await fetch_pr_snapshot(
                owner, repo, number, github)
            review_source = {"kind": "pr", "label": payload.pr_url}
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except httpx.HTTPError as exc:
            raise github_error(exc) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Không thể tải diff từ GitHub. Thử lại sau.",
            ) from exc

    try:
        if payload.expected_diff_sha256 and hashlib.sha256(diff_text.encode()).hexdigest() != payload.expected_diff_sha256:
            raise HTTPException(status_code=409, detail="Diff đã thay đổi. Hãy xem preview mới trước khi review.")
        kwargs: dict[str, Any] = {}
        kwargs["review_source"] = review_source
        if github_pr:
            kwargs["github_pr"] = github_pr
        if payload.thread_id:
            kwargs["thread_id"] = payload.thread_id
        if payload.task_description:
            kwargs["task_description"] = payload.task_description
        if payload.pause_after_files:
            kwargs["pause_after_files"] = payload.pause_after_files

        thread_id = svc.start(diff_text, **kwargs)  # type: ignore[arg-type]
        return StartReviewResponse(thread_id=thread_id, status="running")
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get(
    "",
    response_model=list[SessionSummary],
    summary="Lấy danh sách phiên review gần đây",
)
def list_reviews(
    svc: SessionDependency,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[SessionSummary]:
    sessions = svc.list_sessions(limit=limit)
    return [
        SessionSummary(
            thread_id=s.thread_id,
            status=s.status,
            completed_files=s.completed_files,
            total_files=s.total_files,
            verdict=s.verdict,
            issues_count=len(s.issues),
            error=s.error,
        )
        for s in sessions
    ]


@router.get(
    "/{thread_id}",
    response_model=SessionDetail,
    summary="Lấy chi tiết findings, evidence, verdict, token usage",
)
def get_review_session(
    thread_id: str,
    svc: SessionDependency,
) -> SessionDetail:
    try:
        s: SessionView = svc.get_session(thread_id)
        return SessionDetail(
            thread_id=s.thread_id,
            status=s.status,
            issues=s.issues,
            knowledge=s.knowledge,
            completed_files=s.completed_files,
            attempted_files=s.attempted_files, file_coverage=s.file_coverage, review_revision=s.review_revision,
            total_files=s.total_files,
            summary=s.summary,
            skipped_files=s.skipped_files,
            budget_stop=s.budget_stop,
            token_usage=s.token_usage,
            complete=s.complete,
            unsupported_count=s.unsupported_count,
            verdict=s.verdict,
            report=s.report,
            error=s.error,
            multi_agent_findings=s.multi_agent_findings or None,
            github_pr=s.github_pr, review_source=s.review_source,
            published_comments=s.published_comments,
            publishing_available=_can_publish_pr(svc, s.github_pr),
            mcp_repo_scope=_mcp_repo_scope(svc, s.github_pr),
            can_reopen_pr_review=s.can_reopen_pr_review,
            approval_deadline=s.approval_deadline,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete('/{thread_id}')
def delete_review_session(thread_id: str, svc: SessionDependency):
    try:
        svc.delete_session(thread_id)
        return {'thread_id':thread_id,'status':'deleted'}
    except SessionBusyError as exc:
        raise HTTPException(status_code=409,detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404,detail='Không tìm thấy phiên trong không gian làm việc này.') from exc


@router.post(
    "/{thread_id}/decision",
    response_model=DecisionResponse,
    summary="Gửi quyết định Human-in-the-Loop (approve/reject/edit)",
)
def submit_decision(
    thread_id: str,
    payload: HumanDecisionRequest,
    svc: SessionDependency,
) -> DecisionResponse:
    view = _require_session(svc, thread_id)
    if payload.merge_blocked is not None and not view.github_pr:
        raise HTTPException(status_code=400, detail="Khuyến nghị merge chỉ áp dụng cho review một Pull Request cụ thể.")
    if payload.publish_to_github and not _can_publish_pr(svc, view.github_pr):
        if _mcp_repo_scope(svc, view.github_pr) == "read":
            raise HTTPException(
                status_code=400,
                detail="Kho mã này chỉ được cấp quyền chỉ đọc (read) trong MCP; hãy nâng lên Đọc + Ghi nếu muốn xuất bản lên GitHub.",
            )
        raise HTTPException(status_code=400, detail="Chỉ có thể xuất bản review PR khi GitHub được cấu hình ghi.")
    try:
        updates = [IssueUpdate(**u.model_dump()) for u in payload.updates]
        decision = HumanDecision(
            action=payload.action,  # type: ignore[arg-type]
            reviewer=payload.reviewer,
            comment=payload.comment,
            updates=updates,
            merge_blocked=payload.merge_blocked,
            publish_to_github=payload.publish_to_github,
            github_review=payload.github_review, github_check=payload.github_check,
            expected_revision=payload.expected_revision,
        )
        updated_view = svc.review(thread_id, decision)
        return DecisionResponse(
            thread_id=updated_view.thread_id,
            status=updated_view.status,
            verdict=updated_view.verdict,
            report=updated_view.report,
        )
    except ConnectionError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise github_error(exc) from exc
    except ValueError as exc:
        detail = str(exc)
        if "không tìm thấy" in detail.lower():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail) from exc
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from exc


@router.post('/{thread_id}/finish-empty', response_model=DecisionResponse)
def finish_empty_review(thread_id: str, svc: SessionDependency) -> DecisionResponse:
    _require_session(svc, thread_id)
    try:
        view = svc.finish_empty_review(thread_id)
        return DecisionResponse(thread_id=thread_id, status=view.status, verdict=view.verdict, report=view.report)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post('/{thread_id}/open-pr-review', response_model=DecisionResponse)
def open_pr_review(thread_id: str, svc: SessionDependency) -> DecisionResponse:
    _require_session(svc, thread_id)
    try:
        view = svc.open_pr_review(thread_id)
        return DecisionResponse(thread_id=thread_id, status=view.status, verdict=view.verdict, report=view.report)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post('/{thread_id}/vietnamese')
def translate_findings_vi(thread_id: str, svc: SessionDependency):
    _require_session(svc, thread_id)
    try:
        return svc.translate_findings_vi(thread_id)
    except Exception:  # noqa: BLE001 -- provider errors must not echo credentials or request data
        raise HTTPException(status_code=502, detail='Chưa thể chuyển nhận xét sang tiếng Việt. Vui lòng kiểm tra cấu hình mô hình và thử lại.') from None


@router.post(
    "/{thread_id}/pause",
    summary="Yêu cầu tạm dừng phiên đang chạy",
)
def pause_review(
    thread_id: str,
    svc: SessionDependency,
) -> dict[str, str]:
    _require_session(svc, thread_id)
    try:
        svc.pause(thread_id)
        return {"thread_id": thread_id, "status": "pause_requested"}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post(
    "/{thread_id}/resume",
    summary="Tiếp tục phiên đã tạm dừng",
)
def resume_review_processing(
    thread_id: str,
    svc: SessionDependency,
) -> dict[str, str]:
    _require_session(svc, thread_id)
    try:
        svc.resume_processing(thread_id)
        return {"thread_id": thread_id, "status": "running"}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post('/{thread_id}/retry-missing', summary='Phân tích lại các phần chưa hoàn tất')
def retry_missing_review(thread_id: str, svc: SessionDependency) -> dict[str, str]:
    _require_session(svc, thread_id)
    try:
        svc.retry_incomplete(thread_id)
        return {'thread_id': thread_id, 'status': 'running'}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get(
    "/{thread_id}/trace",
    summary="Stream trace theo thời gian thực qua SSE",
)
async def stream_trace(
    thread_id: str,
    svc: SessionDependency,
    poll_interval: float = 0.5,
    event_types: str | None = None,
    role: str | None = None,
    last_event_id: Annotated[str | None, Header()] = None,
) -> EventSourceResponse:
    if not (0.1 <= poll_interval <= 5.0):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="poll_interval phải nằm trong khoảng [0.1, 5.0] giây.",
        )

    try:
        svc.get_session(thread_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    allowed_types: frozenset[str] | None = None
    if event_types:
        requested = {e.strip().lower() for e in event_types.split(",") if e.strip()}
        invalid = requested - set(_EVENT_TYPE_MAP.keys())
        if invalid:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"event_types không hợp lệ: {invalid}. "
                    f"Chấp nhận: {set(_EVENT_TYPE_MAP.keys())}"
                ),
            )
        allowed_types = frozenset(requested)

    positions = {}
    if last_event_id:
        try:
            if len(last_event_id) > 2048:
                raise ValueError("Cursor is too long")
            positions = json.loads(base64.b64decode(last_event_id, altchars=b"-_", validate=True))
            svc.validate_trace_cursor(positions)
        except (ValueError, UnicodeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid Last-Event-ID") from exc

    async def event_generator():
        nonlocal positions
        heartbeat_ticks = 0
        heartbeat_every = max(1, int(15 / poll_interval))

        async def drain():
            nonlocal positions
            rows = await asyncio.to_thread(svc.get_trace_since, thread_id, dict(positions))
            events = []
            for record, cursor in rows:
                positions = cursor
                raw_type = record.get("type", "step")
                sse_event = _EVENT_TYPE_MAP.get(raw_type, "step")
                if allowed_types and raw_type not in allowed_types:
                    continue
                source = record.get("trace_source")
                record_role = record.get("agent_role") or (source if source != "main" else None)
                if role is not None and record_role is not None and record_role != role:
                    continue
                enriched = {**record, "event_label": sse_event, "agent_role": record_role}
                events.append({"event": sse_event, "id": _cursor_id(positions),
                               "data": json.dumps(enriched, ensure_ascii=False)})
            return events

        while True:
            try:
                for event in await drain():
                    yield event

                try:
                    session = await asyncio.to_thread(svc.get_session, thread_id)
                    if session.status in _TERMINAL_STATUSES:
                        # Work may have finished between the first read and
                        # status lookup. Drain final writes before terminating.
                        for event in await drain():
                            yield event
                        yield {
                            "event": "status",
                            "id": _cursor_id(positions),
                            "data": json.dumps(
                                {
                                    "status": session.status,
                                    "verdict": session.verdict,
                                    "issues_count": len(session.issues),
                                },
                                ensure_ascii=False,
                            ),
                        }
                        return
                except ValueError:
                    yield {
                        "event": "error",
                        "data": json.dumps({"detail": "Phiên review không còn tồn tại."}),
                    }
                    return

                heartbeat_ticks += 1
                if heartbeat_ticks >= heartbeat_every:
                    yield {"event": "heartbeat", "id": _cursor_id(positions), "data": ""}
                    heartbeat_ticks = 0

            except Exception as exc:  # noqa: BLE001
                yield {
                    "event": "error",
                    "data": json.dumps({"detail": f"Lỗi đọc trace: {type(exc).__name__}"}),
                }
                return

            await asyncio.sleep(poll_interval)

    return EventSourceResponse(event_generator())
