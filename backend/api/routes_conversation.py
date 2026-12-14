"""Workspace-bound conversations; preparing a snapshot never starts a model."""

import hashlib
import json
import uuid

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import ValidationError

from app.conversation_service import ConversationConflict
from backend.api.routes_github import github_error
from backend.api.routes_review import (
    GitHubDependency,
    SessionDependency,
    StartReviewRequest,
)
from backend.github_selection import resolve_selection

router = APIRouter(prefix="/reviews", tags=["conversations"])


class PrepareRequest(StartReviewRequest):
    label: str | None = None

    def model_post_init(self, __context, /):
        if self.pr_url or sum(bool(x) for x in (self.diff, self.github_selection)) > 1:
            raise ValueError("Chọn một bản vá hoặc một thay đổi GitHub.")


def failure(exc):
    return HTTPException(
        status_code=409 if isinstance(exc, ConversationConflict) else 400,
        detail=str(exc),
    )


@router.post("/prepare", status_code=201)
async def prepare(
    payload: PrepareRequest, svc: SessionDependency, github: GitHubDependency
):
    diff, target = payload.diff or "", None
    source = (
        {"kind": "patch", "label": (payload.label or "Bản vá đính kèm")[:200]}
        if diff
        else {"kind": "general", "label": "Cuộc thảo luận mới"}
    )
    if payload.github_selection:
        if github is None:
            raise HTTPException(status_code=503, detail="Chưa kết nối GitHub.")
        try:
            snapshot = await resolve_selection(payload.github_selection, github)
            diff, target = snapshot["diff"], snapshot["github_pr"]
            source = {
                "kind": payload.github_selection.kind,
                **{
                    key: snapshot[key]
                    for key in ("label", "sha256", "selection", "github_context")
                },
            }
        except ValueError as exc:
            raise failure(exc) from exc
        except Exception as exc:
            raise github_error(exc) from exc
    if (
        payload.expected_diff_sha256
        and hashlib.sha256(diff.encode()).hexdigest() != payload.expected_diff_sha256
    ):
        raise HTTPException(
            status_code=409,
            detail="Thay đổi đã khác bản xem trước. Hãy chọn lại để xem đúng nội dung.",
        )
    try:
        thread = svc.prepare_conversation(
            diff=diff, source=source, github_pr=target, thread_id=payload.thread_id
        )
        return svc.conversations.metadata(svc.conversations.snapshot(thread))
    except ValueError as exc:
        raise failure(exc) from exc


@router.get("/{thread_id}/conversation")
def history(
    thread_id: str,
    svc: SessionDependency,
    before: int | None = Query(default=None, ge=1),
    limit: int = Query(default=30, ge=1, le=50),
):
    try:
        return svc.conversations.history(thread_id, before, limit)
    except ValueError as exc:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy cuộc thảo luận trong không gian này.",
        ) from exc


@router.get("/{thread_id}/snapshot")
def snapshot(thread_id: str, svc: SessionDependency):
    try:
        value = svc.conversations.snapshot(thread_id)
        return {**svc.conversations.metadata(value), "diff": value["diff"]}
    except ValueError as exc:
        raise HTTPException(
            status_code=404, detail="Không tìm thấy bản thay đổi trong không gian này."
        ) from exc


@router.post("/{thread_id}/messages", status_code=202)
async def message(thread_id: str, request: Request, svc: SessionDependency):
    # Never echo rejected input (which may contain a credential) in FastAPI's 422 body.
    raw = await request.body()
    try:
        if len(raw) > 30000:
            raise ValueError("Câu hỏi quá dài.")
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) - {
            "message",
            "request_id",
            "intent",
        }:
            raise ValueError("Nội dung gửi không hợp lệ.")
        request_id = str(uuid.UUID(value["request_id"]))
    except (ValueError, TypeError, KeyError, AttributeError, ValidationError) as exc:
        raise HTTPException(
            status_code=400,
            detail="Tin nhắn không hợp lệ; cần câu hỏi và mã yêu cầu hợp lệ.",
        ) from exc
    try:
        return svc.conversations.submit(
            thread_id,
            message=value.get("message"),
            request_id=request_id,
            intent=value.get("intent", "auto"),
        )
    except ValueError as exc:
        raise failure(exc) from exc


@router.get("/{thread_id}/messages/{turn_id}")
def turn(thread_id: str, turn_id: int, svc: SessionDependency):
    try:
        return svc.conversations.turn(thread_id, turn_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=404, detail="Không tìm thấy lượt trao đổi."
        ) from exc


@router.post("/{thread_id}/messages/{turn_id}/cancel")
def cancel(thread_id: str, turn_id: int, svc: SessionDependency):
    try:
        return svc.conversations.cancel(thread_id, turn_id)
    except ValueError as exc:
        raise failure(exc) from exc
