"""GitHub browsing/preview/start contracts, with deterministic remote data."""

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.config import AgentConfig
from agent.state import ReviewIssue
from agent.workflow import AnalysisResult
from app.session_service import ReviewSessionService
from backend.api.routes_github import router as github_router
from backend.api.routes_review import router as reviews_router
from github_integration.offline_mock import OfflineMockClient
from tools.rag_tools import KnowledgeRetrieverTool

DIFF = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old = 1\n+new = 2\n"


class BrowsableGitHub(OfflineMockClient):
    token = "test-token"
    head = "b" * 40
    diff = DIFF

    async def get_identity(self):
        return {"login": "reviewer", "private_token": "must-not-be-returned"}

    async def list_repositories(self, page=1, per_page=30):
        return [{"full_name": f"team/repo-{page}", "private": True, "default_branch": "main", "token": "hidden"}]

    async def list_pull_requests(self, owner, repo, **kwargs):
        return [{"number": 3, "title": "Update parser", "state": "open", "html_url": "https://github.com/team/repo/pull/3",
                 "head": {"ref": "feature"}, "base": {"ref": "main"}}]

    async def list_branches(self, owner, repo, **kwargs):
        return [{"name": "main", "commit": {"sha": "a" * 40}}, {"name": "feature", "commit": {"sha": self.head}}]

    async def list_commits(self, owner, repo, **kwargs):
        return [{"sha": self.head, "commit": {"message": "Update parser\nDetails"}, "html_url": "https://github.com/team/repo/commit/" + self.head}]

    async def get_commit(self, owner, repo, ref):
        return {"sha": "a" * 40 if ref == "main" else self.head if ref == "feature" else ref}

    async def get_pr_details(self, *args):
        return {"head": {"sha": self.head}}

    async def get_pr_diff(self, *args):
        return self.diff

    async def get_commit_diff(self, owner, repo, sha):
        assert len(sha) == 40
        return self.diff

    async def compare_diff(self, owner, repo, base, head):
        assert len(base) == len(head) == 40
        return self.diff


@pytest.fixture
def browser_api(tmp_path):
    github = BrowsableGitHub()
    posted = []
    rule = KnowledgeRetrieverTool().lookup('PEP8:E722')
    def finding(state):
        return AnalysisResult(issues=[ReviewIssue(confidence=0.8, file_path='x.py', line_number=1, severity='warning',
            description='Phát hiện giả lập để kiểm tra thao tác duyệt', suggested_fix='Gợi ý thử nghiệm', citations=[rule])], knowledge=[rule])
    service = ReviewSessionService(tmp_path / "check.db", analyzer=finding,
        config=AgentConfig(log_dir=str(tmp_path), console_log=False), publisher=lambda *args: posted.append(args) or [])
    app = FastAPI()
    app.include_router(github_router, prefix="/api/v1")
    app.include_router(reviews_router, prefix="/api/v1")
    app.state.github_client = github
    app.state.session_service = service
    with TestClient(app) as http:
        yield http, github, service, posted
    service.close()


def test_connection_lists_and_pagination_do_not_expose_tokens(browser_api):
    http, github, _service, _posted = browser_api
    assert http.get("/api/v1/github/connection").json() == {"connected": True, "login": "reviewer", "message": "GitHub đã kết nối"}
    repos = http.get("/api/v1/github/repositories?page=2").json()
    assert repos["items"][0]["full_name"] == "team/repo-2"
    assert "hidden" not in str(repos) and "test-token" not in str(repos)
    assert http.get("/api/v1/github/repositories?page=0").status_code == 422
    for kind in ("pulls", "branches", "commits"):
        assert http.get(f"/api/v1/github/repositories/team/repo/{kind}").json()["items"]
    github.token = ""
    assert not http.get("/api/v1/github/connection").json()["connected"]
    assert http.get("/api/v1/github/repositories").status_code == 400


