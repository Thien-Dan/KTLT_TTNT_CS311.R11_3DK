"""Tests for Member D: CodeReviewSkill, eval dataset, and automated benchmark runner."""

from pathlib import Path

from evals.run_eval import load_eval_dataset, run_benchmark
from skills.code_review_skill import CodeReviewSkill


def test_eval_dataset_integrity():
    dataset_path = Path("evals/eval_data.json")
    assert dataset_path.exists(), "evals/eval_data.json must exist"

    cases = load_eval_dataset(dataset_path)
    assert len(cases) >= 10, "Evaluation suite must contain at least 10 test cases"

    categories = {c["category"] for c in cases}
    assert "happy_path" in categories, "Must include happy_path cases"
    assert "security_bug" in categories, "Must include security_bug cases"
    assert "logic_bug" in categories, "Must include logic_bug cases"
    assert "edge_case" in categories, "Must include edge_case cases"
    assert "multi_file" in categories, "Must include multi_file cases"

    # Verify each case schema
    for c in cases:
        assert "id" in c and c["id"].startswith("case_")
        assert "name" in c and len(c["name"]) > 0
        assert "diff" in c and len(c["diff"]) > 0
        assert "expected" in c and isinstance(c["expected"], dict)
        assert "has_defects" in c["expected"]


def test_code_review_skill_prompt_and_rules():
    skill = CodeReviewSkill
    assert len(skill.RULES) >= 5

    prompt = skill.get_system_prompt(tools_schema="- dummy_tool: test description")
    assert "Clean Code & Vulnerability Reviewer" in prompt
    assert "SQL Injection" in prompt
    assert "CWE-89" in prompt
    assert "Hardcoded Secrets" in prompt
    assert "dummy_tool" in prompt

    markdown = skill.get_guidelines_markdown()
    assert "# Clean Code & Vulnerability Reviewer" in markdown
    assert "CWE-798" in markdown


def test_run_benchmark_offline_execution(tmp_path: Path):
    dataset_path = Path("evals/eval_data.json")
    report_path = tmp_path / "benchmark_report.md"
    results = run_benchmark(dataset_path=dataset_path, mode="offline", log_dir=tmp_path,
                            report_path=report_path)

    assert results["total"] >= 10
    assert results["passed"] == results["total"]
    assert results["pass_rate"] == 100.0

    assert report_path.exists()
    report_content = report_path.read_text(encoding="utf-8")
    assert "Phase 1 Benchmark Evaluation Report" in report_content
    assert "100.0%" in report_content
