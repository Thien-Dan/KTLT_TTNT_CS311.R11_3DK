"""D3 metrics must expose unsupported findings and retain failed attempts."""

import copy
import json
import subprocess

import pytest

from agent.config import AgentConfig
from evals.phase2_dataset import (
    ROOT,
    ScriptedBenchmarkLLM,
    load_dataset,
    prepare_workspace,
)
from evals.phase2_eval import run_benchmark
from evals.phase2_metrics import aggregate_scores, latency_summary, score_findings
from tools.rag_tools import KnowledgeRetrieverTool


@pytest.fixture
def annotated():
    case = next(c for c in load_dataset() if c.id == "demo-security")
    engine = KnowledgeRetrieverTool()
    label = case.expected[1].model_dump()
    rule = engine.lookup(label["primary_rule"])
    citation = {k: rule[k] for k in ("rule_id", "standard", "title", "excerpt", "url")}
    issue = {'category': 'other', 'confidence': 0.8, "file_path": label["file"], "line_number": label["lines"][0],
             "description": "SQL injection from string interpolation", "severity": "critical",
             "citations": [citation]}
    evidence = {label["file"]: {"CWE-89", "CWE-798"}}
    return issue, label, engine, evidence


def test_empty_denominators_are_unknown():
    score = score_findings([], [], {}, {})
    assert score["citation_precision"] is None
    assert score["detection_precision"] is None
    assert score["detection_recall"] is None
    assert aggregate_scores([])["citation_precision"] is None
    assert latency_summary([])["p95_ms"] is None
    assert latency_summary([4, 1, 3, 2])["p95_ms"] == pytest.approx(3.85)


@pytest.mark.parametrize("fault", ["missing", "forged", "irrelevant", "unretrieved", "wrong-description"])
def test_citation_scoring_requires_actual_support(annotated, fault):
    issue, label, engine, evidence = annotated
    if fault == "missing":
        issue["citations"] = []
    elif fault == "forged":
        issue["citations"][0]["url"] = "https://cwe.mitre.org/data/definitions/1.html"
    elif fault == "irrelevant":
        rule = engine.lookup("CWE-798")
        issue["citations"] = [{k: rule[k] for k in issue["citations"][0]}]
    elif fault == "unretrieved":
        evidence = {}
    else:
        issue["description"] = "Missing docstring"
    score = score_findings([issue], [label], engine.by_id, evidence)
    assert score["issues_supported"] == 0
    if fault == "missing":
        assert score["uncited_issues"] == 1 and score["citation_precision"] is None
        assert score["citation_coverage"] == 0
    else:
        assert score["citation_precision"] == 0
    if fault == "irrelevant":
        assert score["catalog_metadata_precision"] == 1
    if fault == "wrong-description":
        assert score["false_positive"] == score["false_negative"] == 1


def test_duplicate_findings_do_not_inflate_recall_and_aggregation_is_micro(annotated):
    issue, label, engine, evidence = annotated
    first = score_findings([issue], [label], engine.by_id, evidence)
    second = score_findings([issue, copy.deepcopy(issue), {"description": "nonsense"}], [label], engine.by_id, evidence)
    assert second["true_positive"] == 1 and second["false_positive"] == 2
    assert second["detection_recall"] == 1
    combined = aggregate_scores([first, second])
    assert combined["detection_precision"] == 0.5  # 2/4, not mean(1, 1/3)
    issue["severity"] = "info"
    wrong_severity = score_findings([issue], [label], engine.by_id, evidence)
    assert wrong_severity["true_positive"] == 1 and wrong_severity["severity_accuracy"] == 0


def test_malformed_findings_are_counted_as_false_positives():
    score = score_findings([None, {"file_path": [], "citations": [{"rule_id": []}]}], [], {}, {})
    assert score["false_positive"] == 2
    assert score["citations_returned"] == 1 and score["citations_supported"] == 0


def test_dataset_patches_are_valid_and_search_workspace_has_no_answers(tmp_path):
    for case in load_dataset():
        patch = case.read_patch()
        result = subprocess.run(["git", "apply", "--numstat", "-"], input=patch, cwd=ROOT,
                                capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr
        workspace = prepare_workspace(case, tmp_path / case.id)
        files = [p for p in workspace.rglob("*") if p.is_file()]
        assert files and all(p.suffix == ".py" for p in files)
        assert not any(p.name in {"dataset.json", "offline_responses.json"} for p in files)
        assert not any(label.primary_rule in patch for label in case.expected)
    transport = ScriptedBenchmarkLLM(load_dataset()[0], KnowledgeRetrieverTool())
    with pytest.raises(ValueError, match="unknown patch"):
        transport([{"role": "user", "content": "arbitrary unknown code"}])


def test_offline_benchmark_observes_raw_output_before_filtering(tmp_path):
    report = run_benchmark(output_dir=tmp_path, config=AgentConfig(api_key="", console_log=False))
    summary = report["summary"]
    assert summary["quality_runs"] == summary["quality_cases_passed"] == 12
    assert summary["controls"] == summary["controls_passed"] == 5
    assert summary["raw"]["expected"] == 11  # controls excluded
    assert summary["raw"]["false_positive"] == summary["raw"]["false_negative"] == 0
    rows = {row["id"]: row for row in report["runs"]}
    missing = rows["control-missing-citation"]
    assert missing["raw"]["predicted"] == 1 and missing["delivered"]["predicted"] == 1
    assert not missing['checks']['pipeline_rejected_output']
    irrelevant = rows["control-irrelevant-citation"]
    assert irrelevant["raw"]["catalog_metadata_precision"] == 1
    assert irrelevant["raw"]["citation_precision"] == 0
    assert not irrelevant["checks"]["pipeline_rejected_output"]
    for name in ("control-provider-timeout", "control-malformed-output", "control-forged-citation"):
        assert rows[name]["checks"]["no_approval"]
    large = rows["demo-large-pr"]
    assert large["progress"]["paused_after_files"] == 4
    assert len(large["progress"]["analyzed_files"]) == len(set(large["progress"]["analyzed_files"])) == 8
    assert large["compression"]["reduction_estimate"] >= 0.3
    assert all(row["timing"]["human_wait_ms"] == 0 for row in rows.values())
    assert not any(q["rule_id_hint_in_query"] for row in rows.values() for q in row["retrieval"]["queries"] if q["kind"] == "code")
    assert json.loads((tmp_path / "benchmark.json").read_text(encoding="utf-8"))["mode"] == "offline"
    assert "NOT model accuracy" in (tmp_path / "benchmark.md").read_text(encoding="utf-8")


def test_failed_quality_attempt_remains_in_denominator(tmp_path, monkeypatch):
    import evals.phase2_eval as benchmark

    def unavailable(*args):
        raise TimeoutError("Test provider unavailable")

    monkeypatch.setattr(benchmark, "call_provider", unavailable)
    report = run_benchmark(mode="live", selected=["demo-security"], output_dir=tmp_path,
                           config=AgentConfig(api_key="test-key", console_log=False))
    summary = report["summary"]
    assert summary["quality_runs"] == 1 and summary["completion_rate"] == 0
    assert summary["raw"]["false_negative"] == 2 and summary["raw"]["detection_recall"] == 0
    assert summary["processing_all_runs"]["count"] == 1
    assert summary["processing_completed_runs"]["count"] == 0
    assert summary["usage_unknown_calls"] == 1
    assert report["runs"][0]["verdict"] is None
