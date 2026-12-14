"""Deletion is workspace-bound, durable and blocked while workers still own a session."""

import json
import threading
import time
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.config import AgentConfig
from agent.state import TokenUsage
from agent.workflow import AnalysisResult
from app.session_service import ReviewSessionService, SessionBusyError
from backend.api.deps import get_github_client, get_session_service
from backend.api.routes_conversation import router as conversation_router
from backend.api.routes_review import router

PATCH = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old = 1\n+new = 2"


@pytest.fixture
def service(tmp_path):
    svc = ReviewSessionService(
        tmp_path / "reviews.db",
        config=AgentConfig(api_key="", log_dir=str(tmp_path / "traces")),
        analyzer=lambda _: AnalysisResult(),
    )
    yield svc
    svc.close()


def finish(service, thread):
    service.wait_for_idle(thread)
    for _ in range(100):
        with service._activity_lock:
            if service._activity_key(thread) not in service._active_reviews:
                return
        time.sleep(0.01)
    raise AssertionError("Worker completion callback did not release session")


def client(service):
    app = FastAPI()
    app.include_router(conversation_router, prefix="/api/v1")
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_session_service] = lambda: service
    app.dependency_overrides[get_github_client] = lambda: None
    return TestClient(app)


def test_delete_removes_saved_review_chat_snapshot_and_traces_without_neighbors(
    service, tmp_path
):
    for thread in ("remove", "remove-other"):
        service.start(PATCH, thread_id=thread)
        finish(service, thread)
    service.conversations.snapshot("remove")
    with service.conversations.db() as conn:
        turn = conn.execute(
            "INSERT INTO conversation_turns(thread_id,request_id,message,intent,status,owner,process) VALUES(?,?,?,?,?,?,?)",
            (
                "remove",
                str(uuid.uuid4()),
                "Giải thích",
                "discuss",
                "completed",
                "test",
                "test",
            ),
        ).lastrowid
    root = tmp_path / "traces"
    root.mkdir(exist_ok=True)
    trace = root / "graph_remove.jsonl"
    trace.write_text("{}", encoding="utf-8")
    chat_trace = root / f"chat_remove_{turn}.jsonl"
    chat_trace.write_text("{}", encoding="utf-8")
    neighbor = root / "graph_remove-other.jsonl"
    neighbor.write_text("{}", encoding="utf-8")
    with client(service) as http:
        assert http.delete("/api/v1/reviews/remove").status_code == 200
        assert http.delete("/api/v1/reviews/remove").status_code == 200
        assert http.get("/api/v1/reviews/remove").status_code == 404
        assert http.get("/api/v1/reviews/remove/conversation").status_code == 404
        assert http.get("/api/v1/reviews/remove/snapshot").status_code == 404
        assert (
            http.post(
                "/api/v1/reviews/prepare", json={"thread_id": "remove", "diff": PATCH}
            ).status_code
            == 409
        )
        assert [row["thread_id"] for row in http.get("/api/v1/reviews").json()] == [
            "remove-other"
        ]
    with service.conversations.db() as conn:
        for table in (
            "checkpoints",
            "writes",
            "conversation_turns",
            "review_conversations",
        ):
            assert (
                conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE thread_id=?", ("remove",)
                ).fetchone()[0]
                == 0
            )
    assert not trace.exists() and not chat_trace.exists() and neighbor.exists()
    with pytest.raises(ValueError):
        service.start(PATCH, thread_id="remove")


def test_delete_draft_survives_reopen_and_cannot_reappear(service):
    service.prepare_conversation(thread_id="draft", diff=PATCH)
    service.delete_session("draft")
    reopened = ReviewSessionService(service.db_path, config=service.config)
    try:
        assert not reopened.list_sessions()
        with pytest.raises(ValueError):
            reopened.get_session("draft")
        with pytest.raises(ValueError):
            reopened.prepare_conversation(thread_id="draft", diff=PATCH)
    finally:
        reopened.close()


def test_other_workspace_and_unknown_session_are_not_deleted(service, tmp_path):
    service.prepare_conversation(thread_id="shared-id", diff=PATCH)
    other = ReviewSessionService(tmp_path / "other.db", config=service.config)
    try:
        with client(other) as http:
            assert http.delete("/api/v1/reviews/shared-id").status_code == 404
        other.prepare_conversation(thread_id="shared-id", diff=PATCH)
        other.delete_session("shared-id")
        assert service.get_session("shared-id").status == "draft"
    finally:
        other.close()


def test_review_running_in_another_connection_returns_conflict(service):
    entered, release = threading.Event(), threading.Event()

    def analyze(_):
        entered.set()
        assert release.wait(10)
        return AnalysisResult()

    service.analyzer = analyze
    service.start(PATCH, thread_id="running")
    assert entered.wait(10)
    other = ReviewSessionService(service.db_path, config=service.config)
    try:
        with client(other) as http:
            assert http.delete("/api/v1/reviews/running").status_code == 409
        assert not other.conversations.is_deleted("running")
    finally:
        release.set()
        finish(service, "running")
        other.close()


def test_cancelled_chat_cannot_be_deleted_while_model_is_still_returning(service):
    entered, release = threading.Event(), threading.Event()

    def engine(_):
        entered.set()
        assert release.wait(10)
        return json.dumps(
            {
                "final_answer": {
                    "answer": "Chưa có kết luận.",
                    "citation_ids": ["review:summary"],
                }
            }
        ), TokenUsage()

    service.conversations.engine = engine
    service.prepare_conversation(thread_id="chat", diff=PATCH)
    turn = service.conversations.submit(
        "chat", message="Giải thích", request_id=str(uuid.uuid4())
    )
    assert entered.wait(10)
    other = ReviewSessionService(service.db_path, config=service.config)
    try:
        with pytest.raises(SessionBusyError):
            other.delete_session("chat")
        other.conversations.cancel("chat", turn["id"])
        with pytest.raises(SessionBusyError):
            other.delete_session("chat")
    finally:
        release.set()
        service.conversations.executor.shutdown(wait=True)
        other.close()
    service.delete_session("chat")
    assert service.conversations.is_deleted("chat")
