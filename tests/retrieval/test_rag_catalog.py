"""Module 1 catalog contract and eight-domain coverage (offline, deterministic)."""

from urllib.parse import urlparse

from rag.catalog import OFFICIAL_HOSTS, RuleCatalog

EIGHT_DOMAINS = {
    "1-security-injection": {"CWE-89", "CWE-798"},
    "2-authentication-authorization": {"CWE-306", "CWE-863"},
    "3-logic-reliability": {"CWE-369"},
    "4-performance-resources": {"CWE-775", "PERF:N+1"},
    "5-code-style": {"PEP8:E722", "PEP8:E501"},
    "6-exception-handling": {"GoogleStyle:2.4"},
    "7-typing-maintainability": {"PEP484", "ARCH:COMPLEXITY"},
    "8-testing-documentation": {"TEST:boundary", "DOC:parameters"},
}


def test_unique_chunks_with_official_provenance():
    catalog = RuleCatalog()
    assert len(catalog.rules) == 74
    assert len(catalog.by_id) == 74
    assert all(rule["content_kind"] == "curated_summary" for rule in catalog.rules)
    assert all(urlparse(rule["url"]).hostname in OFFICIAL_HOSTS for rule in catalog.rules)
    assert all(rule["title"] and rule["excerpt"] and rule["remediation"]
               for rule in catalog.rules)


def test_eight_domains_have_explicit_rule_coverage():
    catalog = RuleCatalog()
    for domain, required_ids in EIGHT_DOMAINS.items():
        assert required_ids <= set(catalog.by_id), f"Missing {domain}: {required_ids}"


def test_catalog_fingerprint_is_deterministic():
    first = RuleCatalog()
    second = RuleCatalog()
    assert len(first.fingerprint) == 64
    assert first.fingerprint == second.fingerprint


def test_new_heuristics_include_false_positive_cautions():
    rules = RuleCatalog().by_id
    for rule_id in ("PERF:N+1", "PEP484", "ARCH:COMPLEXITY",
                    "ARCH:SRP", "TEST:branch-regression"):
        assert rules[rule_id]["false_positive_notes"]
        assert rules[rule_id]["applies_when"]
