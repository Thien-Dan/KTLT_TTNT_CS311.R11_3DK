"""Evaluation PRs are reproducible, hide the answers, and follow the product's review path."""

import json
from collections import Counter
from pathlib import Path
from typing import get_args

import pytest

from agent.config import AgentConfig
from agent.state import TokenUsage
from evals.prs.make_pr import PRS, LocalSource, build_pr, git
from evals.run import case_ids, grade, mock_engine, review_pr, split_ids
from evals.score import Category, load_truth

ROLES = ("scan", "security", "perf", "style", "test")
TRUTH = ("- {id: PR01-B1, file: app/new0.py, line: 1, line_range: [1, 1], "
         "category: logic, severity: major, description: hidden-answer}\n")


def make_case(tmp_path: Path, files: int):
    """Create a target repo with one helper file, and a PR that adds `files` new files."""
    target, prs = tmp_path / "target", tmp_path / "prs"
    (target / "app").mkdir(parents=True)
    (target / "app" / "helper.py").write_text("LIMIT = 'đầy'\n", encoding="utf-8", newline="\n")
    git("init", "-q", cwd=target)
    git("add", "-A", cwd=target)
    git("commit", "-q", "-m", "base", cwd=target)
    base = git("rev-parse", "HEAD", cwd=target).strip()
    (prs / "PR01").mkdir(parents=True)
    patch = "".join(
        f"diff --git a/app/new{i}.py b/app/new{i}.py\nnew file mode 100644\n--- /dev/null\n"
        f"+++ b/app/new{i}.py\n@@ -0,0 +1 @@\n+VALUE = {i}\n" for i in range(files))
    (prs / "PR01" / "change.patch").write_text(patch, encoding="utf-8", newline="\n")
    (prs / "PR01" / "truth.yaml").write_text(TRUTH, encoding="utf-8")
    return target, prs, base


def config():
    return AgentConfig(api_key="", console_log=False)


def test_rebuilding_a_pr_gives_the_same_commit_without_the_answers(tmp_path):
    target, prs, base = make_case(tmp_path, 1)
    first = build_pr("PR01", target, tmp_path / "a", base=base, prs=prs)
    second = build_pr("PR01", target, tmp_path / "b", base=base, prs=prs)
    assert first.head_sha == second.head_sha != base
    assert first.diff == second.diff and first.diff.startswith("diff --git a/app/new0.py b/app/new0.py")

    source = LocalSource(first.repo)
    assert source.get_file_content("", "", "app/helper.py", first.head_sha) == "LIMIT = 'đầy'\n"
    assert [row["path"] for row in source.get_tree("", "", first.head_sha)["tree"]] == ["app/helper.py", "app/new0.py"]
    assert not list(first.repo.rglob("truth.yaml"))
    with pytest.raises(ValueError, match="File not found"):
        source.get_file_content("", "", "truth.yaml", first.head_sha)


def test_review_reads_unchanged_files_and_is_graded_afterwards(tmp_path):
    target, prs, base = make_case(tmp_path, 1)
    pr = build_pr("PR01", target, tmp_path / "repo", base=base, prs=prs)
    prompts = []

    def security(messages):
        prompts.append(json.dumps(messages, ensure_ascii=False))
        if len(prompts) == 1:
            action = {"action": "read_source", "action_input": {"file_path": "app/helper.py"}}
            return json.dumps(action), TokenUsage(prompt_tokens=5)
        return mock_engine(messages)

    review = review_pr(pr, tmp_path / "run", config(),
                       dict.fromkeys(ROLES, mock_engine) | {"security": security})
    assert review["status"] == "completed", review
    assert "LIMIT = 'đầy'" in prompts[1]  # helper.py is not part of the diff.
    assert not any("hidden-answer" in prompt for prompt in prompts)
    assert review["token_usage"]["prompt_tokens"] == 5
    assert list((tmp_path / "run" / "traces").glob("*.jsonl"))
    scores = grade([json.loads(json.dumps(review))], prs)
    assert (scores["completed"], scores["overall"]["fn"]) == (1, 1)


