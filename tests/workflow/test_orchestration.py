"""Offline checks for specialist orchestration and approved GitHub publication."""

import json
import re

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.dispatcher import ToolDispatcher
from agent.harness import MockLLM, MultiAgentHarness
from agent.memory import ExternalMemory
from agent.state import Citation, ReviewIssue
from agent.workflow import AnalysisResult, ReviewWorkflow
from app.review import load_pr_context, load_pr_diff
from github_integration.offline_mock import OfflineMockClient
from github_integration.tools import publish_accepted_issues
from tools.rag_tools import KnowledgeRetrieverTool

DIFF = """diff --git a/sample.py b/sample.py
--- a/sample.py
+++ b/sample.py
@@ -1 +1 @@
-print("old")
+print("new")
"""


def test_large_tool_output_can_be_retrieved_in_slices(tmp_path):
    dispatcher = ToolDispatcher(memory=ExternalMemory(str(tmp_path / "memory.db")))
    dispatcher.register(name="read_file", func=lambda: "x" * 7000)
    output = dispatcher.dispatch("read_file").output
    ref_id = re.search(r"mem-[0-9a-f]+", output).group()
    assert "7000 chars" in output
    assert dispatcher.dispatch("memory_retriever", {"ref_id": ref_id}).output.endswith("x" * 6000)
    assert dispatcher.dispatch("memory_retriever", {"ref_id": ref_id, "start": 6000}).output.endswith("x" * 1000)


def test_three_specialists_use_independent_roles_and_one_model_contract(tmp_path):
    fence = chr(96) * 3
    answer = f'{fence}json\n{{"complete": true, "issues": []}}\n{fence}'
    final = json.dumps({"thought": "Done", "final_answer": answer})
    models = {role: MockLLM([final]) for role in ("security", "perf", "style", "test")}
    result = MultiAgentHarness(models, db_path=str(tmp_path / "checks.db")).run("pr-1", DIFF)
    assert result["status"] == "completed"
    assert result["merged_issues"] == []
    for role, model in models.items():
        assert model.call_count == 1
        assert f"{role.upper()} Code Review Specialist" in model.prompts_received[0]
        trace = tmp_path / f"graph_pr-1_{role}.jsonl"
        assert any(json.loads(line).get("agent_role") == role for line in trace.read_text().splitlines())


def test_publisher_only_posts_accepted_issues_at_reviewed_head():
    client = OfflineMockClient()
    target = {"owner": "team", "repo": "project", "pr_number": 3, "head_sha": "mocksha123456789"}
    issues = [
        {'category': 'other', 'confidence': 0.8, "file_path": "sample.py", "line_number": 1, "severity": 'major',
         "description": "Fix this", "review_status": "accepted"},
        {'category': 'other', 'confidence': 0.8, "file_path": "sample.py", "line_number": 2, "severity": 'major',
         "description": "False positive", "review_status": "dismissed"},
    ]
    assert len(publish_accepted_issues(target, issues, client)) == 1
    assert len(client.posted_comments) == 1
    assert len(publish_accepted_issues(target, issues, client)) == 1
    assert len(client.posted_comments) == 1
    with pytest.raises(ValueError, match="head changed"):
        publish_accepted_issues(dict(target, head_sha="old"), issues, client)


def test_workflow_publishes_only_after_human_decision():
    calls = []
    rule = KnowledgeRetrieverTool().lookup("CWE-798")
    citation = Citation.model_validate({
        key: rule[key] for key in ("rule_id", "standard", "title", "excerpt", "url")})
    issue = ReviewIssue(confidence=0.8, file_path="sample.py", line_number=1, severity="warning",
                        description="Secret in diff", citations=[citation])
    workflow = ReviewWorkflow(
        analyzer=lambda _state: AnalysisResult(issues=[issue]),
        retriever=lambda _context, _files: [rule],
        checkpointer=InMemorySaver(),
        publisher=lambda target, issues: calls.append((target, issues)) or [],
    )
    target = {"owner": "team", "repo": "project", "pr_number": 3, "head_sha": "abc"}
    assert workflow.start(DIFF, thread_id="human", github_pr=target).status == "awaiting_review"
    assert calls == []
    assert workflow.resume("human", {"action": "approve", "publish_to_github": True}).status == "completed"
    assert calls[0][0] == target
    assert calls[0][1][0]["review_status"] == "accepted"


def test_github_token_uses_client_for_pr_input(monkeypatch):
    class Client:
        async def get_pr_diff(self, owner, repo, number):
            assert (owner, repo, number) == ("team", "project", 3)
            return DIFF

        async def get_pr_details(self, owner, repo, number):
            return {"head": {"sha": "abc"}}

    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr("app.review.GitHubMCPClient", Client)
    url = "https://github.com/team/project/pull/3"
    assert load_pr_diff(url) == DIFF.strip()
    assert load_pr_context(url) == {
        "owner": "team", "repo": "project", "pr_number": 3, "head_sha": "abc"}
