"""D1: sessions survive reruns/restarts and pause does not block the UI thread."""

import json
import threading
from pathlib import Path

import pytest

from agent.config import AgentConfig
from agent.state import ReviewIssue
from agent.workflow import AnalysisResult
from app.session_service import ReviewSessionService, build_decision
from tools.rag_tools import KnowledgeRetrieverTool


def patch(name="auth.py"):
    code = ('API_KEY = "sk_live_SYNTHETIC_EXAMPLE"\n'
            'cursor.execute(f"SELECT * FROM t WHERE id={value}")\n'
            'try:\n    run()\nexcept:\n    pass')
    return (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
            f"@@ -0,0 +1,6 @@\n" + "\n".join("+" + line for line in code.splitlines()) + "\n")


def findings(state):
    engine = KnowledgeRetrieverTool()
    issues = []
    for rule_id, description in [("CWE-798", "Synthetic embedded credential"),
                                  ("CWE-89", "Query constructed from external input"),
                                  ("PEP8:E722", "Bare exception handler")]:
        rule = engine.lookup(rule_id)
        citation = {key: rule[key] for key in ("rule_id", "standard", "title", "excerpt", "url")}
        issues.append(ReviewIssue(confidence=0.8, file_path=state["files"][0]["file_path"], line_number=1,
                                  severity="critical" if rule_id.startswith("CWE") else "warning",
                                  description=description, suggested_fix="Original recommendation",
                                  citations=[citation]))
    return AnalysisResult(summary="Offline mock findings", issues=issues)


@pytest.fixture
def service(tmp_path):
    config = AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path / "logs"))
    active = ReviewSessionService(tmp_path / "reviews.db", config=config, analyzer=findings)
    yield active
    active.close()


def test_mixed_human_decisions_persist_and_are_visible_after_restart(service):
    thread_id = service.start(patch(), thread_id="mixed")
    service.wait_for_idle(thread_id)
    view = service.get_session(thread_id)
    assert view.status == "awaiting_review" and len(view.issues) == 3
    decision = build_decision(view.issues, ["Accept", "Edit", "Dismiss"],
                              ["", "Use bound parameters and validate identifiers", ""],
                              reviewer="security-lead", comment="Reviewed")
    completed = service.review(thread_id, decision)
    assert completed.status == "completed" and completed.verdict == "changes_requested"
    assert [i["review_status"] for i in completed.issues] == ["accepted", "edited", "dismissed"]
    assert "validate identifiers" in completed.report
    assert "Bare exception handler" not in completed.report
    with pytest.raises(ValueError, match="not waiting"):
        service.review(thread_id, decision)
    other = ReviewSessionService(service.db_path, config=service.config, analyzer=findings)
    try:
        reopened = other.get_session(thread_id)
        assert reopened.report == completed.report
        assert [item.thread_id for item in other.list_sessions()] == [thread_id]
    finally:
        other.close()


def test_running_job_can_pause_and_new_service_resumes_next_file(tmp_path):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def analyze(state):
        calls.append(state["files"][0]["file_path"])
        if len(calls) == 1:
            entered.set()
            if not release.wait(10):
                raise TimeoutError("test synchronization timed out")
        return AnalysisResult()

    first = ReviewSessionService(tmp_path / "pause.db", analyzer=analyze)
    try:
        first.start(patch("first.py") + patch("second.py"), thread_id="pause")
        assert entered.wait(10)
        first.pause("pause")
        assert first.get_session("pause").status == "pause_requested"
        with pytest.raises(ValueError, match="tồn tại"):
            first.start(patch(), thread_id="pause")
        release.set()
        first.wait_for_idle("pause")
        view = first.get_session("pause")
        assert view.status == "paused" and view.completed_files == ["first.py"]
    finally:
        release.set()
        first.close()
    second = ReviewSessionService(tmp_path / "pause.db", analyzer=analyze)
    try:
        second.resume_processing("pause")
        second.wait_for_idle("pause")
        assert second.get_session("pause").status == "completed"
        assert calls == ["first.py", "second.py"]
    finally:
        second.close()


def test_timeout_stays_paused_and_cannot_approve_without_analysis(tmp_path):
    def timeout(state):
        raise TimeoutError("synthetic provider timeout")
    active = ReviewSessionService(tmp_path / "timeout.db", analyzer=timeout)
    try:
        active.start(patch(), thread_id="timeout")
        active.wait_for_idle("timeout")
        view = active.get_session("timeout")
        assert view.status == "paused" and view.verdict is None
    finally:
        active.close()


def test_missing_evidence_is_incomplete_in_session_view(tmp_path):
    active = ReviewSessionService(tmp_path / "incomplete.db", analyzer=lambda state: AnalysisResult(
        issues=[ReviewIssue(confidence=0.8, description="No citation")]))
    try:
        active.start(patch(), thread_id="incomplete")
        active.wait_for_idle("incomplete")
        waiting = active.get_session("incomplete")
        assert waiting.status == "incomplete" and not waiting.complete
        final = active.get_session("incomplete")
        assert final.status == "incomplete" and final.verdict == "incomplete"
    finally:
        active.close()


def test_invalid_edits_keep_session_awaiting_review(service):
    service.start(patch(), thread_id="invalid")
    service.wait_for_idle("invalid")
    view = service.get_session("invalid")
    with pytest.raises(ValueError, match="không được để trống"):
        build_decision(view.issues, ["Accept", "Edit", "Accept"], ["", "", ""], reviewer="human")
    with pytest.raises(ValueError, match="HITL"):
        service.resume_processing("invalid")
    assert service.get_session("invalid").status == "awaiting_review"


def test_reject_findings_is_separate_from_merge_rejection(service):
    service.start(patch(), thread_id="reject")
    service.wait_for_idle("reject")
    view = service.get_session("reject")
    decision = build_decision(view.issues, ["Accept"] * 3, [""] * 3,
                              reviewer="human", reject_all=True)
    result = service.review("reject", decision)
    assert result.verdict == "findings_rejected"


def test_missing_config_and_unsafe_thread_ids_are_rejected(tmp_path, service):
    with pytest.raises(ValueError, match="Thread ID"):
        service.start(patch(), thread_id="../../escape")
    with pytest.raises(ValueError, match="Không tìm thấy"):
        service.get_session("missing")
    active = ReviewSessionService(tmp_path / "no-key.db", config=AgentConfig(api_key=""))
    try:
        with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
            active.start(patch())
    finally:
        active.close()


def test_trace_reader_preserves_existing_analysis_history(service):
    log_dir = Path(service.config.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "graph_history.jsonl"
    event = {"type": "step", "thought": "Synthetic analysis event"}
    path.write_text(json.dumps(event) + "\npartial JSON", encoding="utf-8")
    assert service.get_trace("history") == [event]
