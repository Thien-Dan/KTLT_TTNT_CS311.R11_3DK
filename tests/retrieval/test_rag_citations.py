"""Task C: deterministic retrieval, citations and workflow safety tests."""
import json

import pytest
from pydantic import ValidationError

from agent.state import Citation, ReviewIssue
from agent.workflow import validate_issue_citations
from tools.rag_tools import KnowledgeRetrieverTool


@pytest.fixture(scope="module")
def retriever():
    return KnowledgeRetrieverTool()


def test_catalog_has_at_least_20_distinct_official_rules(retriever):
    assert len(retriever.rules) >= 20
    assert len(retriever.by_id) == len(retriever.rules)
    assert all(rule["url"].startswith("https://") for rule in retriever.rules)


@pytest.mark.parametrize(("query", "rule_id"), [
    ("CWE-89 sql injection parameterized cursor.execute f-string", "CWE-89"),
    ("CWE-798 hardcoded API key secret", "CWE-798"),
    ("CWE-22 path traversal directory", "CWE-22"),
    ("PEP8:E722 bare except", "PEP8:E722"),
    ("GoogleStyle:2.12 mutable default argument", "GoogleStyle:2.12"),
])
def test_retrieval_recall_at_five(retriever, query, rule_id):
    assert rule_id in [r["rule_id"] for r in retriever.search(query, top_k=5)]


def test_metadata_filtering_and_unknown_query(retriever):
    results = retriever.search("sql injection", category="security", severity="critical")
    assert results and all(r["category"] == "security" and r["severity"] == "critical"
                           for r in results)
    assert retriever.search("xylophonequasarunmatched") == []
    assert retriever.search("sql injection", rule_ids=["CWE-89"])[0]["rule_id"] == "CWE-89"


def test_retriever_adapter_returns_serializable_results(retriever):
    result = retriever("sql injection", [])
    assert result
    assert json.loads(json.dumps(result))[0]["rule_id"]


def _citation(rule):
    return Citation(**{key: rule[key] for key in ("rule_id", "standard", "title", "excerpt", "url")})


def test_citation_schema_rejects_unofficial_links(retriever):
    rule = retriever.lookup("CWE-89")
    with pytest.raises(ValidationError):
        Citation(**{**_citation(rule).model_dump(), "url": "https://evil.example/fake"})


def test_workflow_drops_uncited_and_forged_findings(retriever):
    rule = retriever.lookup("CWE-89")
    valid = ReviewIssue(confidence=0.8, description="SQL injection", citations=[_citation(rule)])
    missing = ReviewIssue(confidence=0.8, description="Uncited")
    forged = ReviewIssue(confidence=0.8, description="Forged", citations=[
        Citation(**{**_citation(rule).model_dump(), "excerpt": "invented evidence"})])
    verified = validate_issue_citations([valid, missing, forged], [rule])
    assert len(verified) == 1
    assert verified[0].citations[0].rule_id == "CWE-89"
    assert validate_issue_citations([valid], []) == []


def test_semantic_hook_is_optional_and_deterministic(retriever):
    def embed(texts):
        return [[1.0 if "injection" in text.lower() else 0.0, 1.0] for text in texts]

    semantic = KnowledgeRetrieverTool(embedder=embed)
    assert semantic.search("sql injection", top_k=2)
    assert semantic.search("sql injection", top_k=2) == semantic.search("sql injection", top_k=2)
