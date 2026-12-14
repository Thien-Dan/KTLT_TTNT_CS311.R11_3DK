"""Grade findings with the matching rule in section 2.2 of the project brief.

Only the grader reads truth.yaml, after the agent has finished.
"""

from pathlib import Path
from typing import Any, Literal, get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from agent.severity import normalize_severity
from evals.phase2_metrics import rate

Category = Literal["logic", "security", "performance", "convention", "test"]
Side = Literal["RIGHT", "LEFT"]
LINE_TOLERANCE = 3
# Fixed before the first live run. Changing these mappings makes runs incomparable.
PRODUCT_SEVERITY = {"critical": "critical", "warning": "major", "info": "minor"}
PRODUCT_SIDE = {"NEW": "RIGHT", "OLD": "LEFT"}


class TruthIssue(BaseModel):
    """One seeded bug. `line` is a head line, or a base line when side is LEFT."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    file: str = Field(min_length=1)
    line: int
    line_range: tuple[int, int]
    category: Category
    severity: Literal["critical", "major", "minor"]
    description: str = Field(min_length=1)
    side: Side = "RIGHT"
    rule_id: str | None = None

    @model_validator(mode="after")
    def line_is_inside_range(self):
        start, end = self.line_range
        if not 1 <= start <= self.line <= end:
            raise ValueError("line must be inside line_range, and lines start at 1")
        return self


class Finding(BaseModel):
    file: str | None
    line: int | None
    side: Side
    category: Category | Literal["other"]
    severity: Literal["critical", "major", "minor", "nit"]
    has_suggestion: bool = False
    suggestion_verified: bool | None = None


def load_truth(path: str | Path) -> list[TruthIssue]:
    """Load an answer key. A clean PR must say `[]`; an empty file is an error."""
    issues = TypeAdapter(list[TruthIssue]).validate_python(
        yaml.safe_load(Path(path).read_text(encoding="utf-8")))
    if len({issue.id for issue in issues}) != len(issues):
        raise ValueError(f"Duplicate issue ID in {path}")
    return issues


def from_product(issue: dict[str, Any]) -> Finding:
    """Convert a product finding without guessing what a non-brief category means."""
    category = issue.get("category")
    status = issue.get("suggestion_status")
    has_suggestion = (
        status in ("verified", "invalid", "unverified")
        or (isinstance(issue.get("suggestion"), str) and bool(issue["suggestion"].strip()))
    )
    verified = (
        True if status == "verified"
        else False if status == "invalid"
        else issue.get("suggestion_verified") if isinstance(issue.get("suggestion_verified"), bool) else None
    )
    return Finding(
        file=issue.get("file_path"),
        line=issue.get("line_number"),
        side=PRODUCT_SIDE[issue.get("side", "NEW")],
        category=category if category in get_args(Category) else "other",
        severity=normalize_severity(issue["severity"]),
        has_suggestion=has_suggestion,
        suggestion_verified=verified,
    )


def same_type(finding: Finding, truth: TruthIssue) -> bool:
    return finding.file == truth.file and finding.category == truth.category


def same_place(finding: Finding, truth: TruthIssue) -> bool:
    # Base and head line numbers are not comparable, so the sides must agree.
    if finding.line is None or finding.side != truth.side:
        return False
    start, end = truth.line_range
    return start <= finding.line <= end or abs(finding.line - truth.line) <= LINE_TOLERANCE


def match(findings: list[Finding], truth: list[TruthIssue]) -> dict[int, int]:
    """Return the largest one-to-one matching, as {truth index: finding index}."""
    owner: dict[int, int] = {}

    def assign(t: int, seen: set[int]) -> bool:
        for f, finding in enumerate(findings):
            if f in seen or not (same_type(finding, truth[t]) and same_place(finding, truth[t])):
                continue
            seen.add(f)
            if f not in owner or assign(owner[f], seen):
                owner[f] = t
                return True
        return False

    for t in range(len(truth)):
        assign(t, set())
    return {t: f for f, t in owner.items()}


def _detection(tp: int, found: int, expected: int) -> dict[str, Any]:
    return {"tp": tp, "fp": found - tp, "fn": expected - tp, "precision": rate(tp, found),
            "recall": rate(tp, expected), "f1": rate(2 * tp, found + expected)}


def score_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Score cases shaped as {id, truth, findings, completed}.

    An incomplete case still counts: its missed bugs are false negatives.
    """
    if len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Duplicate case ID")
    rows = []
    tp, found, expected = (dict.fromkeys([*get_args(Category), "other"], 0) for _ in range(3))
    right_type = right_place = 0
    for case in cases:
        truth, findings = case["truth"], case["findings"]
        matched = match(findings, truth)
        for issue in truth:
            expected[issue.category] += 1
        for finding in findings:
            found[finding.category] += 1
            candidates = [issue for issue in truth if same_type(finding, issue)]
            right_type += bool(candidates)
            right_place += any(same_place(finding, issue) for issue in candidates)
        for t in matched:
            tp[truth[t].category] += 1
        rows.append({"id": case["id"], "completed": case["completed"],
                     **_detection(len(matched), len(findings), len(truth)),
                     "missed": [issue.id for t, issue in enumerate(truth) if t not in matched],
                     "unmatched_findings": [f for f in range(len(findings)) if f not in matched.values()]})

    total_tp, total_found, total_expected = (sum(counts.values()) for counts in (tp, found, expected))
    proposed_suggestions = sum(finding.has_suggestion for case in cases for finding in case["findings"])
    verified_suggestions = sum(
        finding.has_suggestion and finding.suggestion_verified is True
        for case in cases for finding in case["findings"]
    )
    clean = [case for case in cases if not case["truth"]]
    # A review that failed on a clean PR must not look like a review with no false alarms.
    clean_done = [case for case in clean if case["completed"]]
    serious = sum(finding.severity in ("critical", "major")
                  for case in clean_done for finding in case["findings"])
    return {
        "cases": len(cases),
        "completed": sum(case["completed"] for case in cases),
        "overall": _detection(total_tp, total_found, total_expected),
        "by_category": {name: _detection(tp[name], found[name], expected[name]) for name in found},
        "false_alarm_rate": rate(total_found - total_tp, total_found),
        # Of the findings with the right file and category, how many are in the right place.
        "line_accuracy": rate(right_place, right_type),
        "suggestions": {
            "proposed": proposed_suggestions,
            "verified": verified_suggestions,
            "apply_rate": rate(verified_suggestions, proposed_suggestions),
        },
        "clean": {
            "cases": len(clean),
            "completed": len(clean_done),
            "mean_findings": rate(sum(len(case["findings"]) for case in clean_done), len(clean_done)),
            "mean_major_or_critical": rate(serious, len(clean_done)),
        },
        "per_case": rows,
    }
