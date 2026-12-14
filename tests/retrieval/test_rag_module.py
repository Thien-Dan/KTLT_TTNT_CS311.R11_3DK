"""Retrieval regressions use raw code and do not put expected rule IDs in queries."""

import json

import pytest
from pydantic import ValidationError

from agent.state import Citation
from rag.catalog import RuleCatalog
from rag.query import build_code_query, tokens
from tools.rag_tools import KnowledgeRetrieverTool


def patch(code, name="example.py"):
    return (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
            f"@@ -0,0 +1,{len(code.splitlines())} @@\n"
            + "\n".join("+" + line for line in code.splitlines()))


@pytest.fixture(scope="module")
def engine():
    return KnowledgeRetrieverTool()


@pytest.mark.parametrize(("code", "expected"), [
    ('STRIPE_KEY = "sk_live_SYNTHETIC_EXAMPLE"', "CWE-798"),
    ('serviceToken = "synthetic-credential"', "CWE-798"),
    ('cursor.execute(f"SELECT * FROM users WHERE name={name}")', "CWE-89"),
    ('def process(items=[]):\n    items.append(1)', "GoogleStyle:2.12"),
    ('try:\n    run()\nexcept:\n    pass', "PEP8:E722"),
    ('os.system(user_input)', "CWE-78"),
    ('pickle.loads(payload)', "CWE-502"),
    ('ctx = ssl._create_unverified_context()', "PY:tls-verification"),
    ('filename = tempfile.mktemp()', "PY:tempfile-race"),
    ('requests.get(user_url)', "OWASP-CS:SSRF"),
])
def test_code_retrieval_without_rule_hints(engine, code, expected):
    matches = engine(patch(code), [{"file_path": "example.py"}])
    assert expected in [r["rule_id"] for r in matches]


@pytest.mark.parametrize("code", [
    "def add(a: int, b: int) -> int:\n    return a + b",
    "def process(items=None):\n    return items",
    "key = os.environ['SERVICE_API_KEY']",
    "subprocess.run(['tool', 'fixed'], shell=False)",
])
def test_rules_for_clean_code_remain_candidates_not_findings(engine, code):
    # Relevant guidance may also explain why compliant code is safe; retrieval is not a defect verdict.
    matches = engine(patch(code), [])
    assert len(matches) <= 8
    assert all(row['rule_id'] in engine.by_id and 'line_number' not in row for row in matches)
    assert all({'python', 'any'} & set(row['languages']) for row in matches)
    assert build_code_query(patch(code)).rule_ids == ()


def test_removed_code_is_not_treated_as_new_secret(engine):
    diff = patch('key = os.environ["SERVICE_API_KEY"]') + '\n-STRIPE_KEY = "sk_live_REMOVED"'
    query = build_code_query(diff)
    assert 'sk_live_REMOVED' not in query.text + query.structure
    assert query.rule_ids == ()
    assert all(row['rule_id'] in engine.by_id for row in engine(diff, []))


def test_multifinding_patch_covers_each_required_demo_concept(engine):
    code = ('STRIPE_KEY = "sk_live_SYNTHETIC"\n'
            'cursor.execute(f"SELECT * FROM t WHERE id={value}")\n'
            'def process(items=[]):\n    try:\n        run()\n    except:\n        pass')
    ids = {r["rule_id"] for r in engine(patch(code), [])}
    assert {"CWE-798", "CWE-89", "GoogleStyle:2.12", "PEP8:E722"} <= ids


def test_catalog_rejects_duplicates_and_untrusted_urls(tmp_path, engine):
    rule = engine.lookup("CWE-89")
    path = tmp_path / "rules.json"
    path.write_text(json.dumps([rule, rule]), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate"):
        RuleCatalog(path)
    rule["url"] = "https://docs.python.org.evil.example/library/pickle.html"
    path.write_text(json.dumps([rule]), encoding="utf-8")
    with pytest.raises(ValidationError):
        RuleCatalog(path)


def test_added_chunks_have_provenance_and_valid_citations(engine):
    assert len(engine.rules) == 120
    for rule in engine.rules:
        Citation(**{key: rule[key] for key in ("rule_id", "standard", "title", "excerpt", "url")})
        if rule["rule_id"] in {
            "PY:pickle-untrusted", "PY:subprocess-shell", "PY:tls-verification",
            "PY:tempfile-race", "PY:file-lifecycle", "OWASP-CS:SQLi",
            "OWASP-CS:Secrets", "OWASP-CS:SSRF",
        }:
            assert all(rule[key] for key in ("reviewed_at", "source_version", "applies_when",
                                            "false_positive_notes", "bad_example", "good_example"))


def test_language_filter_and_identifier_tokenization(engine):
    assert "PEP8:E722" not in [r["rule_id"] for r in engine.search("bare except", language="javascript")]
    assert {"stripe", "key", "service", "token"} <= set(tokens("STRIPE_KEY serviceToken"))


def test_catalog_is_not_mutated_by_search_results(engine):
    before = engine.lookup("CWE-89")
    result = engine.search("sql injection")[0]
    result["languages"].append("untrusted")
    assert engine.lookup("CWE-89") == before


def test_phase3_catalog_coverage_and_provenance(engine):
    from collections import Counter
    from urllib.parse import urlparse

    from rag.catalog import OFFICIAL_HOSTS

    categories = Counter(rule["category"] for rule in engine.rules)
    assert {"security", "performance", "maintainability", "testing", "documentation"} <= set(categories)
    assert len(engine.by_id) == len(engine.rules) == 120
    official = [rule for rule in engine.rules if rule['content_kind'] == 'curated_summary']
    assert len(official) == 74
    assert all(urlparse(rule["url"]).hostname in OFFICIAL_HOSTS for rule in official)
    assert all(rule["false_positive_notes"] for rule in engine.rules
               if rule["rule_id"].startswith(("ARCH:", "TEST:", "PERF:")))


def test_embedding_dimension_mismatch_fails_early():
    with pytest.raises(ValueError, match="dimensions"):
        KnowledgeRetrieverTool(embedder=lambda texts: [[1.0]] + [[1.0, 2.0]] * (len(texts)-1))