def counting_engines(calls):
    def counting(role):
        def engine(messages):
            calls[role] += 1
            return mock_engine(messages)
        return engine

    return {role: counting(role) for role in calls}


def test_large_pr_uses_the_same_scan_pass_as_the_product(tmp_path):
    target, prs, base = make_case(tmp_path, 12)
    pr = build_pr("PR01", target, tmp_path / "repo", base=base, prs=prs)
    calls = dict.fromkeys(ROLES, 0)

    review = review_pr(pr, tmp_path / "run", config(), counting_engines(calls))
    assert review["status"] == "completed" and calls["scan"] == 12


def test_single_agent_never_calls_the_scan_or_specialists(tmp_path):
    target, prs, base = make_case(tmp_path, 12)
    pr = build_pr("PR01", target, tmp_path / "repo", base=base, prs=prs)
    calls = dict.fromkeys(("single", *ROLES), 0)

    review = review_pr(pr, tmp_path / "run", config(), counting_engines(calls), "single")
    assert review["status"] == "completed"
    assert calls == {"single": 12, **dict.fromkeys(ROLES, 0)}


def test_crashed_review_is_kept_as_a_failed_case(tmp_path, monkeypatch):
    target, prs, base = make_case(tmp_path, 1)
    pr = build_pr("PR01", target, tmp_path / "repo", base=base, prs=prs)

    def crash(*_args, **_kwargs):
        raise RuntimeError("request data")

    monkeypatch.setattr("evals.run.ReviewWorkflow.start", crash)
    review = review_pr(pr, tmp_path / "run", config(), dict.fromkeys(ROLES, mock_engine))
    assert (review["status"], review["error"], review["issues"]) == ("failed", "RuntimeError", [])
    assert grade([review], prs)["overall"]["recall"] == 0


def test_pr_set_meets_the_brief_and_every_bug_is_on_a_changed_file():
    ids = case_ids()
    truth = {pr_id: load_truth(PRS / pr_id / "truth.yaml") for pr_id in ids}
    bugs = [issue for issues in truth.values() for issue in issues]
    assert sum(1 <= len(issues) <= 3 for issues in truth.values()) >= 15
    assert sum(not issues for issues in truth.values()) >= 5
    assert len(bugs) >= 25 and len({issue.id for issue in bugs}) == len(bugs)
    per_category = Counter(issue.category for issue in bugs)
    assert all(per_category[name] >= 3 for name in get_args(Category))
    for pr_id, issues in truth.items():
        patch = (PRS / pr_id / "change.patch").read_text(encoding="utf-8").splitlines()
        assert all(issue.id.startswith(pr_id) and f"+++ b/{issue.file}" in patch for issue in issues)


def test_large_prs_have_the_required_size():
    large01, large02 = ((PRS / name / "change.patch").read_text(encoding="utf-8") for name in split_ids("large"))
    assert large01.count("diff --git ") == 40
    assert "+++ b/app/services/supplier.py" in large01  # The broken caller is in the PR, in another file.
    lockfile = large02.split("+++ b/package-lock.json")[1].split("diff --git ")[0]
    assert sum(line.startswith("+") for line in lockfile.splitlines()) == 5000
    assert len(lockfile) > 400_000


def test_splits_cover_every_pr_once_and_are_scored_separately():
    dev, holdout = split_ids("dev"), split_ids("holdout")
    assert sorted(dev + holdout) == case_ids()
    assert (len(dev), len(holdout)) == (13, 7)
    large = split_ids("large")
    assert large == ["LARGE01", "LARGE02"]
    scores = grade([{"id": pr_id, "issues": [], "status": "completed"} for pr_id in case_ids() + large])
    assert [scores["splits"][name]["cases"] for name in ("dev", "holdout", "large")] == [13, 7, 2]
    # Large PRs must not change the main scores.
    assert (scores["cases"], scores["overall"]["fn"]) == (20, 25)
    assert scores["splits"]["large"]["overall"]["fn"] == 2
