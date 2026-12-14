"""Grounding, durable turns, isolation and the boundary between chat and HITL."""

import hashlib
import json
import threading
import time
import uuid
from dataclasses import asdict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.config import AgentConfig
from agent.conversation import ConversationAgent, SnapshotIndex
from agent.review_output import AnalysisFailure
from agent.state import TokenUsage
from agent.workflow import AnalysisResult
from app.conversation_service import ConversationConflict
from app.session_service import ReviewSessionService
from backend.api.deps import get_github_client, get_session_service
from backend.api.routes_conversation import router

PATCH = "diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1 +1 @@\n-value = 1\n+value = 2\n"


def final(answer="Giá trị mới là 2.", ids=None, **extra):
    return json.dumps(
        {
            "final_answer": {
                "answer": answer,
                "citation_ids": ids or ["review:summary"],
                **extra,
            }
        },
        ensure_ascii=False,
    )


def scripted(*responses):
    calls = []

    def engine(messages):
        calls.append(messages)
        return responses[min(len(calls) - 1, len(responses) - 1)], TokenUsage(
            prompt_tokens=10, completion_tokens=3
        )

    engine.calls = calls
    return engine


def wait(svc, thread, turn):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = svc.conversations.turn(thread, turn["id"])
        if result["status"] not in ("queued", "running"):
            return result
        time.sleep(0.01)
    raise AssertionError("Chat worker did not finish")


@pytest.fixture
def service(tmp_path):
    config = AgentConfig(api_key="", log_dir=str(tmp_path / "logs"), console_log=False)
    svc = ReviewSessionService(
        tmp_path / "chat.db",
        config=config,
        analyzer=lambda state: AnalysisResult(),
        conversation_engine=scripted(final()),
    )
    yield svc
    svc.close()


def prepare(svc, thread="chat", patch=PATCH):
    return svc.prepare_conversation(
        diff=patch, thread_id=thread, source={"kind": "patch", "label": "Bản vá mẫu"}
    )


def test_snapshot_large_file_pagination_coordinates_private_paths_and_redaction():
    big = PATCH.replace("@@ -1 +1 @@", "@@ -1 +1,15001 @@") + "\n".join(f"+value_{i} = {i}" for i in range(15000))
    index = SnapshotIndex(big + "\ndiff --git a/.env b/.env\n+SECRET=test\n")
    assert list(index.blocks) == ["calc.py"]
    read = index.read("calc.py", 1000, 50)
    assert len(read["lines"]) == 50 and read["lines"][0]["new_line"] == 995
    assert read["next_patch_line"] == 1050
    with pytest.raises(ValueError):
        index.read("../.env")
    secret = "github_pat_SYNTHETIC_TEST_ONLY"
    safe = SnapshotIndex(PATCH.replace("+value = 2", "+" + secret)).read("calc.py")
    assert secret not in json.dumps(safe)


def test_agent_reads_code_and_emits_only_canonical_sources(service):
    prepare(service)
    engine = scripted(
        json.dumps({"action": "read_diff", "action_input": {"file_path": "calc.py"}}),
        final(ids=[SnapshotIndex(PATCH).read('calc.py')['citation_id']]),
    )
    result = ConversationAgent(config=service.config, llm_engine=engine).answer(
        snapshot=service.conversations.snapshot("chat"),
        review=asdict(service.get_session("chat")),
        question="Giải thích thay đổi này",
        history=[],
        turn_id="grounded",
        cancelled=lambda: False,
        progress=lambda _: None,
    )
    assert result["citations"][0]["excerpt"].endswith("+value = 2")
    assert (
        result["citations"][0]["snapshot_sha256"]
        == hashlib.sha256(PATCH.strip().encode()).hexdigest()
    )
    assert result["token_usage"]["total_tokens"] == 26
    assert "+value = 2" in engine.calls[1][1]["content"]
    assert not service.saved_state("chat")


def test_recent_code_page_is_not_cut_by_review_trajectory_compression(service):
    patch = (
        PATCH
        + "\n".join(
            "+# A moderately long synthetic comment about the calculation"
            for _ in range(30)
        )
        + "\n+TAIL_EVIDENCE = 42"
    )
    prepare(service, patch=patch)
    page = SnapshotIndex(patch.strip()).read("calc.py", 1, 40)
    citation = page["citation_id"]
    engine = scripted(
        json.dumps(
            {
                "action": "read_diff",
                "action_input": {"file_path": "calc.py", "line_count": 40},
            }
        ),
        final(ids=[citation]),
    )
    result = ConversationAgent(config=service.config, llm_engine=engine).answer(
        snapshot=service.conversations.snapshot("chat"),
        review=asdict(service.get_session("chat")),
        question="Giải thích dòng cuối",
        history=[],
        turn_id="full_page",
        cancelled=lambda: False,
        progress=lambda _: None,
    )
    assert "TAIL_EVIDENCE = 42" in engine.calls[1][1]["content"]
    assert "TAIL_EVIDENCE = 42" in result["citations"][0]["excerpt"]


