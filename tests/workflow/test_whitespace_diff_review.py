"""Whitespace must reach review, without being dropped or automatically approved."""

import subprocess

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.compressor import classify_diff_change, compress_diff
from agent.conversation import SnapshotIndex
from agent.workflow import AnalysisResult, ReviewWorkflow, _build_analysis_context


def patch(path, body):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n" + body


HTML = patch(
    "view.html", "@@ -1,3 +1,4 @@\n <div>\n+    \n <span>Text</span>\n </div>\n"
)
SQL = patch(
    "schema.sql",
    "@@ -1 +1 @@\n-ALTER TABLE Notifications ADD INDEX idx_user_unread (user_id, is_read);\n\\ No newline at end of file\n+ALTER TABLE Notifications ADD INDEX idx_user_unread (user_id, is_read);\n",
)


@pytest.mark.parametrize(
    ("before", "body"),
    [
        ("<div>\n</div>\n", "@@ -1,0 +2 @@\n+\n"),
        ("<div>\n\n</div>\n", "@@ -2 +1,0 @@\n-\n"),
        ("", "@@ -0,0 +1 @@\n+\n"),
        (
            "value = 1",
            "@@ -1 +1 @@\n-value = 1\n\\ No newline at end of file\n+value = 1\n",
        ),
        (
            "value = 1\n",
            "@@ -1 +1 @@\n-value = 1\n+value = 1\n\\ No newline at end of file\n",
        ),
    ],
)
def test_compressed_whitespace_patch_still_applies_with_zero_context(
    tmp_path, before, body
):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "view.html").write_bytes(before.encode())
    raw = patch("view.html", body)
    compressed = compress_diff(raw, max_context_lines=0) + "\n"
    assert "@@" in compressed
    if "\\ No newline" in raw:
        assert "\\ No newline" in compressed
    subprocess.run(
        ["git", "-c", "core.autocrlf=false", "apply", "--check", "--unidiff-zero", "-"],
        input=compressed.encode(),
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )


def test_blank_lines_are_retained_and_not_counted_as_missing_coverage():
    calls = []

    def analyze(state):
        calls.append(state)
        if state["files"][0]["file_path"] == "view.html":
            assert "+    " in state["compressed_context"]
            assert "blank_lines_only" in _build_analysis_context(state)
        return AnalysisResult()

    workflow = ReviewWorkflow(
        analyzer=analyze, checkpointer=InMemorySaver(), retriever=lambda *args: []
    )
    result = workflow.start(
        SQL
        + patch("view.css", "@@ -1 +1 @@\n-a { color: red; }\n+a { color: blue; }\n")
        + HTML,
        require_human_review=False,
    )
    state = workflow.graph.get_state(workflow._config(result.thread_id)).values
    assert result.status == "completed" and result.total_files == 3
    assert result.completed_files == ["schema.sql", "view.css", "view.html"]
    assert (
        len(calls) == 3 and state["skipped_files"] == [] and state["analysis_complete"]
    )


@pytest.mark.parametrize("tag", ["pre", "textarea", "script", "template"])
def test_whitespace_sensitive_markup_is_reviewed_without_automatic_approval(tag):
    calls = []
    diff = patch("view.html", f"@@ -1,3 +1,4 @@\n <{tag}>\n first\n+\n </{tag}>\n")

    def analyze(state):
        calls.append(state)
        assert "+" in state["compressed_context"].splitlines()
        assert f"<{tag}>" in state["compressed_context"]
        assert "Do not automatically approve" in _build_analysis_context(state)
        return AnalysisResult(complete=False)

    workflow = ReviewWorkflow(
        analyzer=analyze, checkpointer=InMemorySaver(), retriever=lambda *args: []
    )
    result = workflow.start(diff, require_human_review=False)
    assert len(calls) == 1 and result.status == "incomplete"
    assert result.completed_files == [] and result.attempted_files == ["view.html"]


def test_indentation_change_is_content_not_a_blank_line_change():
    diff = patch(
        "logic.py", "@@ -1,2 +1,2 @@\n if ready:\n-    run()\n+        run()\n"
    )
    assert classify_diff_change(diff) == "content"
    assert "+        run()" in compress_diff(diff)


def test_blank_line_inside_python_string_still_reaches_analyzer():
    diff = patch("text.py", '@@ -1,4 +1,5 @@\n text = """\n first\n+\n last\n """\n')
    calls = []

    def analyze(state):
        calls.append(state)
        assert "+" in state["compressed_context"].splitlines()
        return AnalysisResult(complete=False)

    workflow = ReviewWorkflow(
        analyzer=analyze, checkpointer=InMemorySaver(), retriever=lambda *args: []
    )
    assert workflow.start(diff, require_human_review=False).status == "incomplete"
    assert len(calls) == 1


def test_eof_newline_is_not_presented_as_new_sql_index_to_review_or_chat():
    assert classify_diff_change(SQL) == "eof_newline_only"
    context = _build_analysis_context({"diff": SQL})
    assert "only the end-of-file newline marker differs" in context
    assert "Do not describe existing SQL indexes" in context
    assert SnapshotIndex(SQL).files()[0]["change_kind"] == "eof_newline_only"


def test_real_sql_change_with_eof_marker_is_still_content():
    changed = SQL.replace(
        "+ALTER TABLE Notifications ADD INDEX idx_user_unread (user_id, is_read);",
        "+ALTER TABLE Notifications ADD INDEX idx_user_unread (is_read);",
    )
    assert classify_diff_change(changed) == "content"
    assert "eof_newline_only" not in _build_analysis_context({"diff": changed})


def test_permission_change_is_not_misclassified_as_only_newline():
    changed = SQL.replace(
        "--- a/schema.sql", "old mode 100644\nnew mode 100755\n--- a/schema.sql"
    )
    assert classify_diff_change(changed) == "content"


def test_an_empty_custom_compressor_is_still_an_actual_coverage_gap():
    workflow = ReviewWorkflow(
        analyzer=lambda _: pytest.fail("Missing context must not be approved"),
        compressor=lambda *args: "",
        checkpointer=InMemorySaver(),
        retriever=lambda *args: [],
    )
    result = workflow.start(HTML, require_human_review=False)
    assert result.status == "incomplete" and result.completed_files == []
