"""Regression contracts derived from live failures; no provider calls."""

import json
from hashlib import sha256

import pytest

from agent.config import AgentConfig
from agent.conversation import ConversationAgent, conversation_validation_feedback
from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
from agent.review_output import AnalysisFailure
from agent.state import TokenUsage
from app.session_service import ReviewSessionService
from evals.acceptance_pressure import patch
from evals.phase3_eval import wait_turn
from tools.rag_tools import KnowledgeRetrieverTool


def final(answer, ids=None, **extra):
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


def test_live_claim_failure_can_repair_with_specific_feedback(tmp_path):
    calls = []

    def engine(messages):
        calls.append(messages)
        if len(calls) == 2:
            assert "claim_not_verbatim" in messages[-1]["content"]
        return final(
            "Chưa phân tích mã.",
            claims=[
                {
                    "text": "Chưa phân tích mã."
                    if len(calls) > 1
                    else "Mã chưa được phân tích.",
                    "kind": "status",
                    "citation_ids": ["review:summary"],
                }
            ],
        ), TokenUsage(prompt_tokens=2, completion_tokens=1)

    diff = patch("sample.py", "value = 1\n")
    answer = ConversationAgent(
        config=AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path)),
        llm_engine=engine,
    ).answer(
        snapshot={
            "diff": diff,
            "sha256": sha256(diff.encode()).hexdigest(),
            "source": {},
        },
        review={
            "status": "draft",
            "summary": "Chưa phân tích",
            "issues": [],
            "skipped_files": [],
        },
        question="Đã phân tích chưa?",
        history=[],
        turn_id="repair",
        cancelled=lambda: False,
        progress=lambda _: None,
    )
    assert len(calls) == 2 and answer["grounding_status"] == "claims_linked"


def test_validation_feedback_does_not_echo_untrusted_model_text():
    from pydantic import ValidationError

    from agent.conversation import ConversationAnswer

    try:
        ConversationAnswer.model_validate(
            {"answer": "private-value", "citation_ids": 5}
        )
    except ValidationError as exc:
        feedback = conversation_validation_feedback(exc)
    assert "citation_ids" in feedback and "private-value" not in feedback


def test_recent_history_has_real_citable_identity(tmp_path):
    def engine(messages):
        assert "history:7" in messages[-1]["content"]
        return final(
            "Bạn đã yêu cầu trả None.",
            ["history:7"],
            claims=[
                {
                    "text": "Bạn đã yêu cầu trả None.",
                    "kind": "history",
                    "citation_ids": ["history:7"],
                }
            ],
        ), TokenUsage()

    diff = patch("sample.py", "value = 1\n")
    answer = ConversationAgent(
        config=AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path)),
        llm_engine=engine,
    ).answer(
        snapshot={
            "diff": diff,
            "sha256": sha256(diff.encode()).hexdigest(),
            "source": {},
        },
        review={
            "status": "draft",
            "summary": "Chưa phân tích",
            "issues": [],
            "skipped_files": [],
        },
        question="Nhắc yêu cầu trước đó.",
        history=[
            {"id": 7, "message": "Trả None.", "answer": {"answer": "Đã ghi nhận."}}
        ],
        turn_id="recent",
        cancelled=lambda: False,
        progress=lambda _: None,
    )
    assert answer["citations"][0]["kind"] == "history"


def test_rechecking_history_is_not_an_admission_of_error(tmp_path):
    statement = "Tôi đã kiểm tra và không thấy câu nói sai."
    diff = patch("sample.py", "value = 1\n")
    answer = ConversationAgent(
        config=AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path)),
        llm_engine=lambda _: (final(statement, ["history:7"]), TokenUsage()),
    ).answer(
        snapshot={
            "diff": diff,
            "sha256": sha256(diff.encode()).hexdigest(),
            "source": {},
        },
        review={
            "status": "draft",
            "summary": "Chưa phân tích",
            "issues": [],
            "skipped_files": [],
        },
        question="Kiểm tra lại lời trước.",
        history=[
            {"id": 7, "message": "Hỏi", "answer": {"answer": "Giá trị mới là 1."}}
        ],
        turn_id="rechecking",
        cancelled=lambda: False,
        progress=lambda _: None,
    )
    assert answer["answer"] == statement and not answer["correction"]


