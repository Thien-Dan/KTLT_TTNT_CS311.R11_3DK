"""Annotation-based metrics; source validity alone is not finding relevance."""

import json
import statistics
from typing import Any

from agent.severity import normalize_severity


def rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def latency_summary(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "mean_ms": None, "median_ms": None, "p95_ms": None}
    ordered = sorted(values)
    position = (len(ordered) - 1) * 0.95
    lower = int(position)
    p95 = ordered[lower] + (ordered[min(lower + 1, len(ordered) - 1)] - ordered[lower]) * (position - lower)
    return {"count": len(values), "mean_ms": statistics.mean(values),
            "median_ms": statistics.median(values), "p95_ms": p95}


def _matches(issue: dict, expected: dict) -> bool:
    text = (str(issue.get("description", "")) + " " + str(issue.get("suggested_fix", ""))).casefold()
    return (isinstance(issue.get("file_path"), str) and issue.get("file_path") == expected["file"]
            and type(issue.get("line_number")) is int and issue.get("line_number") in expected["lines"]
            and all(any(term.casefold() in text for term in group) for group in expected["concepts"]))


def score_findings(issues: list[Any], expected: list[dict], catalog: dict[str, dict],
                   evidence_by_file: dict[str, set[str]]) -> dict:
    """One-to-one matching prevents duplicate findings from inflating recall.

    Relevance uses independently annotated file/line/concept groups and allowed
    standards. This deterministic English-language rubric is not a semantic judge.
    """
    normalized = [issue if isinstance(issue, dict) else {} for issue in issues]
    owner: dict[int, int] = {}

    def assign(index: int, seen: set[int]) -> bool:
        for target, label in enumerate(expected):
            if target in seen or not _matches(normalized[index], label):
                continue
            seen.add(target)
            if target not in owner or assign(owner[target], seen):
                owner[target] = index
                return True
        return False

    for index in range(len(normalized)):
        assign(index, set())
    matched = {prediction: target for target, prediction in owner.items()}
    citation_total = catalog_valid = retrieved = supported = cited_issues = supported_issues = 0
    severity_correct = 0
    details = []
    for index, issue in enumerate(normalized):
        target = matched.get(index)
        label = expected[target] if target is not None else None
        if label and normalize_severity(str(issue.get("severity", ""))) == normalize_severity(label["severity"]):
            severity_correct += 1
        citations = issue.get("citations") or []
        if not isinstance(citations, list):
            citations = [citations]
        unique = {json.dumps(c, sort_keys=True): c for c in citations}
        cited_issues += bool(unique)
        issue_supported = False
        for citation in unique.values():
            citation_total += 1
            rule_id = citation.get("rule_id") if isinstance(citation, dict) else None
            rule = catalog.get(rule_id) if isinstance(rule_id, str) else None
            valid = bool(rule and all(citation.get(key) == rule.get(key)
                                     for key in ("url", "standard", "title", "excerpt")))
            path = issue.get("file_path")
            available = bool(valid and isinstance(path, str) and rule_id in evidence_by_file.get(path, set()))
            relevant = bool(available and label and citation["rule_id"] in label["allowed_rules"])
            catalog_valid += valid
            retrieved += available
            supported += relevant
            issue_supported |= relevant
            details.append({"issue_index": index, "rule_id": citation.get("rule_id") if isinstance(citation, dict) else None,
                            "catalog_valid": valid, "retrieved": available, "annotation_supported": relevant})
        supported_issues += issue_supported
    tp = len(matched)
    return {"predicted": len(issues), "expected": len(expected), "true_positive": tp,
            "false_positive": len(issues) - tp, "false_negative": len(expected) - tp,
            "detection_precision": rate(tp, len(issues)), "detection_recall": rate(tp, len(expected)),
            "severity_correct": severity_correct, "severity_accuracy": rate(severity_correct, tp),
            "citations_returned": citation_total, "citations_catalog_valid": catalog_valid,
            "citations_retrieved": retrieved, "citations_supported": supported,
            "citation_precision": rate(supported, citation_total),
            "catalog_metadata_precision": rate(catalog_valid, citation_total),
            "issues_cited": cited_issues, "issues_supported": supported_issues,
            "uncited_issues": len(issues) - cited_issues,
            "citation_coverage": rate(cited_issues, len(issues)),
            "supported_issue_coverage": rate(supported_issues, len(issues)), "citation_details": details}


def aggregate_scores(rows: list[dict]) -> dict:
    keys = ("predicted", "expected", "true_positive", "false_positive", "false_negative",
            "severity_correct", "citations_returned", "citations_catalog_valid", "citations_retrieved",
            "citations_supported", "issues_cited", "issues_supported", "uncited_issues")
    totals = {key: sum(row[key] for row in rows) for key in keys}
    totals.update(
        detection_precision=rate(totals["true_positive"], totals["predicted"]),
        detection_recall=rate(totals["true_positive"], totals["expected"]),
        severity_accuracy=rate(totals["severity_correct"], totals["true_positive"]),
        citation_precision=rate(totals["citations_supported"], totals["citations_returned"]),
        catalog_metadata_precision=rate(totals["citations_catalog_valid"], totals["citations_returned"]),
        citation_coverage=rate(totals["issues_cited"], totals["predicted"]),
        supported_issue_coverage=rate(totals["issues_supported"], totals["predicted"]),
    )
    return totals
