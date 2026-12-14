"""Verify citation provenance; this does not prove that a code finding is true."""

from typing import Any

from agent.finding_evidence import anchor_finding
from agent.state import Citation, ReviewIssue
from rag.catalog import rule_applies


def validate_issue_citations(issues: list[ReviewIssue],
                             knowledge: list[dict[str, Any]], *,
                             code_diffs: dict[str, str] | None = None) -> list[ReviewIssue]:
    """Require retrieved rules for conventions; otherwise allow verified changed code."""
    catalog = {r["rule_id"]: r for r in knowledge if isinstance(r, dict)
               and r.get("rule_id") and r.get("url")}
    supported = []
    for issue in issues:
        verified: list[Citation] = []
        for citation in issue.citations:
            rule = catalog.get(citation.rule_id)
            if (rule and rule.get('content_kind') != 'project_context'
                    and ((not issue.file_path and not rule.get('paths'))
                         or (issue.file_path and rule_applies(rule, issue.file_path)))
                    and all(getattr(citation, key) == rule.get(key)
                            for key in ("url", "standard", "title", "excerpt"))):
                verified.append(citation)
        if verified:
            supported.append(issue.model_copy(update={"citations": verified}))
        elif not issue.citations and issue.category in {"logic", "security", "performance", "test", "other"}:
            patch = (code_diffs or {}).get(issue.file_path)
            if patch:
                anchored, _ = anchor_finding(issue, patch, issue.file_path)
                if anchored is not None:
                    supported.append(anchored)
    return supported