@pytest.mark.parametrize("selection", [
    {"kind": "pr", "pr_number": 3},
    {"kind": "compare", "base": "main", "head": "feature"},
    {"kind": "commit", "commit": "feature"},
])
def test_preview_to_review_pins_selection_and_source(browser_api, selection):
    http, github, service, posted = browser_api
    selected = {"owner": "team", "repo": "repo", **selection}
    preview = http.post("/api/v1/github/preview", json=selected)
    assert preview.status_code == 200, preview.text
    snapshot = preview.json()
    if selection["kind"] == "compare":
        assert snapshot["selection"]["head"] == github.head
    created = http.post("/api/v1/reviews", json={"github_selection": snapshot["selection"],
                                               "expected_diff_sha256": snapshot["sha256"]})
    assert created.status_code == 201, created.text
    thread = created.json()["thread_id"]
    service.wait_for_idle(thread, timeout=30)
    detail = http.get(f"/api/v1/reviews/{thread}").json()
    assert detail["review_source"]["kind"] == selection["kind"]
    assert detail["review_source"]["github_context"]["head_sha"] == github.head
    assert bool(detail["github_pr"]) == (selection["kind"] == "pr")
    assert http.post(f"/api/v1/reviews/{thread}/decision", json={"action": "approve"}).status_code == 200
    assert not posted  # REST publishing is explicitly opt-in, even with a publisher.


def test_changed_pr_after_preview_requires_new_preview(browser_api):
    http, github, _service, _posted = browser_api
    selected = {"owner": "team", "repo": "repo", "kind": "pr", "pr_number": 3}
    preview = http.post("/api/v1/github/preview", json=selected).json()
    github.head = "c" * 40
    github.diff = DIFF.replace("new = 2", "new = 3")
    result = http.post("/api/v1/reviews", json={"github_selection": selected, "expected_diff_sha256": preview["sha256"]})
    assert result.status_code == 409


def test_mixed_commit_config_and_private_paths_surface_coverage(browser_api):
    http, github, service, _ = browser_api
    github.diff = (DIFF.replace("x.py", ".env.example") + DIFF.replace("x.py", ".streamlit/config.toml")
                   + DIFF.replace("x.py", ".env") + DIFF)
    selected = {"owner": "team", "repo": "repo", "kind": "commit", "commit": github.head}
    snapshot = http.post("/api/v1/github/preview", json=selected).json()
    created = http.post("/api/v1/reviews", json={"github_selection": snapshot["selection"],
        "expected_diff_sha256": snapshot["sha256"]})
    assert created.status_code == 201
    thread = created.json()["thread_id"]
    service.wait_for_idle(thread, timeout=30)
    detail = http.get(f"/api/v1/reviews/{thread}").json()
    assert detail["status"] == "awaiting_review"
    assert detail["completed_files"] == ["x.py", ".env.example", ".streamlit/config.toml"]
    assert detail["skipped_files"] == [{"file_path": ".env", "reason": "Protected/private path"}]
    assert detail["complete"] is False
    assert http.post(f"/api/v1/reviews/{thread}/decision", json={"action": "approve"}).json()["status"] == "incomplete"


def test_github_errors_are_sanitized(browser_api):
    http, github, _service, _posted = browser_api
    async def denied():
        response = httpx.Response(401, request=httpx.Request("GET", "https://api.github.com/user"))
        raise httpx.HTTPStatusError("contains-secret", request=response.request, response=response)
    github.get_identity = denied
    result = http.get("/api/v1/github/connection")
    assert result.status_code == 401 and "contains-secret" not in result.text


@pytest.mark.parametrize("kind", ["commit", "compare", "patch"])
def test_non_pr_review_cannot_record_a_merge_policy(browser_api, kind):
    http, github, service, _ = browser_api
    selected = {"owner": "team", "repo": "repo", "kind": kind}
    if kind == "commit":
        selected["commit"] = github.head
    elif kind == "compare":
        selected.update(base="main", head="feature")
    payload = {"diff": DIFF} if kind == "patch" else {"github_selection": selected}
    created = http.post("/api/v1/reviews", json=payload)
    assert created.status_code == 201
    thread = created.json()["thread_id"]
    service.wait_for_idle(thread, timeout=30)
    for policy in (True, False):
        result = http.post(f"/api/v1/reviews/{thread}/decision", json={"action": "approve", "merge_blocked": policy})
        assert result.status_code == 400
    assert http.get(f"/api/v1/reviews/{thread}").json()["status"] == "awaiting_review"
    result = http.post(f"/api/v1/reviews/{thread}/decision", json={"action": "approve"})
    assert result.status_code == 200
    assert "merge blocked" not in result.json()["report"]