def test_history_pagination_and_interrupted_turn_recovery(service):
    prepare(service)
    with service.conversations.db() as conn:
        for i in range(35):
            conn.execute(
                "INSERT INTO conversation_turns(thread_id,request_id,message,intent,status,owner,process) VALUES(?,?,?,?,?,?,?)",
                (
                    "chat",
                    str(uuid.uuid4()),
                    f"Câu hỏi {i}",
                    "discuss",
                    "completed",
                    "old",
                    "old-process",
                ),
            )
        conn.execute(
            "INSERT INTO conversation_turns(thread_id,request_id,message,intent,status,owner,process) VALUES(?,?,?,?,?,?,?)",
            (
                "chat",
                str(uuid.uuid4()),
                "Câu chưa xong",
                "discuss",
                "running",
                "old",
                "old-process",
            ),
        )
    other = ReviewSessionService(service.db_path, config=service.config)
    try:
        latest = other.conversations.history("chat", limit=30)
        assert latest["has_more"] and len(latest["turns"]) == 30
        assert latest["turns"][-1]["status"] == "interrupted"
        older = other.conversations.history(
            "chat", before=latest["turns"][0]["id"], limit=30
        )
        assert len(older["turns"]) == 6 and not older["has_more"]
        assert older["turns"][0]["message"] == "Câu hỏi 0"
    finally:
        other.close()


def test_unknown_citation_repairs_once_then_fails_with_usage(service):
    prepare(service)
    engine = scripted(final(ids=["diff:999:1-2"]))
    with pytest.raises(AnalysisFailure) as error:
        ConversationAgent(config=service.config, llm_engine=engine).answer(
            snapshot=service.conversations.snapshot("chat"),
            review=asdict(service.get_session("chat")),
            question="Giải thích",
            history=[],
            turn_id="invalid",
            cancelled=lambda: False,
            progress=lambda _: None,
        )
    assert len(engine.calls) == 2
    assert error.value.token_usage.total_tokens == 26


def test_rag_search_returns_verified_source(service):
    prepare(service)
    engine = scripted(
        json.dumps(
            {
                "action": "search_standards",
                "action_input": {"query": "SQL injection", "top_k": 1},
            }
        ),
        final("Nên dùng truy vấn tham số hóa.", ids=["standard:CWE-89"]),
    )
    result = ConversationAgent(config=service.config, llm_engine=engine).answer(
        snapshot=service.conversations.snapshot("chat"),
        review=asdict(service.get_session("chat")),
        question="Giải thích SQL injection",
        history=[],
        turn_id="rag",
        cancelled=lambda: False,
        progress=lambda _: None,
    )
    assert (
        result["citations"][0]["url"]
        == "https://cwe.mitre.org/data/definitions/89.html"
    )


def test_draft_chat_then_review_then_followup_are_separate_and_durable(service):
    prepare(service)
    service.conversations.intent_engine = scripted('{"action":"discuss"}', '{"action":"review","explicit":true}', '{"action":"discuss"}')
    request = str(uuid.uuid4())
    first = service.conversations.submit(
        "chat", message="Giải thích thay đổi", request_id=request
    )
    assert wait(service, "chat", first)["status"] == "completed"
    assert service.get_session("chat").status == "draft"
    assert (
        service.conversations.submit(
            "chat", message="Giải thích thay đổi", request_id=request
        )["id"]
        == first["id"]
    )
    review = service.conversations.submit(
        "chat", message="Review thay đổi này", request_id=str(uuid.uuid4())
    )
    assert wait(service, "chat", review)["answer"]["system_action"] == "review_started"
    service.wait_for_idle("chat")
    assert service.get_session("chat").status == "completed"
    assert (
        service.conversations.submit(
            "chat", message="Review thay đổi này", request_id=review["request_id"]
        )["id"]
        == review["id"]
    )
    before = service.saved_state("chat")
    follow = service.conversations.submit(
        "chat", message="Vì sao không có phát hiện?", request_id=str(uuid.uuid4())
    )
    assert wait(service, "chat", follow)["status"] == "completed"
    assert service.saved_state("chat") == before
    assert "Giải thích thay đổi" in service.conversations.engine.calls[-1][1]["content"]
    other = ReviewSessionService(
        service.db_path, config=service.config, conversation_engine=scripted(final())
    )
    try:
        history = other.conversations.history("chat")
        assert len(history["turns"]) == 3 and history["snapshot"]["has_snapshot"]
        assert other.get_session("chat").status == "completed"
    finally:
        other.close()


def test_review_requires_explicit_intent_and_never_repeats_existing_review(service):
    prepare(service)
    question = service.conversations.submit(
        "chat",
        message="Review này thay đổi gì?",
        request_id=str(uuid.uuid4()),
        intent="discuss",
    )
    assert wait(service, "chat", question)["intent"] == "discuss"
    assert service.get_session("chat").status == "draft"
    with pytest.raises(ValueError):
        service.start(PATCH.replace("2", "3"), thread_id="chat")