def test_claim_citation_union_only_accepts_sources_actually_read(tmp_path):
    import pytest

    from agent.conversation import SnapshotIndex

    diff = patch("sample.py", "value = 1\n")
    source = SnapshotIndex(diff).read("sample.py")["citation_id"]
    for known in (True, False):
        calls = []

        def engine(messages, calls=calls, known=known):
            calls.append(messages)
            if len(calls) == 1:
                return json.dumps(
                    {"action": "read_diff", "action_input": {"file_path": "sample.py"}}
                ), TokenUsage()
            return final(
                "Giá trị là 1.",
                claims=[
                    {
                        "text": "Giá trị là 1.",
                        "kind": "code",
                        "citation_ids": [source if known else "diff:invented"],
                    }
                ],
            ), TokenUsage()

        agent = ConversationAgent(
            config=AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path)),
            llm_engine=engine,
        )

        def run(agent=agent, known=known):
            return agent.answer(
                snapshot={
                    "diff": diff,
                    "sha256": sha256(diff.encode()).hexdigest(),
                    "source": {},
                },
                review={
                    "status": "draft",
                    "summary": "Chưa phân tích",
                    "issues": [],
                    "skipped_files": [],
                },
                question="Giá trị là gì?",
                history=[],
                turn_id=f"union-{known}",
                cancelled=lambda: False,
                progress=lambda _: None,
            )

        if known:
            assert source in [s["id"] for s in run()["citations"]]
        else:
            with pytest.raises(AnalysisFailure):
                run()


@pytest.mark.parametrize("first_answer_fails", [False, True])
def test_old_history_is_recalled_after_reopen_and_isolated(
    tmp_path, first_answer_fails
):
    cfg = AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path / "traces"))

    def seed(_):
        if seed_failure_active:
            return final("Không có nguồn hợp lệ.", ["unknown"]), TokenUsage()
        return final("Đã nhận ghi chú."), TokenUsage()

    service = ReviewSessionService(
        tmp_path / "sessions.db",
        config=cfg,
        analyzer=lambda _: None,
        conversation_engine=seed,
    )
    service.prepare_conversation(diff=patch("a.py", "value = 1\n"), thread_id="one")
    for i in range(24):
        seed_failure_active = first_answer_fails and i == 0
        turn = service.conversations.submit(
            "one",
            message="BUSINESS_ZERO: count=0 trả None." if i == 0 else f"Ghi chú số {i}",
            request_id=str(i),
            intent="discuss",
        )
        assert wait_turn(service, "one", turn, 15)["status"] == (
            "failed" if seed_failure_active else "completed"
        )
    service.prepare_conversation(diff=patch("a.py", "value = 2\n"), thread_id="two")
    other = service.conversations.submit(
        "two",
        message="BUSINESS_ZERO: count=0 trả 999.",
        request_id="other",
        intent="discuss",
    )
    wait_turn(service, "two", other, 15)
    first_id = service.conversations.history("one", limit=30)["turns"][0]["id"]
    assert (
        service.conversations.search_history("one", "BUSINESS_ZERO", before=first_id)
        == []
    )
    service.close()

    def probe(messages):
        assert "BUSINESS_ZERO: count=0 trả None." in messages[-1]["content"]
        assert "999" not in messages[-1]["content"]
        return final(
            "Bạn đã quy ước count=0 trả None.",
            [f"history:{first_id}"],
            claims=[
                {
                    "text": "Bạn đã quy ước count=0 trả None.",
                    "kind": "history",
                    "citation_ids": [f"history:{first_id}"],
                }
            ],
        ), TokenUsage()

    service = ReviewSessionService(
        tmp_path / "sessions.db", config=cfg, conversation_engine=probe
    )
    try:
        turn = service.conversations.submit(
            "one",
            message="Nhắc quy ước BUSINESS_ZERO ở đầu phiên.",
            request_id="probe",
            intent="discuss",
        )
        result = wait_turn(service, "one", turn, 15)
        assert result["status"] == "completed", result
        assert result["answer"]["citations"][0]["kind"] == "history"
    finally:
        service.close()


