"""UI boundary and agent integration tests without network or API credentials."""

import json
from io import BytesIO
from unittest.mock import patch

import pytest

from agent.state import TokenUsage
from app.review import decode_patch, load_pr_diff, run_review, validate_diff


def test_input_validation():
    assert decode_patch(b"\xef\xbb\xbf+new line\n") == "+new line"
    with pytest.raises(ValueError, match="nonempty"):
        validate_diff("  ")
    with pytest.raises(ValueError, match="1 MB"):
        decode_patch(b"x" * 1_000_001)


def test_pr_url_only_accepts_github_pull_request():
    with pytest.raises(ValueError, match="GitHub PR URL"):
        load_pr_diff("https://example.com/owner/repo/pull/12")
    with patch("app.review.urlopen") as mocked:
        mocked.return_value.__enter__.return_value = BytesIO(b"diff --git a/x b/x\n+ok\n")
        assert load_pr_diff("https://github.com/owner/repo/pull/12") == "diff --git a/x b/x\n+ok"
        assert mocked.call_args.args[0].full_url.endswith("/pull/12.diff")


def test_run_review_returns_final_answer_and_trace(tmp_path):
    responses = iter([
        {"thought": "Inspect change", "action": "inspect", "action_input": {}},
        {"thought": "Done", "final_answer": "## Review\nNo issues found."},
    ])

    def fake_llm(_messages):
        return json.dumps(next(responses)), TokenUsage()

    from agent.dispatcher import ToolDispatcher

    dispatcher = ToolDispatcher()
    dispatcher.register(name="inspect", func=lambda: "Inspection complete")
    state = run_review("diff --git a/x b/x\n+ok", dispatcher=dispatcher,
                       llm_engine=fake_llm, log_dir=tmp_path)
    assert state.final_answer == "## Review\nNo issues found."
    assert len(state.steps) == 2
    assert state.steps[0].observation == "Inspection complete"
    assert len(list(tmp_path.glob("review_*.jsonl"))) == 1
