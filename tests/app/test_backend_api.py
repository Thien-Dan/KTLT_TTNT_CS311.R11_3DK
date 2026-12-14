"""Real FastAPI/service/SQLite integration with offline model and GitHub boundaries."""

import asyncio
import json
from contextlib import contextmanager
from dataclasses import replace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import backend.main as backend
from agent.config import AgentConfig
from agent.multi_graph import MultiAgentOrchestrator
from agent.state import TokenUsage
from agent.workflow import AnalysisResult
from app.session_service import ReviewSessionService, SessionView
from backend.api.routes_review import _cursor_id, stream_trace
from evals.phase2_cases import HUMAN_EDIT, OfflineDemoLLM, load_cases
from github_integration.offline_mock import OfflineMockClient


@pytest.fixture
def running_backend(tmp_path, monkeypatch):
    @contextmanager
    def start(*, empty=False, multi=True):
        client = OfflineMockClient()
        models = {role: 0 for role in ("security", "perf", "style", "test")}
        offline = OfflineDemoLLM()
        def engine(role):
            def call(messages):
                models[role] += 1
                if role == "security" and not empty:
                    return offline(messages)
                return json.dumps({"final_answer": '```json\n{"complete":true,"issues":[]}\n```'}), TokenUsage(prompt_tokens=5, completion_tokens=2)
            return call
        settings = replace(backend.settings, db_path=str(tmp_path / "check.db"), repo_root=str(tmp_path),
                           enable_multi_agent=multi, github_token="unit-test")
        config = AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path))
        monkeypatch.setattr(backend, "settings", settings)
        monkeypatch.setattr(backend, "agent_config", config)
        monkeypatch.setattr(backend, "GitHubMCPClient", lambda **kwargs: client)
        monkeypatch.setattr(backend, "MultiAgentOrchestrator", lambda **kwargs: MultiAgentOrchestrator(
            **kwargs, llm_engines={role: engine(role) for role in models}))
        app = backend.create_app()
        with TestClient(app) as http:
            yield http, app.state.session_service, client, models
        assert app.state.orchestrator is None and app.state.github_client is None
        assert app.state.session_service._closed
    return start


def test_api_pr_runs_all_roles_and_publishes_only_after_edited_decision(running_backend):
    with running_backend() as (http, service, github, calls):
        assert http.get("/healthz").json()["mode"] == "multi-agent"
        response = http.post("/api/v1/reviews", json={"pr_url": "https://github.com/team/project/pull/3",
                                                    "thread_id": "api-pr"})
        assert response.status_code == 201
        service.wait_for_idle("api-pr", timeout=30)
        pending = http.get("/api/v1/reviews/api-pr").json()
        assert pending["status"] == "awaiting_review", pending
        assert set(calls.values()) == {1} and len(pending["issues"]) == 2
        assert set(pending["multi_agent_findings"]) == set(calls)
        assert pending["token_usage"]["total_tokens"] > 0
        assert service.get_session("api-pr").github_pr["head_sha"] == "mocksha123456789"
        assert not github.posted_comments
        result = http.post("/api/v1/reviews/api-pr/decision", json={"action": "edit",
            "updates": [{"index": 1, "suggested_fix": HUMAN_EDIT}], "merge_blocked": True, "publish_to_github": True})
        assert result.status_code == 200 and result.json()["status"] == "completed"
        assert result.json()["verdict"] == "changes_requested" and HUMAN_EDIT in result.json()["report"]
        assert len(github.posted_comments) == 2 and HUMAN_EDIT in github.posted_comments[1]["body"]
        assert http.get("/api/v1/reviews").json()[0]["thread_id"] == "api-pr"
        trace = http.get("/api/v1/reviews/api-pr/trace").text
        assert all(f'"agent_role": "{role}"' in trace for role in calls)
        assert "event: status" in trace and '"status": "completed"' in trace


