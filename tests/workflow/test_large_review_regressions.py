"""Regressions from the multi-file Local-RAG session, using synthetic offline inputs."""

import json
from dataclasses import asdict

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.compressor import estimate_tokens
from agent.config import AgentConfig
from agent.conversation import ConversationAgent, SnapshotIndex
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_output import AnalysisFailure
from agent.state import TokenUsage
from agent.workflow import (
    AnalysisResult,
    ReActAnalyzer,
    ReviewWorkflow,
    _build_analysis_context,
)
from app.session_service import SessionView
from rag.retriever import KnowledgeRetrieverTool
from tools.review_tools import _private_patch


def patch(path, code="value = 2"):
    lines = code.splitlines()
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
        + "\n".join("+" + line for line in lines)
        + "\n"
    )


def config(tmp_path):
    return AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path / "traces"))


def chat(tmp_path, engine, diff=None):
    return ConversationAgent(config=config(tmp_path), llm_engine=engine).answer(
        snapshot={
            "diff": diff or patch("app.py"),
            "sha256": "saved-sha",
            "source": {"label": "Synthetic snapshot"},
        },
        review=asdict(
            SessionView(
                "thread", "draft", summary="Chưa phân tích toàn bộ.", complete=False
            )
        ),
        question="Cấu trúc hệ thống và workflow có vấn đề gì không?",
        history=[],
        turn_id="synthetic",
        cancelled=lambda: False,
        progress=lambda _: None,
    )


def test_chat_reserves_synthesis_instead_of_reading_until_exhaustion(tmp_path):
    calls = []

    def engine(messages):
        calls.append(messages)
        value = (
            {
                "final_answer": {
                    "answer": "Mới đọc bản đồ tệp; chưa thể kết luận logic toàn hệ thống.",
                    "citation_ids": ["review:summary"],
                }
            }
            if "FINAL SYNTHESIS:" in messages[1]["content"]
            else {
                "action": "list_changed_files",
                "action_input": {"offset": len(calls), "limit": 1},
            }
        )
        return json.dumps(value), TokenUsage(prompt_tokens=10, completion_tokens=2)

    result = chat(tmp_path, engine)
    assert len(calls) == 5 and result["token_usage"]["total_tokens"] == 60
    assert result["answer"].startswith("Mới đọc")


def test_uncooperative_chat_reports_iteration_limit_not_schema_error(tmp_path):
    calls = []

    def engine(messages):
        calls.append(messages)
        return json.dumps(
            {
                "action": "list_changed_files",
                "action_input": {"offset": len(calls), "limit": 1},
            }
        ), TokenUsage(prompt_tokens=10, completion_tokens=2)

    with pytest.raises(AnalysisFailure) as error:
        chat(tmp_path, engine)
    assert error.value.code == "conversation_iteration_limit"
    assert error.value.token_usage.total_tokens == 72 and len(calls) == 6


def test_workflow_map_and_batched_reads_produce_grounded_answer(tmp_path):
    paths = ["app/main.py", "app/services/rag/chat_pipeline.py", "app/api/upload.py"]
    diff = "".join(
        patch(path, "from app.db import connection\ndef run():\n    return 2")
        for path in paths
    )
    index = SnapshotIndex(diff)
    ids = [index.read(path, 1, 25)["citation_id"] for path in paths]
    responses = iter(
        [
            {"action": "inspect_workflow", "action_input": {}},
            {"action": "read_files", "action_input": {"file_paths": paths}},
            {
                "final_answer": {
                    "answer": "Các điểm vào và luồng xử lý đã được đọc; vẫn thiếu ngữ cảnh ngoài snapshot.",
                    "citation_ids": ids,
                }
            },
        ]
    )
    prompts = []

    def engine(messages):
        prompts.append(messages)
        return json.dumps(next(responses)), TokenUsage()

    result = chat(tmp_path, engine, diff)
    assert len(result["citations"]) == 3
    assert all(path in prompts[2][1]["content"] for path in paths)
    assert "return 2" in prompts[2][1]["content"]
    assert '"type": "array"' in prompts[0][0]["content"]


def test_citation_identity_stays_stable_when_new_config_becomes_readable():
    code = patch("app.py")
    before = SnapshotIndex(code).read("app.py")["citation_id"]
    after = SnapshotIndex(patch(".dockerignore", ".env\n.git") + code).read("app.py")[
        "citation_id"
    ]
    assert before == after


@pytest.mark.parametrize(
    "name",
    [
        ".dockerignore",
        "frontend/.dockerignore",
        "frontend/.gitignore",
        "Dockerfile.prod.dockerignore",
    ],
)
def test_public_ignore_config_is_readable(name):
    assert not _private_patch(name)
    assert name in SnapshotIndex(patch(name, ".env")).blocks


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        "frontend/.env",
        "logs/.dockerignore",
        ".git/.gitignore",
        ".private/.env.example",
    ],
)
def test_protected_paths_remain_blocked(name):
    assert _private_patch(name)
    assert not SnapshotIndex(patch(name, "PRIVATE_TEST_ONLY")).blocks


def test_analysis_context_does_not_duplicate_source_lines():
    doc = patch(
        "README.md", "\n".join(f"Documentation marker {i:04}" for i in range(540))
    )
    text = _build_analysis_context({"diff": doc, "files": [{"file_path": "README.md"}]})
    assert text.count("Documentation marker 0123") == 1
    assert estimate_tokens(text) < 5000
    assert "+124|Documentation marker 0123" in text