def test_review_chat_partial_findings_survive_retry_and_reopen(tmp_path):
    diff = patch(
        "sql.py",
        "def search(db, name):\n    return db.execute(f\"SELECT * FROM users WHERE name = '{name}'\")\n",
    )
    rule = KnowledgeRetrieverTool().lookup("CWE-89")
    issue = {'category': 'other', 'confidence': 0.8, 
        "file_path": "sql.py",
        "line_number": 2,
        "severity": "critical",
        "description": "SQL injection do nội suy.",
        "suggested_fix": "Dùng tham số ràng buộc.",
        "citations": [
            {k: rule[k] for k in ("rule_id", "standard", "title", "excerpt", "url")}
        ],
    }
    calls = dict.fromkeys(SPECIALIST_CLASSES, 0)
    repair = False

    def engine(role):
        def invoke(_):
            calls[role] += 1
            if role == "style" and not repair:
                raise AnalysisFailure("invalid_review_output", "Lỗi schema giả lập.")
            return json.dumps(
                {
                    "final_answer": {
                        "complete": True,
                        "issues": [issue] if role == "security" else [],
                    }
                }
            ), TokenUsage(prompt_tokens=3, completion_tokens=2)

        return invoke

    cfg = AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path / "traces"))
    options = {
        "config": cfg,
        "db_path": str(tmp_path / "roles.db"),
        "llm_engines": {r: engine(r) for r in calls},
    }
    service = ReviewSessionService(
        tmp_path / "sessions.db",
        config=cfg,
        analyzer=MultiAgentOrchestrator(**options).analyze,
        conversation_engine=lambda _: (
            final(
                "Phân tích chưa đầy đủ; đã ghi nhận SQL injection.",
                ["review:summary", "finding:0"],
            ),
            TokenUsage(),
        ),
    )
    service.prepare_conversation(diff=diff, thread_id="flow")
    start = service.conversations.submit(
        "flow", message="Review toàn bộ diff.", request_id="start", intent="review"
    )
    wait_turn(service, "flow", start, 15)
    service.wait_for_idle("flow", timeout=30)
    view = service.get_session("flow")
    assert view.status == "awaiting_review" or view.status == "incomplete"
    assert not view.complete and len(view.issues) == 1 and view.issues[0]["finding_id"]
    finding_id = view.issues[0]["finding_id"]
    turn = service.conversations.submit(
        "flow", message="Phát hiện nào đã có?", request_id="ask", intent="discuss"
    )
    answer = wait_turn(service, "flow", turn, 15)
    assert answer["status"] == "completed"
    assert answer["answer"]["citations"][1]["finding_id"] == finding_id
    before = dict(calls)
    service.close()
    repair = True
    service = ReviewSessionService(
        tmp_path / "sessions.db",
        config=cfg,
        analyzer=MultiAgentOrchestrator(**options).analyze,
    )
    try:
        service.retry_incomplete("flow")
        service.wait_for_idle("flow", timeout=30)
        view = service.get_session("flow")
        assert (
            view.complete
            and len(view.issues) == 1
            and view.issues[0]["finding_id"] == finding_id
        )
        assert (
            calls["security"] == before["security"] and calls["perf"] == before["perf"]
        )
        assert calls["style"] == before["style"] + 1
    finally:
        service.close()


def test_dedup_unclosed_handle_does_not_merge_distinct_path_traversal():
    base = {
        "file_path": "resource.py",
        "line_number": 2,
        "severity": "warning",
        "code_evidence": [{"excerpt": "handle = open(path)"}],
    }
    leak = {
        **base,
        "description": "File handle không được đóng.",
        "citations": [{"rule_id": "CWE-400"}],
    }
    alias = {
        **base,
        "description": "Rò rỉ descriptor trên đường lỗi.",
        "citations": [{"rule_id": "PY:file-lifecycle"}],
    }
    traversal = {
        **base,
        "description": "Path traversal.",
        "citations": [{"rule_id": "CWE-22"}],
    }
    assert (
        len(MultiAgentOrchestrator.arbiter_deduplicate([leak, traversal], [alias], []))
        == 2
    )
