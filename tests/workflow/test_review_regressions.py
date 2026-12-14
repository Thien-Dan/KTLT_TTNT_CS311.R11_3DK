"""Production workflow and SQLite restart tests for the Phase 2 handover bugs."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.checkpointer import get_sqlite_checkpointer
from agent.compressor import (
    compress_prompt_context,
    compress_trajectory,
    estimate_tokens,
)
from agent.config import AgentConfig
from agent.lifecycle import get_review_status
from agent.state import ReviewIssue, StepLog, TokenUsage
from agent.workflow import AnalysisResult, ReviewWorkflow, default_compressor
from tools.rag_tools import KnowledgeRetrieverTool


def patch(code, name="example.py"):
    return (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
            f"@@ -0,0 +1,{len(code.splitlines())} @@\n"
            + "\n".join("+" + line for line in code.splitlines()) + "\n")


def clean_llm(messages):
    return json.dumps({"thought": "Checked", "final_answer": '```json\n{"complete": true, "issues": []}\n```'}), TokenUsage()


def workflow(tmp_path, llm=clean_llm, **kwargs):
    return ReviewWorkflow(config=AgentConfig(api_key="", log_dir=str(tmp_path), console_log=False),
                          llm_engine=llm, checkpointer=InMemorySaver(), **kwargs)


def test_provider_timeout_pauses_and_retry_never_auto_approves(tmp_path, monkeypatch):
    # Exercise the actual provider adapter, not only an injected Analyzer.
    monkeypatch.setattr("agent.loop.litellm.completion", lambda **kw: (_ for _ in ()).throw(TimeoutError("offline")))
    w = workflow(tmp_path, llm=None)
    result = w.start(patch("x = 1"), thread_id="timeout", require_human_review=False)
    assert result.status == "paused"
    assert result.verdict is None
    w.analyzer.llm_engine = clean_llm
    assert w.resume_processing("timeout").status == "completed"


@pytest.mark.parametrize("answer", ["provider failed", '```json\n{"issues": [{"severity": "critical"}]}\n```', ""])
def test_malformed_analysis_fails_without_approval(tmp_path, answer):
    def llm(messages):
        return json.dumps({"final_answer": answer}), TokenUsage()
    result = workflow(tmp_path, llm).start(patch("x = 1"), require_human_review=False)
    assert result.status == "failed"
    assert result.verdict == "error"


def test_dropped_citations_are_incomplete_even_for_custom_analyzer():
    w = ReviewWorkflow(analyzer=lambda state: AnalysisResult(issues=[ReviewIssue(confidence=0.8, description="Unsupported")]),
                       checkpointer=InMemorySaver())
    result = w.start(patch("x = 1"), require_human_review=False)
    assert result.status == "incomplete" and result.verdict == "incomplete"
    assert "Chưa thể kết luận" in result.report


def test_compression_keeps_original_coordinates_and_is_idempotent():
    diff = ('diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n@@ -1,3 +1,4 @@\n'
            ' import os\n def f():\n+    password="synthetic"\n     return 1\n')
    compact = default_compressor(diff, [])
    assert "@@ -1,3 +1,4 @@" in compact
    assert compress_prompt_context(compact) == compact


def test_changed_lines_starting_with_patch_marker_characters_are_preserved():
    diff = patch("++counter\n--counter", "count.js")
    assert "+++counter" in default_compressor(diff, [])
    assert "+--counter" in default_compressor(diff, [])


@pytest.mark.parametrize("budget", [0, 1, 20, 100])
def test_trajectory_always_fits_estimated_budget(budget):
    steps = [StepLog(step_number=1, thought="x" * 5000, action="read", observation="x" * 10000)]
    assert estimate_tokens(compress_trajectory(steps, max_tokens=budget)) <= budget


def test_sqlite_restart_resumes_file_five_without_repeating_completed_files(tmp_path):
    database = str(tmp_path / "reviews.db")
    calls = []
    def analyze(state):
        calls.append(state["files"][0]["file_path"])
        return AnalysisResult(token_usage=TokenUsage(prompt_tokens=10, completion_tokens=2))
    saver = get_sqlite_checkpointer(database)
    first = ReviewWorkflow(analyzer=analyze, checkpointer=saver)
    # >800 changed lines, matching the large-PR scenario rather than a tiny graph.
    diff = "".join(patch("\n".join(f"item_{j} = {i}" for j in range(110)), f"part{i}.py") for i in range(8))
    def pause():
        state = first.graph.get_state(first._config("restart")).values
        return len(state.get("completed_files", [])) == 4
    paused = first.start(diff, thread_id="restart", pause_signal=pause)
    assert paused.status == "paused" and len(paused.completed_files) == 4
    assert get_review_status(first.graph, "restart")[0] == "paused"
    saver.conn.close()
    second_saver = get_sqlite_checkpointer(database)
    second = ReviewWorkflow(analyzer=analyze, checkpointer=second_saver)
    pending = second.resume_processing("restart")
    assert pending.status == "awaiting_review"
    assert calls == [f"part{i}.py" for i in range(8)]
    final = second.resume("restart", {"action": "approve"})
    assert final.status == "completed"
    assert second.graph.get_state(second._config("restart")).values["token_usage"]["total_tokens"] == 96
    second_saver.conn.close()


def test_tool_retrieved_evidence_is_available_for_citation_validation(tmp_path):
    rule = KnowledgeRetrieverTool().lookup("PY:file-lifecycle")
    cite = {key: rule[key] for key in ("rule_id", "standard", "title", "excerpt", "url")}
    turns = iter([
        {"action": "knowledge_retriever", "action_input": {"query": "open close file resource lifecycle", "top_k": 5}},
        {"final_answer": "```json\n" + json.dumps({"complete": True, "issues": [{'category': 'other', 'confidence': 0.8, "description": "Handle ownership unclear",
             "file_path": "example.py", "line_number": 1, "suggested_fix": "Use a context manager to close the handle.",
             "severity": 'major', "citations": [cite]}]}) + "\n```"},
    ])
    result = workflow(tmp_path, lambda messages: (json.dumps(next(turns)), TokenUsage())).start(
        patch("handle = open(path)"), require_human_review=False)
    assert result.status == "completed" and len(result.issues) == 1


def test_reusing_thread_id_is_rejected(tmp_path):
    w = workflow(tmp_path)
    w.start(patch("x = 1"), thread_id="same", require_human_review=False)
    with pytest.raises(ValueError, match="already exists"):
        w.start(patch("y = 2"), thread_id="same")


def test_explicit_incomplete_empty_analysis_never_approves(tmp_path):
    def llm(messages):
        return json.dumps({"final_answer": '```json\n{"complete": false, "issues": []}\n```'}), TokenUsage()
    result = workflow(tmp_path, llm).start(patch("x = 1"), require_human_review=False)
    assert result.status == "incomplete" and result.verdict == "incomplete"


def test_production_uncited_finding_is_not_treated_as_clean_code(tmp_path):
    def llm(messages):
        # Isolate citation coverage from the separate model-output schema checks.
        return json.dumps({"final_answer": '```json\n{"complete": true, "issues": [{"file_path": "example.py", "line_number": 1, "severity": "major", "description": "Potential defect", "suggested_fix": "Validate the value", "citations": [], "confidence": 0.8, "category": "unknown"}]}\n```'}), TokenUsage()
    result = workflow(tmp_path, llm).start(patch("x = 1"), require_human_review=False)
    assert result.status == "failed" and not result.issues


def test_ten_files_are_all_analyzed_with_file_specific_input():
    calls = []
    def analyze(state):
        calls.append(state["files"][0]["file_path"])
        assert state["diff"].count("diff --git ") == 1
        return AnalysisResult()
    w = ReviewWorkflow(analyzer=analyze, checkpointer=InMemorySaver())
    result = w.start("".join(patch("x = 1", f"part{i}.py") for i in range(10)),
                     require_human_review=False)
    assert result.status == "completed" and result.total_files == 10
    assert calls == [f"part{i}.py" for i in range(10)]


def test_catalog_change_after_pause_is_explicit_failure(tmp_path):
    engine = KnowledgeRetrieverTool()
    w = workflow(tmp_path, retriever=engine)
    def pause(state):
        return len(state.get("completed_files", [])) == 1
    w.start(patch("x = 1", "first.py") + patch("y = 2", "second.py"),
            thread_id="catalog", pause_signal=pause)
    engine.catalog.fingerprint = "changed"
    result = w.resume_processing("catalog")
    assert result.status == "failed" and "Kho tri thức đã thay đổi" in result.error
