"""Pinned GitHub reads and reviewed publication; no external HTTP requests."""

import asyncio
import json
from functools import partial

import httpx
import pytest

from agent.config import AgentConfig
from agent.dispatcher import ToolDispatcher
from agent.state import TokenUsage
from agent.workflow import ReActAnalyzer
from app.review import fetch_pr_snapshot
from app.session_service import ReviewSessionService
from evals.phase2_cases import OfflineDemoLLM, load_cases
from github_integration.github_client import GitHubMCPClient
from github_integration.offline_mock import OfflineMockClient
from github_integration.tools import publish_accepted_issues, register_mcp_tools

TARGET = {"owner": "team", "repo": "project", "pr_number": 3, "head_sha": "mocksha123456789"}


def test_snapshot_rejects_head_race():
    class Changed(OfflineMockClient):
        calls = 0
        async def get_pr_details(self, *args):
            self.calls += 1
            return {"head": {"sha": str(self.calls)}}
    with pytest.raises(ValueError, match="head changed"):
        asyncio.run(fetch_pr_snapshot("team", "project", 3, Changed()))
    diff, target = asyncio.run(fetch_pr_snapshot("team", "project", 3, OfflineMockClient()))
    assert diff.startswith("diff --git") and target == TARGET


def test_tools_pin_repo_pr_and_head():
    class Client(OfflineMockClient):
        async def get_file_content(self, owner, repo, path, ref="main"):
            assert ref == TARGET["head_sha"]
            return "pinned file"
    dispatcher = ToolDispatcher()
    register_mcp_tools(dispatcher, Client(), target=TARGET, reviewed_diff="original reviewed diff")
    args = {"owner": "team", "repo": "project", "path": "helper.py"}
    assert dispatcher.dispatch("github_get_file", args).output == "pinned file"
    assert not dispatcher.dispatch("github_get_file", dict(args, ref="main")).success
    assert not dispatcher.dispatch("github_get_file", dict(args, repo="other")).success
    assert dispatcher.dispatch("github_get_pr_diff", {"owner": "team", "repo": "project", "pr_number": 3}).output == "original reviewed diff"
    assert not dispatcher.dispatch("github_get_pr_diff", {"owner": "team", "repo": "project", "pr_number": 4}).success
    assert all("publish" not in name for name in dispatcher.list_tool_names())


def test_analyzer_can_read_remote_dependency_at_pinned_head(tmp_path):
    class Client(OfflineMockClient):
        def __init__(self):
            super().__init__()
            self.reads = []
        async def get_file_content(self, *args):
            self.reads.append(args)
            return "DEPENDENCY_SOURCE"
    client = Client()
    calls = []
    def model(messages):
        calls.append(messages)
        if len(calls) == 1:
            assert "read_source" in messages[0]["content"]
            return json.dumps({"action": "read_source", "action_input": {"file_path": "helper.py"}}), TokenUsage()
        assert "DEPENDENCY_SOURCE" in messages[1]["content"]
        return json.dumps({"final_answer": '```json\n{"complete":true,"issues":[]}\n```'}), TokenUsage()
    analyzer = ReActAnalyzer(config=AgentConfig(log_dir=str(tmp_path), console_log=False),
                              github_client=client, llm_engine=model)
    target = {**TARGET, "head_sha": "a" * 40}
    result = analyzer({"thread_id": "remote", "files": [{"file_path": "x.py"}],
                       "diff": "+new=2", "task_description": "Review", "github_pr": target})
    assert result.complete and len(client.reads) == 1 and client.reads[0][-1] == target["head_sha"]


def test_session_publishes_after_human_decision_with_injected_client(tmp_path):
    client = OfflineMockClient()
    svc = ReviewSessionService(tmp_path / "db.sqlite3", llm_engine=OfflineDemoLLM(), github_client=client,
        config=AgentConfig(log_dir=str(tmp_path), console_log=False),
        publisher=partial(publish_accepted_issues, client=client))
    try:
        svc.start(load_cases()["security"].patch, thread_id="publish", github_pr=TARGET)
        svc.wait_for_idle("publish", timeout=30)
        assert svc.get_session("publish").github_pr == TARGET and not client.posted_comments
        result = svc.review("publish", {"action": "approve", "publish_to_github": True})
        assert result.status == "completed" and len(client.posted_comments) == 2
        publish_accepted_issues(TARGET, result.issues, client)
        assert len(client.posted_comments) == 2
    finally:
        svc.close()


def test_rest_client_contract_uses_expected_http(monkeypatch):
    requests = []
    def handler(request):
        requests.append(request)
        assert request.headers["Authorization"] == "Bearer test-token"
        if request.method == "POST":
            return httpx.Response(201, json={"id": 1, **json.loads(request.content)})
        if "/contents/" in request.url.path:
            assert request.url.params["ref"] == "pinned"
            return httpx.Response(200, text="source")
        if request.headers["Accept"] == "application/vnd.github.diff":
            return httpx.Response(200, text="patch")
        return httpx.Response(200, json={"head": {"sha": "pinned"}})
    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient
    monkeypatch.setattr("github_integration.github_client.httpx.AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs))
    async def exercise():
        client = GitHubMCPClient(token="test-token")
        assert (await client.get_pr_details("team", "project", 3))["head"]["sha"] == "pinned"
        assert await client.get_pr_diff("team", "project", 3) == "patch"
        assert await client.get_file_content("team", "project", "helper.py", "pinned") == "source"
        posted = await client.create_inline_comment("team", "project", 3, "pinned", "x.py", 4, "fix")
        assert posted["side"] == "RIGHT" and posted["commit_id"] == "pinned"
        assert (await client.submit_review("team", "project", 3, "REQUEST_CHANGES", human_approved=True))["event"] == "REQUEST_CHANGES"
    asyncio.run(exercise())
    assert len(requests) == 5
