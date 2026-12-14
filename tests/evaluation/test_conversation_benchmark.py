"""Benchmark validity: independent labels, honest denominators and real routing."""

import json
from dataclasses import replace

import pytest

from agent.config import AgentConfig
from agent.multi_graph import MultiAgentOrchestrator
from evals.phase2_cases import file_patches, patch_file_name
from evals.phase3_cases import dataset_fingerprint, load_cases, load_conversations
from evals.phase3_eval import (
    rescore_report,
    run_conversation,
    run_intent,
    run_review,
    summarize,
)
from evals.phase3_metrics import (
    chat_checks,
    dedup_metrics,
    manual_scores,
    review_scores,
    score_sheet,
)
from evals.phase3_transport import ObservedTransport
from rag.catalog import RuleCatalog
from tools.review_tools import git_diff_extractor


@pytest.fixture
def config(tmp_path):
    return replace(AgentConfig(), api_key="", console_log=False, log_dir=str(tmp_path / "traces"))


def test_patches_labels_and_rules_are_consistent():
    catalog = RuleCatalog().by_id
    cases = load_cases()
    assert len(cases) == 5
    assert len(dataset_fingerprint()) == 64
    assert len({area for case in cases for area in case.areas}) == 8
    for case in cases:
        assert 3 <= len(file_patches(case.patch)) <= 5
        extracted = git_diff_extractor(repo_root=".", diff_text=case.patch)
        assert extracted
        blocks = {patch_file_name(block): block for block in file_patches(case.patch)}
        assert set(case.negative_files) <= blocks.keys()
        for issue in case.expected_issues:
            assert issue["primary_rule"] in catalog
            assert set(issue["allowed_rules"]) <= catalog.keys()
            added = [line[1:] for line in blocks[issue["file"]].splitlines()
                     if line.startswith("+") and not line.startswith("+++")]
            assert all(1 <= line <= len(added) for line in issue["lines"])
            assert issue["file"] not in case.negative_files


def sample_issue(label):
    rule = RuleCatalog().by_id[label["primary_rule"]]
    return {'category': 'other', 'confidence': 0.8, "file_path": label["file"], "line_number": label["lines"][0],
            "description": label["concepts"][0][0], "suggested_fix": "Sửa theo tiêu chuẩn",
            "severity": label["severity"], "citations": [
                {key: rule[key] for key in ("rule_id", "standard", "title", "excerpt", "url")}]}


def test_duplicates_do_not_inflate_recall_and_forged_citations_fail():
    label = load_cases()[0].expected_issues[1]
    issue = sample_issue(label)
    catalog = RuleCatalog().by_id
    evidence = {label["file"]: {label["primary_rule"]}}
    scores = review_scores([issue, issue], [label], catalog, evidence)
    assert (scores["true_positive"], scores["false_positive"], scores["false_negative"]) == (1, 1, 0)
    forged = json.loads(json.dumps(issue))
    forged["citations"][0]["excerpt"] = "Invented evidence"
    scores = review_scores([forged], [label], catalog, evidence)
    assert scores["citations_supported"] == 0
    assert scores["citations_catalog_valid"] == 0
    assert review_scores([issue], [], catalog, evidence)["false_positive"] == 1


def test_valid_source_is_not_a_semantic_judge():
    case = {"required_files": ["a.py"]}
    wrong = {"answer": "Khẳng định sai về logic.", "citations": [
        {"kind": "diff", "file_path": "a.py", "snapshot_sha256": "sha"}], "history_turns_used": 1}
    assert all(chat_checks(wrong, case, "sha", 1).values())
    assert not chat_checks(wrong, case, "other-snapshot", 1)["snapshot_scoped"]
    # An all-green mechanical result must still be marked pending semantics.
    report = {"reviews": [], "conversations": [{"category": "explanation", "turns": [
        {"answer": wrong, "checks": chat_checks(wrong, case, "sha", 1)}]}]}
    assert summarize(report)["conversation"]["semantic_score"] is None


