"""The grader follows section 2.2 of the brief: file, category, and range or +/-3 lines."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from evals.score import (
    Finding,
    TruthIssue,
    from_product,
    load_truth,
    match,
    score_cases,
)

PRS = Path(__file__).resolve().parents[2] / "evals" / "prs"


def bug(id="B1", line=42, line_range=(40, 50), **changes):
    return TruthIssue(**{"id": id, "file": "app/a.py", "line": line, "line_range": line_range,
                         "category": "logic", "severity": "major", "description": "x", **changes})


def found(line=42, **changes):
    return Finding(**{"file": "app/a.py", "line": line, "side": "RIGHT", "category": "logic",
                      "severity": "major", **changes})


def case(id, truth, findings, completed=True):
    return {"id": id, "truth": truth, "findings": findings, "completed": completed}


@pytest.mark.parametrize(("line", "expected"), [
    (38, False), (39, True), (40, True), (50, True), (51, False), (None, False)])
def test_line_matches_inside_range_or_within_three_lines_of_line(line, expected):
    # 39 is outside the range but 3 lines from line 42; 51 is outside both limits.
    assert bool(match([found(line)], [bug()])) is expected


@pytest.mark.parametrize("changes", [
    {"file": "app/b.py"}, {"file": None}, {"category": "security"}, {"category": "other"}, {"side": "LEFT"}])
def test_file_category_and_side_must_match(changes):
    assert match([found(**changes)], [bug()]) == {}


def test_matching_is_one_to_one_and_does_not_depend_on_order():
    # Line 12 fits both bugs, but line 8 fits only B1. A greedy matcher would find just one pair.
    truth = [bug("B1", 10, (10, 10)), bug("B2", 14, (14, 14))]
    findings = [found(12), found(8)]
    assert match(findings, truth) == {0: 1, 1: 0}
    assert len(match(findings[::-1], truth[::-1])) == 2
    assert len(match([found(), found()], [bug()])) == 1


def test_metrics_count_duplicates_missed_bugs_and_wrong_places():
    result = score_cases([
        case("PR01", [bug("B1")], [found(42), found(42), found(90)]),
        case("PR02", [bug("B2", category="security")], [], completed=False),
    ])
    overall = result["overall"]
    assert (overall["tp"], overall["fp"], overall["fn"]) == (1, 2, 1)
    assert overall["precision"] == result["false_alarm_rate"] / 2 == pytest.approx(1 / 3)
    assert overall["recall"] == 0.5 and overall["f1"] == pytest.approx(0.4)
    # All three findings have the right file and category; the one at line 90 is misplaced.
    assert result["line_accuracy"] == pytest.approx(2 / 3)
    assert result["by_category"]["security"]["recall"] == 0
    assert result["completed"] == 1
    assert result["per_case"][0]["unmatched_findings"] == [1, 2]
    assert result["per_case"][1]["missed"] == ["B2"]


def test_failed_clean_review_does_not_lower_clean_pr_averages():
    result = score_cases([
        case("C1", [], [found(), found(severity="minor")]),
        case("C2", [], [], completed=False),
    ])
    assert result["clean"] == {"cases": 2, "completed": 1, "mean_findings": 2, "mean_major_or_critical": 1}
    assert result["overall"]["recall"] is None
    with pytest.raises(ValueError, match="Duplicate case"):
        score_cases([case("C1", [], []), case("C1", [], [])])


def test_product_findings_use_fixed_mappings_without_guessing_categories():
    issue = {"file_path": "app/a.py", "line_number": 42, "side": "OLD",
             "severity": "warning", "category": "correctness"}
    assert from_product(issue) == found(side="LEFT", category="other")
    assert from_product({**issue, "side": "NEW", "category": "logic"}) == found()
    with pytest.raises(ValueError):
        from_product({**issue, "severity": "high"})


def test_answer_keys_load_and_invalid_keys_are_rejected(tmp_path):
    assert [len(load_truth(PRS / name / "truth.yaml")) for name in ("PILOT-01", "PILOT-02", "PILOT-03")] == [1, 1, 0]
    with pytest.raises(ValidationError, match="inside line_range"):
        bug(line=60)
    key = tmp_path / "truth.yaml"
    key.write_text("", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_truth(key)
    entry = ("- {id: B1, file: a.py, line: 1, line_range: [1, 1], category: test, "
             "severity: minor, description: x}\n")
    key.write_text(entry, encoding="utf-8")
    assert load_truth(key)[0].side == "RIGHT"
    key.write_text(entry * 2, encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate issue ID"):
        load_truth(key)
