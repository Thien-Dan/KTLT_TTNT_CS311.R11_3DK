"""Scope, arbitration and durable parent workflow regressions (offline)."""

import json
import threading

import pytest

from agent.checkpointer import get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
from agent.state import TokenUsage
from agent.workflow import ReviewWorkflow
from tools.rag_tools import KnowledgeRetrieverTool


def final(issues=None):
    return json.dumps({"final_answer": "```json\n" + json.dumps({"complete": True, "issues": issues or []}) + "\n```"})


def patch(name="sample.py"):
    return f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n@@ -1 +1 @@\n-old = 1\n+new = 2\n"


@pytest.mark.parametrize("role,required", [
    ("security", {"CWE-863", "OWASP-CS:JWT", "OWASP-CS:Authorization"}),
    ("perf", {"PY:async-blocking", "CWE-775", "CWE-369"}),
    ("style", {"DOC:parameters", "ARCH:SRP"}),
    ("test", {"TEST:boundary", "TEST:branch-regression", "TEST:negative-path"}),
])
def test_specialist_scope_uses_real_catalog_domains(tmp_path, role, required):
    specialist = SPECIALIST_CLASSES[role](memory_db_path=str(tmp_path / "memory.db"))
    assert required <= set(specialist.focus_rule_ids)
    assert set(specialist.focus_rule_ids) <= specialist.retriever.by_id.keys()


def test_scope_rejects_out_of_domain_output(tmp_path):
    rule = KnowledgeRetrieverTool().lookup("CWE-89")
    issue = {'category': 'other', 'confidence': 0.8, "file_path": "sample.py", "line_number": 1, "description": "SQL injection", "severity": "critical",
             "suggested_fix": "Use bound SQL parameters.",
             "citations": [{k: rule[k] for k in ("rule_id", "standard", "title", "excerpt", "url")}]}
    specialist = SPECIALIST_CLASSES["style"](
        memory_db_path=str(tmp_path / "memory.db"),
        config=AgentConfig(log_dir=str(tmp_path), console_log=False),
        llm_engine=lambda messages: (final([issue]), TokenUsage()))
    result = specialist({"thread_id": "scope", "diff": patch(), "files": [{"file_path": "sample.py"}],
                         "knowledge": [rule], "task_description": "Review"})
    assert not result.issues and not result.complete and result.unsupported_count == 1


def test_arbiter_preserves_distinct_nearby_findings_and_keeps_highest_duplicate():
    first = {'category': 'other', 'confidence': 0.8, "file_path": "x.py", "line_number": 3, "severity": "critical",
             "description": "SQL injection from interpolation", "citations": [{"rule_id": "CWE-89"}]}
    other = {'category': 'other', 'confidence': 0.8, "file_path": "x.py", "line_number": 5, "severity": 'major',
             "description": "Unclosed file handle", "citations": [{"rule_id": "CWE-775"}]}
    duplicate = dict(first, severity="warning", line_number=4)
    merged = MultiAgentOrchestrator.arbiter_deduplicate([first], [other], [duplicate])
    assert len(merged) == 2
    assert next(i for i in merged if i["description"] == first["description"])["severity"] == "critical"


def test_parallel_adapter_checkpoint_pause_reopen_and_human_decision(tmp_path):
    barrier = threading.Barrier(len(SPECIALIST_CLASSES), timeout=10)
    calls = {role: 0 for role in SPECIALIST_CLASSES}
    def engine(role):
        def invoke(messages):
            calls[role] += 1
            barrier.wait()
            return final(), TokenUsage(prompt_tokens=5, completion_tokens=2)
        return invoke
    db = str(tmp_path / "check.db")
    orchestrator = MultiAgentOrchestrator(db_path=db, config=AgentConfig(log_dir=str(tmp_path), console_log=False),
                                         llm_engines={role: engine(role) for role in calls})
    saver = get_sqlite_checkpointer(db)
    workflow = ReviewWorkflow(analyzer=orchestrator.analyze, checkpointer=saver)
    result = workflow.start(patch("first.py") + patch("second.py"), thread_id="parent",
                            pause_signal=lambda state: len(state.get("completed_files", [])) == 1)
    assert result.status == "paused" and result.completed_files == ["first.py"]
    assert set(calls.values()) == {1}
    saver.conn.close()
    saver = get_sqlite_checkpointer(db)
    try:
        resumed = ReviewWorkflow(analyzer=orchestrator.analyze, checkpointer=saver)
        assert resumed.resume_processing("parent").status == "awaiting_review"
        assert set(calls.values()) == {2}
        state = resumed.graph.get_state(resumed._config("parent")).values
        assert state["token_usage"]["total_tokens"] == 56
        assert set(state["multi_agent_findings"]) == {"security", "perf", "style", "test"}
        assert resumed.resume("parent", {"action": "approve"}).status == "completed"
    finally:
        saver.conn.close()


def test_specialist_failure_never_approves_parent(tmp_path):
    def unavailable(messages):
        raise TimeoutError("injected provider failure")
    orchestrator = MultiAgentOrchestrator(db_path=str(tmp_path / "child.db"),
        config=AgentConfig(log_dir=str(tmp_path), console_log=False),
        llm_engines={role: unavailable for role in SPECIALIST_CLASSES})
    saver = get_sqlite_checkpointer(str(tmp_path / "parent.db"))
    try:
        result = ReviewWorkflow(analyzer=orchestrator.analyze, checkpointer=saver).start(patch(), thread_id="failure")
        assert result.status == "paused" and result.verdict is None
    finally:
        saver.conn.close()