def test_large_readme_does_not_stop_four_roles_before_python_files(tmp_path):
    prompts = []

    def engine(messages):
        prompts.append(messages)
        assert (
            estimate_tokens("".join(message["content"] for message in messages))
            <= config(tmp_path).max_prompt_tokens
        )
        return json.dumps(
            {"final_answer": {"complete": True, "issues": []}}
        ), TokenUsage(prompt_tokens=3, completion_tokens=1)

    orchestrator = MultiAgentOrchestrator(
        config=config(tmp_path),
        db_path=str(tmp_path / "specialists.db"),
        llm_engines={role: engine for role in ("security", "perf", "style", "test")},
    )
    workflow = ReviewWorkflow(
        analyzer=orchestrator.analyze,
        checkpointer=InMemorySaver(),
        retriever=lambda *args: [],
    )
    diff = patch(
        "README.md", "\n".join(f"Documentation marker {i:04}" for i in range(540))
    ) + patch("app.py")
    result = workflow.start(
        diff, require_human_review=False, continue_on_file_error=True
    )
    assert result.status == "completed" and result.completed_files == [
        "app.py",
        "README.md",
    ]
    assert len(prompts) == 8


def test_docker_analyzer_receives_ignore_mitigation_from_same_snapshot(tmp_path):
    prompts = []

    def engine(messages):
        prompts.append(messages)
        if "COPY . ." in messages[1]["content"]:
            assert "### Related configuration" in messages[1]["content"]
            assert (
                "+.env" in messages[1]["content"]
                and "does not prove a secret leak" in messages[1]["content"]
            )
        assert "DO_NOT_SEND_FAKE_CONFIG" not in str(messages)
        return json.dumps(
            {"final_answer": {"complete": True, "issues": []}}
        ), TokenUsage()

    workflow = ReviewWorkflow(
        analyzer=ReActAnalyzer(config=config(tmp_path), llm_engine=engine),
        checkpointer=InMemorySaver(),
        retriever=lambda *args: [],
    )
    diff = (
        patch(".env", "DO_NOT_SEND_FAKE_CONFIG")
        + patch(".dockerignore", ".env\n.git")
        + patch("Dockerfile", "FROM python:3.13-slim\nCOPY . .")
    )
    result = workflow.start(diff, require_human_review=False)
    assert (
        result.completed_files == [".dockerignore", "Dockerfile"] and len(prompts) == 2
    )


def test_file_failure_keeps_usage_and_continues_without_clean_verdict():
    seen = []

    def analyze(state):
        path = state["files"][0]["file_path"]
        seen.append(path)
        if path == "README.md":
            raise AnalysisFailure(
                "prompt_budget_exceeded",
                "Tệp vượt ngân sách.",
                token_usage=TokenUsage(prompt_tokens=20, completion_tokens=3),
            )
        return AnalysisResult(
            token_usage=TokenUsage(prompt_tokens=4, completion_tokens=1)
        )

    workflow = ReviewWorkflow(
        analyzer=analyze, checkpointer=InMemorySaver(), retriever=lambda *args: []
    )
    result = workflow.start(
        patch("first.py") + patch("README.md") + patch("last.py"),
        require_human_review=False,
        continue_on_file_error=True,
    )
    state = workflow.graph.get_state(workflow._config(result.thread_id)).values
    assert seen == ["first.py", "last.py", "README.md"]
    assert result.status == "incomplete" and result.completed_files == [
        "first.py",
        "last.py",
    ]
    assert state["token_usage"]["total_tokens"] == 33
    assert state["skipped_files"][0]["file_path"] == "README.md"
    assert not state["analysis_complete"] and result.total_files == 3


def test_all_file_failures_are_reported_as_failed():
    def analyze(state):
        raise AnalysisFailure("invalid_review_output", "Kết quả chưa hợp lệ.")

    workflow = ReviewWorkflow(
        analyzer=analyze, checkpointer=InMemorySaver(), retriever=lambda *args: []
    )
    result = workflow.start(
        patch("one.py") + patch("two.py"), continue_on_file_error=True
    )
    assert result.status == "failed" and result.verdict == "error"
    assert "one.py" in result.report and "two.py" in result.report


def test_global_configuration_error_stops_without_spending_on_remaining_files():
    calls = []

    def analyze(state):
        calls.append(state["files"][0]["file_path"])
        raise AnalysisFailure("configuration_error", "Cấu hình mô hình không hợp lệ.")

    workflow = ReviewWorkflow(
        analyzer=analyze, checkpointer=InMemorySaver(), retriever=lambda *args: []
    )
    result = workflow.start(
        patch("one.py") + patch("two.py"), continue_on_file_error=True
    )
    assert result.status == "failed" and calls == ["one.py"]


def test_docker_retrieval_does_not_fill_results_with_python_rules():
    retriever = KnowledgeRetrieverTool()
    rows = retriever.search_relevant(
        "Docker container run as non-root user Dockerfile security"
    )
    assert not rows
    rows = retriever.search_relevant("Docker image secrets credentials COPY .env")
    assert "OWASP-CS:Secrets" in {row["rule_id"] for row in rows}
    assert not any(
        "python" in row["languages"] and "any" not in row["languages"] for row in rows
    )
