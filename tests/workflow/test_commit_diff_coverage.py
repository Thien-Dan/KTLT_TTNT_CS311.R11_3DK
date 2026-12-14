"""Mixed real-world commits must retain valid files and disclose missing coverage."""

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.workflow import AnalysisResult, ReviewWorkflow
from tools.review_tools import git_diff_extractor


def patch(path, value="new = 2"):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old = 1\n+{value}\n"


def run(diff, tmp_path):
    states = []

    def analyze(state):
        states.append(state)
        return AnalysisResult(summary="Offline review")

    workflow = ReviewWorkflow(analyzer=analyze, retriever=lambda *args: [],
                              checkpointer=InMemorySaver(), repo_root=str(tmp_path))
    result = workflow.start(diff, thread_id="mixed-commit", require_human_review=False)
    return result, states, workflow.graph.get_state(workflow._config("mixed-commit")).values


@pytest.mark.parametrize("path", [".env.example", ".streamlit/config.toml", ".github/workflows/ci.yml", ".gitignore"])
def test_public_config_is_reviewed_alongside_code(tmp_path, path):
    result, states, state = run(patch(path) + patch("app.py"), tmp_path)
    assert result.status == "completed"
    assert result.completed_files == ["app.py", path]
    assert len(states) == 2 and not state["skipped_files"]


def test_private_binary_generated_and_oversized_files_do_not_abort_code(tmp_path):
    binary = "diff --git a/image.png b/image.png\nBinary files a/image.png and b/image.png differ\n"
    diff = (patch(".env", "NEVER_FORWARD_THIS_SECRET") + binary + patch("package-lock.json")
            + patch("large.py", "x" * 17000) + patch("app.py"))
    result, states, state = run(diff, tmp_path)
    assert result.status == "incomplete" and result.verdict == "incomplete"
    assert result.completed_files == ["app.py"]
    assert len(states) == 1
    assert "NEVER_FORWARD_THIS_SECRET" not in str(states)
    assert {item["file_path"] for item in state["skipped_files"]} == {".env", "large.py"}
    assert {item['file_path'] for item in state['ignored_files']} == {'image.png', 'package-lock.json'}
    assert "Tệp chưa phân tích" in result.report and "large.py" in result.report


@pytest.mark.parametrize("path", [".env", ".streamlit/secrets.toml", ".github/secrets.json", "credentials.json"])
def test_secret_only_commit_reports_explicit_reason_without_analyzing(tmp_path, path):
    result, states, state = run(patch(path), tmp_path)
    assert result.status == "failed" and not states
    assert "không có file" in result.error
    assert state["skipped_files"][0]["file_path"] == path
    assert path in result.report


def test_path_traversal_still_rejected(tmp_path):
    assert not git_diff_extractor(tmp_path, diff_text=patch("../outside.py"))["success"]


def test_large_last_file_reaches_incomplete_report(tmp_path):
    result, states, state = run(patch("app.py") + patch("large.py", "x" * 17000), tmp_path)
    assert len(states) == 1 and result.status == "incomplete"
    assert state["skipped_files"][0]["file_path"] == "large.py"