def test_active_turn_cancel_does_not_overwrite_with_late_model_answer(service):
    prepare(service)
    entered, release = threading.Event(), threading.Event()

    def slow(messages):
        entered.set()
        assert release.wait(5)
        return final(), TokenUsage(prompt_tokens=11, completion_tokens=4)

    service.conversations.engine = slow
    first = service.conversations.submit(
        "chat", message="Giải thích", request_id=str(uuid.uuid4())
    )
    assert entered.wait(5)
    try:
        with pytest.raises(ConversationConflict):
            service.conversations.submit(
                "chat", message="Câu khác", request_id=str(uuid.uuid4())
            )
        # Another service can cancel a turn without sharing an in-memory Event.
        other = ReviewSessionService(service.db_path, config=service.config)
        try:
            assert (
                other.conversations.cancel("chat", first["id"])["status"] == "cancelled"
            )
        finally:
            other.close()
    finally:
        release.set()
    service.conversations.close()
    result = service.conversations.turn("chat", first["id"])
    assert result["status"] == "cancelled" and not result["answer"].get("answer")
    assert result["answer"]["token_usage"]["total_tokens"] == 15


def test_api_prepare_waits_for_message_rejects_credentials_and_isolates_workspace(
    service, tmp_path
):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_session_service] = lambda: service
    app.dependency_overrides[get_github_client] = lambda: None
    with TestClient(app) as http:
        create = http.post(
            "/api/v1/reviews/prepare", json={"diff": PATCH, "thread_id": "api-chat"}
        )
        assert create.status_code == 201 and not service.conversations.engine.calls
        assert http.get("/api/v1/reviews/api-chat/conversation").json()["turns"] == []
        secret = "ghp_SYNTHETIC_FOR_TESTS_ONLY"
        rejected = http.post(
            "/api/v1/reviews/api-chat/messages",
            json={"message": secret, "request_id": str(uuid.uuid4())},
        )
        assert rejected.status_code == 400 and secret not in rejected.text
        assert http.get("/api/v1/reviews/api-chat/conversation").json()["turns"] == []
        sent = http.post(
            "/api/v1/reviews/api-chat/messages",
            json={"message": "Giải thích", "request_id": str(uuid.uuid4())},
        )
        assert sent.status_code == 202
        assert wait(service, "api-chat", sent.json())["status"] == "completed"
        assert (
            http.get("/api/v1/reviews/api-chat/snapshot").json()["diff"]
            == PATCH.strip()
        )
        other = ReviewSessionService(tmp_path / "other.db", config=service.config)
        app.dependency_overrides[get_session_service] = lambda: other
        try:
            assert http.get("/api/v1/reviews/api-chat/conversation").status_code == 404
            assert http.get("/api/v1/reviews/api-chat/snapshot").status_code == 404
        finally:
            other.close()


def test_github_prepare_hash_guard_and_review_reuses_saved_snapshot(
    service, monkeypatch
):
    import backend.api.routes_conversation as routes

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_session_service] = lambda: service
    app.dependency_overrides[get_github_client] = lambda: object()
    calls = []
    target = {"owner": "team", "repo": "project", "pr_number": 3, "head_sha": "a" * 40}

    async def resolve(selection, client):
        calls.append(selection)
        return {
            "diff": PATCH.strip(),
            "github_pr": target,
            "label": "team/project · PR #3",
            "sha256": hashlib.sha256(PATCH.strip().encode()).hexdigest(),
            "selection": selection.model_dump(exclude_none=True),
            "github_context": target,
        }

    monkeypatch.setattr(routes, "resolve_selection", resolve)
    with TestClient(app) as http:
        body = {
            "github_selection": {
                "kind": "pr",
                "owner": "team",
                "repo": "project",
                "pr_number": 3,
            },
            "thread_id": "pinned",
            "expected_diff_sha256": "0" * 64,
        }
        assert http.post("/api/v1/reviews/prepare", json=body).status_code == 409
        assert service.conversations.draft("pinned") is None
        body["expected_diff_sha256"] = hashlib.sha256(
            PATCH.strip().encode()
        ).hexdigest()
        assert http.post("/api/v1/reviews/prepare", json=body).status_code == 201
        assert len(calls) == 2 and service.get_session("pinned").status == "draft"

        async def moved(*args):
            raise AssertionError(
                "Review must use saved snapshot, not fetch a moving PR again"
            )

        monkeypatch.setattr(routes, "resolve_selection", moved)
        service.conversations.intent_engine = scripted('{"action":"review","explicit":true}')
        response = http.post(
            "/api/v1/reviews/pinned/messages",
            json={
                "message": "Review bản thay đổi đã đính kèm",
                "request_id": str(uuid.uuid4()),
            },
        )
        assert response.status_code == 202
        assert wait(service, "pinned", response.json())["status"] == "completed"
        service.wait_for_idle("pinned")
        assert service.saved_state("pinned")["diff"] == PATCH.strip()
        assert service.get_session("pinned").github_pr == target
