"""Credential lifecycle and per-account review isolation without network calls."""

import hashlib

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.config import AgentConfig
from agent.workflow import AnalysisResult
from app.api_client import APIError, ReviewAPI
from app.session_service import ReviewSessionService
from backend.api.routes_github import router as github_router
from backend.api.routes_review import router as reviews_router
from backend.github_connections import GitHubConnections

DIFF = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old = 1\n+new = 2\n"


class GitHub:
    def __init__(self, token):
        self.token = token
        self.headers = {"Authorization": f"Bearer {token}"}

    async def get_identity(self):
        if self.token == "bad-secret":
            response = httpx.Response(401, request=httpx.Request("GET", "https://api.github.com/user"))
            raise httpx.HTTPStatusError(self.token, request=response.request, response=response)
        return {"id": 1 if self.token == "alice-secret" else 2, "login": self.token.split("-")[0]}

    async def list_repositories(self, **kwargs):
        return [{"full_name": f"{self.token.split('-')[0]}/repo"}]


@pytest.fixture
def connected_api(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.api.routes_github.GitHubMCPClient", GitHub)
    services = []

    def factory(client, identity):
        service = ReviewSessionService(tmp_path / str(identity["id"]) / "reviews.db",
            analyzer=lambda state: AnalysisResult(),
            config=AgentConfig(log_dir=str(tmp_path / str(identity["id"])), console_log=False),
            github_client=client)
        services.append(service)
        return service

    registry = GitHubConnections(factory)
    app = FastAPI()
    app.include_router(github_router, prefix="/api/v1")
    app.include_router(reviews_router, prefix="/api/v1")
    app.state.github_client = GitHub("environment-secret")
    app.state.github_connections = registry
    app.state.session_service = factory(app.state.github_client, {"id": 0})
    with TestClient(app) as http:
        yield http, registry, tmp_path
    registry.close()
    for service in services:
        service.close()


def connect(http, token):
    response = http.post("/api/v1/github/connection", json={"token": token})
    assert response.status_code == 200
    assert token not in response.text
    return {"X-Review-Session": response.json()["connection_id"]}


def test_accounts_are_isolated_and_credentials_never_checkpointed(connected_api, caplog):
    http, registry, directory = connected_api
    alice = connect(http, "alice-secret")
    bob = connect(http, "bob-secret")
    assert http.get("/api/v1/github/connection", headers=alice).json()["login"] == "alice"
    assert http.get("/api/v1/github/repositories", headers=bob).json()["items"][0]["full_name"] == "bob/repo"
    assert http.get("/api/v1/github/repositories").json()["items"][0]["full_name"] == "environment/repo"
    response = http.post("/api/v1/reviews", headers=alice, json={"diff": DIFF, "thread_id": "private-review"})
    assert response.status_code == 201
    registry.resolve(alice["X-Review-Session"]).service.wait_for_idle("private-review")
    assert http.get("/api/v1/reviews/private-review", headers=alice).status_code == 200
    assert http.get("/api/v1/reviews/private-review", headers=bob).status_code == 404
    assert http.get("/api/v1/reviews/private-review").status_code == 404
    for path in directory.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert b"alice-secret" not in content and b"bob-secret" not in content
            assert alice["X-Review-Session"].encode() not in content
    assert "alice-secret" not in caplog.text and "bob-secret" not in caplog.text


def test_disconnect_and_expiry_revoke_access_without_env_fallback(connected_api):
    http, registry, _ = connected_api
    headers = connect(http, "alice-secret")
    entry = registry.resolve(headers["X-Review-Session"])
    assert http.delete("/api/v1/github/connection", headers=headers).status_code == 200
    assert entry.client.token == "" and "Authorization" not in entry.client.headers
    assert http.get("/api/v1/reviews", headers=headers).status_code == 401
    headers = connect(http, "bob-secret")
    entry = registry.resolve(headers["X-Review-Session"])
    entry.touched -= 3601
    assert http.get("/api/v1/github/repositories", headers=headers).status_code == 401
    assert entry.client.token == ""
    assert not registry.entries


@pytest.mark.parametrize("payload", [{"token": "bad-secret"}, {"token": "white space"}, {"token": ["sensitive"]}, {"token": "x" * 5000}, {}])
def test_bad_credentials_are_not_echoed(connected_api, payload):
    http, _, _ = connected_api
    result = http.post("/api/v1/github/connection", json=payload)
    assert result.status_code in {400, 401}
    for secret in ("bad-secret", "white space", "sensitive", "x" * 100):
        assert secret not in result.text


def test_ui_client_keeps_handle_only_and_attaches_it_to_requests():
    requests = []

    def transport(request):
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"connection_id": "opaque-handle", "login": "alice"})
        return httpx.Response(200, json=[])

    api = ReviewAPI("https://backend", client=httpx.Client(base_url="https://backend", transport=httpx.MockTransport(transport)))
    assert api.connect("alice-secret") == "alice"
    assert "alice-secret" not in repr(vars(api))
    api.sessions()
    assert requests[-1].headers["X-Review-Session"] == "opaque-handle"
    assert "alice-secret" not in str(requests[-1].headers)
    api.disconnect()
    assert api.workspace_key is None
    unsafe = ReviewAPI("http://remote.example")
    with pytest.raises(APIError, match="HTTPS"):
        unsafe.connect("alice-secret")


def test_registry_capacity_and_hashed_handles(connected_api):
    http, registry, _ = connected_api
    registry.capacity = 1
    headers = connect(http, "alice-secret")
    handle = headers["X-Review-Session"]
    assert list(registry.entries) == [hashlib.sha256(handle.encode()).hexdigest()]
    assert http.post("/api/v1/github/connection", json={"token": "bob-secret"}).status_code == 429


def test_real_lifespan_builds_account_namespace(tmp_path, monkeypatch):
    from backend.main import create_app, settings

    monkeypatch.setattr("backend.api.routes_github.GitHubMCPClient", GitHub)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "default.db"))
    monkeypatch.setattr(settings, "github_token", "")
    app = create_app()
    with TestClient(app) as http:
        headers = connect(http, "alice-secret")
        workspace = app.state.github_connections.resolve(headers["X-Review-Session"])
        account = hashlib.sha256(b"1:alice").hexdigest()[:24]
        assert workspace.service.db_path == str(tmp_path / "github_workspaces" / account / "checkpoints.db")
        assert workspace.service.github_client is workspace.client
        assert workspace.service.publisher is not None
        assert workspace.service.config.log_dir == str(tmp_path / "github_workspaces" / account / "traces")
        assert workspace.service is not app.state.session_service
    assert workspace.client.token == ""
