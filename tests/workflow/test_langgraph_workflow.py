"""Tests for the LangGraph review workflow and human-in-the-loop checkpoint (Task A4)."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from agent.config import AgentConfig
from agent.state import ReviewIssue, TokenUsage
from agent.workflow import (
    AnalysisResult,
    HumanDecision,
    ReActAnalyzer,
    ReviewWorkflow,
    default_compressor,
    parse_issues,
)
from tools.rag_tools import KnowledgeRetrieverTool

SECURITY_DIFF = """diff --git a/auth.py b/auth.py
--- a/auth.py
+++ b/auth.py
@@ -1,3 +1,5 @@
 import sqlite3
+STRIPE_KEY = "sk_live_123"
 def login(cursor, username):
-    return None
+    cursor.execute(f"SELECT * FROM users WHERE username = '{username}'")
+    return cursor.fetchone()
"""

STYLE_DIFF = """diff --git a/calc.py b/calc.py
--- a/calc.py
+++ b/calc.py
@@ -0,0 +1,5 @@
+def process(data=[]):
+    try:
+        return sum(data)
+    except:
+        return 0
"""


@pytest.fixture(autouse=True)
def isolated_default_checkpointer(monkeypatch):
    monkeypatch.setattr("agent.workflow.get_sqlite_checkpointer", InMemorySaver)


def citation(rule_id):
    rule = KnowledgeRetrieverTool().lookup(rule_id)
    return {key: rule[key] for key in ("rule_id", "standard", "title", "excerpt", "url")}


class FakeAnalyzer:
    """Deterministic analyzer that records how often it runs."""

    def __init__(self, issues: list[ReviewIssue]) -> None:
        self.issues = issues
        self.calls = 0
        self.states: list[dict] = []

    def __call__(self, state) -> AnalysisResult:
        self.calls += 1
        self.states.append(dict(state))
        return AnalysisResult(summary="Mock analysis.", issues=self.issues, raw_markdown="mock",
                              token_usage=TokenUsage(prompt_tokens=10, completion_tokens=5))


def security_issues() -> list[ReviewIssue]:
    return [
        ReviewIssue(confidence=0.8, file_path="auth.py", line_number=2, severity="critical", category="security",
                    description="Hard-coded Stripe API key.", suggested_fix="Load it from .env.", citations=[citation("CWE-798")]),
        ReviewIssue(confidence=0.8, file_path="auth.py", line_number=4, severity="CRITICAL", category="security",
                    description="SQL injection via f-string.", suggested_fix="Use parameterized queries.", citations=[citation("CWE-89")]),
    ]


def style_issues() -> list[ReviewIssue]:
    return [
        ReviewIssue(confidence=0.8, file_path="calc.py", line_number=4, severity="warning", category="style",
                    description="Bare except.", suggested_fix="except (ValueError, KeyError):", citations=[citation("PEP8:E722")]),
        ReviewIssue(confidence=0.8, file_path="calc.py", line_number=1, severity="warning", category="style",
                    description="Mutable default argument.", suggested_fix="data: list | None = None", citations=[citation("GoogleStyle:2.12")]),
    ]


def test_automatic_mode_runs_to_report_without_interrupt():
    analyzer = FakeAnalyzer(security_issues())
    workflow = ReviewWorkflow(analyzer=analyzer)

    result = workflow.start(SECURITY_DIFF, thread_id="auto-1", require_human_review=False)

    assert result.status == "completed"
    assert result.verdict == "changes_requested"
    assert "Không có thao tác duyệt" in result.report
    assert "SQL injection" in result.report
    assert all(i["severity"] == "critical" for i in result.issues)
    assert analyzer.calls == 1


def test_human_review_interrupts_with_pending_issues():
    analyzer = FakeAnalyzer(security_issues())
    workflow = ReviewWorkflow(analyzer=analyzer)

    result = workflow.start(SECURITY_DIFF, thread_id="hitl-1")

    assert result.status == "awaiting_review"
    assert result.report is None
    assert workflow.is_awaiting_review("hitl-1")
    assert result.review_request["type"] == "human_review"
    assert result.review_request["allowed_actions"] == ["approve", "reject", "edit"]
    assert len(result.review_request["issues"]) == 2


def test_resume_approve_finishes_report_without_reanalysis():
    analyzer = FakeAnalyzer(security_issues())
    workflow = ReviewWorkflow(analyzer=analyzer)
    workflow.start(SECURITY_DIFF, thread_id="hitl-approve")

    result = workflow.resume("hitl-approve", {"action": "approve", "reviewer": "security-lead",
                                              "comment": "Both findings confirmed.", "merge_blocked": True})

    assert result.status == "completed"
    assert result.verdict == "changes_requested"
    assert {i["review_status"] for i in result.issues} == {"accepted"}
    assert "security-lead" in result.report
    assert "Both findings confirmed." in result.report
    assert analyzer.calls == 1
    assert not workflow.is_awaiting_review("hitl-approve")


def test_resume_edit_updates_recommendation():
    workflow = ReviewWorkflow(analyzer=FakeAnalyzer(style_issues()))
    workflow.start(STYLE_DIFF, thread_id="hitl-edit")

    result = workflow.resume("hitl-edit", HumanDecision(
        action="edit", reviewer="tech-lead",
        updates=[{"index": 0, "suggested_fix": "except (ValueError, KeyError, TypeError):"}],
    ))

    assert result.status == "completed"
    assert result.verdict == "approved_with_comments"
    assert result.issues[0]["review_status"] == "edited"
    assert result.issues[0]["suggested_fix"] == "except (ValueError, KeyError, TypeError):"
    assert result.issues[1]["review_status"] == "accepted"
    assert "TypeError" in result.report


def test_resume_edit_can_dismiss_and_replace_issues():
    workflow = ReviewWorkflow(analyzer=FakeAnalyzer(security_issues()))
    workflow.start(SECURITY_DIFF, thread_id="hitl-dismiss")

    dismissed = workflow.resume("hitl-dismiss", {"action": "edit", "updates": [
        {"index": 0, "dismiss": True}, {"index": 1, "dismiss": True}]})
    assert dismissed.verdict == "approved"
    assert "Không có phát hiện cần duyệt trong phần đã phân tích." in dismissed.report

    workflow.start(SECURITY_DIFF, thread_id="hitl-replace")
    replaced = workflow.resume("hitl-replace", {"action": "edit", "issues": [
        {'category': 'other', 'confidence': 0.8, "file_path": "auth.py", "line_number": 2, "severity": 'minor', "description": "Rotate key.", "citations": [citation("CWE-798")]}]})
    assert len(replaced.issues) == 1
    assert replaced.verdict == "approved_with_comments"


def test_resume_reject_records_rejection():
    workflow = ReviewWorkflow(analyzer=FakeAnalyzer(security_issues()))
    workflow.start(SECURITY_DIFF, thread_id="hitl-reject")

    result = workflow.resume("hitl-reject", {"action": "reject", "comment": "False positives."})

    assert result.verdict == "findings_rejected"
    assert {i["review_status"] for i in result.issues} == {"dismissed"}
    assert "False positives." in result.report


def test_invalid_decision_keeps_thread_paused():
    workflow = ReviewWorkflow(analyzer=FakeAnalyzer(security_issues()))
    workflow.start(SECURITY_DIFF, thread_id="hitl-bad")

    with pytest.raises(ValidationError):
        workflow.resume("hitl-bad", {"action": "merge"})
    with pytest.raises(ValueError, match="out of range"):
        workflow.resume("hitl-bad", {"action": "edit", "updates": [{"index": 9, "dismiss": True}]})
    with pytest.raises(ValidationError):
        list(workflow.stream(thread_id="hitl-bad", decision={
            "action": "edit", "updates": [{"index": 0, "severity": "unknown"}]}))

    assert workflow.is_awaiting_review("hitl-bad")
    assert workflow.resume("hitl-bad", {"action": "approve"}).status == "completed"


def test_resume_rejects_threads_that_are_not_paused():
    workflow = ReviewWorkflow(analyzer=FakeAnalyzer([]))
    workflow.start(SECURITY_DIFF, thread_id="auto-done", require_human_review=False)

    with pytest.raises(ValueError, match="not waiting"):
        workflow.resume("auto-done", {"action": "approve"})
    with pytest.raises(KeyError):
        workflow.get_result("missing-thread")


def test_empty_diff_fails_before_analysis():
    analyzer = FakeAnalyzer(security_issues())
    result = ReviewWorkflow(analyzer=analyzer).start("   ", thread_id="empty")

    assert result.status == "failed"
    assert "nonempty" in result.error
    assert analyzer.calls == 0


def test_shared_checkpointer_resumes_from_new_workflow_instance():
    saver = InMemorySaver()
    first = ReviewWorkflow(analyzer=FakeAnalyzer(security_issues()), checkpointer=saver)
    first.start(SECURITY_DIFF, thread_id="pr-restart")

    second_analyzer = FakeAnalyzer([])
    second = ReviewWorkflow(analyzer=second_analyzer, checkpointer=saver)
    result = second.resume("pr-restart", {"action": "approve"})

    assert result.status == "completed"
    assert len(result.issues) == 2
    assert second_analyzer.calls == 0


def test_compressor_and_retriever_are_pluggable():
    compressed_inputs: list[str] = []

    def compressor(diff, files):
        compressed_inputs.append(diff)
        return "COMPRESSED"

    def retriever(context, files):
        assert context == "COMPRESSED"
        assert files[0]["file_path"] == "auth.py"
        return [KnowledgeRetrieverTool().lookup(rid) for rid in ("CWE-89", "CWE-798")]

    analyzer = FakeAnalyzer(security_issues())
    workflow = ReviewWorkflow(analyzer=analyzer, compressor=compressor, retriever=retriever)
    result = workflow.start(SECURITY_DIFF, thread_id="plug", require_human_review=False)

    assert compressed_inputs == [SECURITY_DIFF.strip()]
    assert analyzer.states[0]["compressed_context"] == "COMPRESSED"
    assert analyzer.states[0]["knowledge"][0]["rule_id"] == "CWE-89"
    assert "CWE-89" in result.report
    assert "https://cwe.mitre.org/data/definitions/89.html" in result.report


def test_stream_yields_node_updates_and_interrupt():
    workflow = ReviewWorkflow(analyzer=FakeAnalyzer(security_issues()))

    first = list(workflow.stream(SECURITY_DIFF, thread_id="stream-1"))
    nodes = [next(iter(update)) for update in first]
    assert nodes[:4] == ["extract_diff", "compress_context", "rag_lookup", "analyze_code"]
    assert nodes[-1] == "__interrupt__"

    second = list(workflow.stream(thread_id="stream-1", decision={"action": "approve"}))
    assert [next(iter(update)) for update in second] == ["human_review", "generate_report"]
    with pytest.raises(ValueError):
        list(workflow.stream(thread_id="stream-1"))


def test_react_analyzer_parses_json_final_answer(tmp_path):
    from tools.rag_tools import KnowledgeRetrieverTool

    rule = KnowledgeRetrieverTool().lookup("CWE-89")
    citation = {key: rule[key] for key in ("rule_id", "standard", "title", "excerpt", "url")}
    final = {
        "thought": "Found SQL injection.",
        "final_answer": "```json\n" + json.dumps({"complete": True, "issues": [
            {'confidence': 0.8, "file_path": "auth.py", "line_number": 4, "severity": "Critical", "category": "security",
             "description": "SQL injection", "suggested_fix": "Use parameters.",
             "citations": [citation]}]}) + "\n```\nSummary.",
    }
    prompts: list[str] = []

    def llm(messages):
        prompts.append(messages[-1]["content"])
        return json.dumps(final), TokenUsage(prompt_tokens=20, completion_tokens=10)

    config = AgentConfig(api_key="", log_dir=str(tmp_path), console_log=False, max_iterations=3)
    workflow = ReviewWorkflow(analyzer=ReActAnalyzer(config=config, llm_engine=llm),
                              retriever=lambda c, f: [rule])
    result = workflow.start(SECURITY_DIFF, thread_id="react-1")

    assert result.status == "awaiting_review"
    assert result.issues[0]["severity"] == "critical"
    assert "CWE-89" in prompts[0]
    snapshot = workflow.graph.get_state({"configurable": {"thread_id": "react-1"}}).values
    assert snapshot["token_usage"]["total_tokens"] == 30


def test_prose_cannot_be_promoted_to_structured_findings():
    assert parse_issues('| File | Line | Severity | Issue |\n| x.py | 2 | critical | guessed |') == []
    assert parse_issues('No issues found.') == []


def test_default_compressor_preserves_context_and_refuses_truncation():
    compressed = default_compressor(SECURITY_DIFF, [])
    assert "import sqlite3" in compressed
    assert "+STRIPE_KEY" in compressed
    assert "@@ -1,3 +1,5 @@" in compressed
    with pytest.raises(ValueError, match="context budget"):
        default_compressor("+" + "x" * 500, [], max_chars=100)