def test_score_sheet_is_bound_to_run_and_requires_complete_justified_criteria():
    report = {"run_id": "run1", "dataset_fingerprint": "hash1", "conversations": [
        {"id": "chat", "category": "explanation", "rubric": "Đọc mã", "turns": [{"index": 0}]}]}
    sheet = score_sheet(report)
    assert manual_scores(sheet, report)["mean_score"] is None
    sheet["scores"]["chat:0"]["criteria"] = dict.fromkeys(sheet["scores"]["chat:0"]["criteria"], 2)
    with pytest.raises(ValueError):
        manual_scores(sheet, report)
    sheet["scores"]["chat:0"]["reason"] = "Đã đối chiếu câu trả lời với dòng mã được trích."
    sheet["reviewer"] = {"kind": "human", "name": "Test reviewer"}
    assert manual_scores(sheet, report)["mean_score"] == 1
    sheet["run_id"] = "foreign"
    with pytest.raises(ValueError):
        manual_scores(sheet, report)


def test_arbiter_removal_measure_does_not_hide_distinct_rules():
    labels = load_cases()[0].expected_issues
    first = sample_issue(labels[0])
    distinct = {**sample_issue(labels[1]), "file_path": first["file_path"], "line_number": first["line_number"]}
    merged = MultiAgentOrchestrator.arbiter_deduplicate([first], [first, distinct], [])
    assert len(merged) == 2
    assert dedup_metrics(3, len(merged))["removed"] == 1
    assert dedup_metrics(0, 0)["removal_rate"] is None


@pytest.mark.parametrize("architecture", ["single", "multi"])
def test_offline_uses_real_workflow_and_keeps_raw_predictions(tmp_path, config, architecture):
    case = load_cases()[2]
    row = run_review(case, architecture, "offline", tmp_path / architecture, config)
    assert row["status"] == "completed"
    assert row["scores"]["true_positive"] == 2
    assert row["negative_file_false_positives"] == 0
    assert row["raw_issues"]
    assert row["calls"] and row["tokens"]["prompt"] > 0
    assert len(row["completed_files"]) == 3


def test_conversation_fixture_does_not_fake_code_reading(tmp_path, config):
    case = next(c for c in load_conversations() if c["id"] == "followup")
    row = run_conversation(case, "offline", tmp_path / "chat", config)
    assert len(row["turns"]) == 2
    assert row["turns"][1]["checks"]["history_available"]
    assert not row["turns"][0]["checks"]["required_code_read"]
    assert row["semantic_passed"] is None


def test_auto_intent_observes_service_action(tmp_path, config):
    case = next(c for c in load_conversations() if c["id"] == "intent-command")
    row = run_intent(case, tmp_path / "intent", config)
    assert row["passed"] and row["action"] == "review_started"
    # The benchmark expects failures to remain visible, not to be skipped.
    reverse = {**case, "expected_review": False}
    row = run_intent(reverse, tmp_path / "intent-reverse", config)
    assert not row["passed"]


def test_provider_errors_stay_in_denominator_and_do_not_leak_secrets(tmp_path, config, monkeypatch):
    def fail(*_args):
        raise ValueError("private-provider-key-must-not-appear")

    monkeypatch.setattr("evals.phase3_transport.call_provider", fail)
    transport = ObservedTransport(config, "live")
    with pytest.raises(ValueError):
        transport([])
    assert transport.calls[0]["error"] == "ValueError"
    assert not transport.calls[0]["usage_known"]
    assert "private-provider" not in json.dumps(transport.calls)
    case = load_cases()[2]
    row = run_review(case, "single", "live", tmp_path / "failed", config)
    assert row["status"] in ("failed", "incomplete", "paused")
    assert row["scores"]["false_negative"] == len(case.expected_issues)
    assert row["tokens"]["unknown_usage_calls"] > 0


def test_rescoring_keeps_original_predictions_and_rejects_changed_input(tmp_path, config):
    case = load_cases()[2]
    row = run_review(case, "single", "offline", tmp_path / "rescore", config)
    report = {"reviews": [row], "conversations": [], "dataset_fingerprint": "initial"}
    revised = rescore_report(report)
    assert revised["reviews"][0]["issues"] == row["issues"]
    assert revised["reviews"][0]["initial_scores"] == row["scores"]
    assert revised["inference_dataset_fingerprint"] == "initial"
    assert "initial_scores" not in report["reviews"][0]
    row["patch_sha256"] = "different-input"
    with pytest.raises(ValueError):
        rescore_report(report)