def test_api_pause_restart_resume_does_not_repeat_files(running_backend):
    cases = load_cases()
    with running_backend(empty=True) as (http, service, _github, calls):
        created = http.post("/api/v1/reviews", json={"diff": cases["security"].patch + "\n" + cases["style"].patch,
                                                    "thread_id": "restart", "pause_after_files": 1})
        assert created.status_code == 201
        service.wait_for_idle("restart", timeout=30)
        assert service.get_session("restart").status == "paused"
        assert len(service.get_session("restart").completed_files) == 1
        assert set(calls.values()) == {1}
    with running_backend(empty=True) as (http, service, _github, calls):
        assert http.post("/api/v1/reviews/restart/resume").status_code == 200
        service.wait_for_idle("restart", timeout=30)
        result = http.get("/api/v1/reviews/restart").json()
        assert result["status"] == "completed" and len(result["completed_files"]) == 2
        assert set(calls.values()) == {1}
        assert result["issues"] == [] and result["report"]


def test_http_error_contract_and_disabled_mode(running_backend):
    with running_backend(multi=False) as (http, _service, _client, _calls):
        assert http.get("/healthz").json()["mode"] == "single-agent"
        assert http.get("/api/v1/reviews/missing").status_code == 404
        for operation in ("pause", "resume", "decision"):
            response = http.post(f"/api/v1/reviews/missing/{operation}",
                                 **({"json": {"action": "approve"}} if operation == "decision" else {}))
            assert response.status_code == 404
        assert http.post("/api/v1/reviews", json={}).status_code == 422
        assert http.post("/api/v1/reviews", json={"diff": " "}).status_code == 400


@pytest.fixture
def traces(tmp_path, monkeypatch):
    service = ReviewSessionService(tmp_path / "check.db", analyzer=lambda state: AnalysisResult(),
        config=AgentConfig(log_dir=str(tmp_path)), trace_roles=("security", "perf", "style", "test"))
    monkeypatch.setattr(service, "get_session", lambda thread: SessionView(thread, "completed"))
    yield service, tmp_path
    service.close()


def read_events(service, **kwargs):
    async def collect():
        response = await stream_trace("trace", service, poll_interval=.1, **kwargs)
        return [event async for event in response.body_iterator]
    return asyncio.run(asyncio.wait_for(collect(), timeout=3))


def test_sse_over_100_records_reconnect_and_role_traces(traces):
    service, root = traces
    path = root / "graph_trace.jsonl"
    path.write_text("".join(json.dumps({"type": "step", "seq": n}) + "\n" for n in range(153)), encoding="utf-8")
    for role in service.trace_roles:
        (root / f"graph_trace_{role}.jsonl").write_text(json.dumps({"type": "step", "agent_role": role}) + "\n", encoding="utf-8")
    first = read_events(service)
    assert len([event for event in first if event["event"] == "step"]) == 153 + len(service.trace_roles)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps({"type": "step", "seq": 153}) + "\n")
    resumed = read_events(service, last_event_id=first[-1]["id"])
    assert len(resumed) == 2 and json.loads(resumed[0]["data"])["seq"] == 153
    filtered = read_events(service, role="security")
    assert not any(json.loads(e["data"]).get("agent_role") in {"perf", "style"} for e in filtered)


def test_trace_partial_line_and_terminal_final_drain(traces, monkeypatch):
    service, root = traces
    path = root / "graph_trace.jsonl"
    path.write_text('{"type":"step",', encoding="utf-8")
    assert not list(service.get_trace_since("trace", {}))
    with path.open("a", encoding="utf-8") as file:
        file.write('"seq":1}\n')
    calls = []
    def view(thread):
        calls.append(True)
        if len(calls) == 2:
            with path.open("a", encoding="utf-8") as file:
                file.write('{"type":"step","seq":2}\n')
        return SessionView(thread, "incomplete", verdict="incomplete")
    monkeypatch.setattr(service, "get_session", view)
    events = read_events(service)
    assert [json.loads(e["data"])["seq"] for e in events if e["event"] == "step"] == [1, 2]
    assert events[-1]["event"] == "status" and json.loads(events[-1]["data"])["status"] == "incomplete"


@pytest.mark.parametrize("cursor", ["broken", _cursor_id({"main": -1}), _cursor_id({"unknown": 0})])
def test_sse_rejects_invalid_cursor(traces, cursor):
    with pytest.raises(HTTPException) as error:
        read_events(traces[0], last_event_id=cursor)
    assert error.value.status_code == 400
