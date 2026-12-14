"""Reports only average complete, comparable runs, and keep held-out bugs hidden."""

import copy
import json
import sys

import pytest

from evals import report
from evals.run import case_ids, split_ids


def test_plan_only_cannot_be_reported_as_bug_detection():
    with pytest.raises(ValueError, match='plan_only'):
        report.render([{'scope': 'plan_only'}])

USAGE = {"calls": 2, "failed_calls": 0, "truncated_calls": 0, "prompt_tokens": 100, "cached_tokens": 10,
         "completion_tokens": 20, "reasoning_tokens": 0, "max_cost_usd": 0.01, "served_models": ["served"]}
PR01_BUG = {"file_path": "app/services/inventory.py", "line_number": 57, "side": "NEW",
            "category": "logic", "severity": "warning"}


def make_run(name, architecture="multi", finds_pr01=False):
    reviews = [{"id": pr_id, "head_sha": f"sha-{pr_id}", "status": "completed", "elapsed_seconds": 2.0,
                "issues": [PR01_BUG] if finds_pr01 and pr_id == "PR01" else [], "usage": USAGE}
               for pr_id in case_ids() + split_ids("large")]
    return {"name": name, "architecture": architecture, "mode": "live", "target": "target", "base_sha": "base",
            "config": {"model": "m", "thinking": "disabled", "temperature": 0.2},
            "source_manifest": {"sha256": "source"}, "reviews": reviews, "usage": USAGE}


def test_report_shows_mean_and_range_and_hides_held_out_bugs():
    text = report.render([make_run("a", finds_pr01=True), make_run("b"), make_run("c", "single")])
    # One of two multi-agent runs finds one of the 25 bugs: recall is 4% and 0%.
    assert "| Recall | 2.0% (0.0%–4.0%) | 0.0% (0.0%–0.0%) |" in text
    # Precision only exists for the run that reported something.
    assert "| Precision | 100.0% (100.0%–100.0%), 1/2 lần có số liệu | – |" in text
    assert "| PR01 | PR01-B1 | 1/2 | 0/1 | 2/2 | 1/1 |" in text
    assert "| PR03 | PR sạch | – | – | 2/2 | 1/1 |" in text
    assert "LARGE01-B1" in text
    assert not any(pr_id in text for pr_id in split_ids("holdout"))


def test_incomplete_runs_are_listed_but_not_averaged():
    short = make_run("short")
    short["reviews"] = short["reviews"][:3]
    text = report.render([make_run("full", finds_pr01=True), short])
    assert "| short | multi | 3/22 (**không tính trung bình**) |" in text
    assert "| Recall | 4.0% (4.0%–4.0%) | – |" in text


@pytest.mark.parametrize("change", [
    lambda run: run.update(source_manifest={"sha256": "other"}),
    lambda run: run["config"].update(thinking="enabled"),
    lambda run: run["reviews"][0].update(head_sha="other"),
])
def test_runs_with_different_code_settings_or_prs_are_refused(change):
    other = copy.deepcopy(make_run("b"))
    change(other)
    with pytest.raises(ValueError, match="cannot be combined"):
        report.render([make_run("a"), other])


def test_command_writes_a_new_file_and_never_overwrites(tmp_path, monkeypatch):
    results = tmp_path / "run1" / "results.json"
    results.parent.mkdir()
    results.write_text(json.dumps(make_run("ignored")), encoding="utf-8")
    output = tmp_path / "docs" / "report.md"
    monkeypatch.setattr(sys, "argv", ["report", str(results), "--title", "Baseline", "--output", str(output)])
    report.main()
    text = output.read_text(encoding="utf-8")
    assert text.startswith("# Baseline\n") and "| run1 | multi | 22/22 |" in text
    with pytest.raises(FileExistsError):
        report.main()
    assert output.read_text(encoding="utf-8") == text


def test_report_includes_suggestion_apply_rate_and_large_recall_delta():
    run = make_run("s1", finds_pr01=True)
    run["reviews"][0]["issues"] = [
        {**PR01_BUG, "suggestion": "if count < limit:", "suggestion_status": "verified"},
    ]
    text = report.render([run])
    assert "| Tỉ lệ suggestion hợp lệ | 100.0% (100.0%–100.0%) | – |" in text
    assert "| Chênh lệch Recall so với 20 PR |" in text
