"""Optional semantic reranking; tests require neither model downloads nor API keys."""

import sys
from types import SimpleNamespace

import pytest

from rag.embeddings import load_minilm_embedder
from rag.retriever import KnowledgeRetrieverTool


def test_graceful_fallback_when_model_not_installed(monkeypatch):
    # A fake package raises OSError for a model missing from the local cache.
    class MissingModel:
        def __init__(self, *args, **kwargs):
            assert kwargs["local_files_only"] is True
            raise OSError("not cached")

    monkeypatch.setitem(sys.modules, "sentence_transformers",
                        SimpleNamespace(SentenceTransformer=MissingModel))
    assert load_minilm_embedder() is None
    engine = KnowledgeRetrieverTool(embedder=load_minilm_embedder())
    assert "CWE-89" in [r["rule_id"] for r in engine.search("SQL injection", top_k=5)]


def test_local_minilm_adapter_uses_cpu_and_never_downloads(monkeypatch):
    requested = []

    class FakeTransformer:
        def __init__(self, name, **kwargs):
            requested.append((name, kwargs))
        def encode(self, texts, **kwargs):
            assert kwargs["show_progress_bar"] is False
            return SimpleNamespace(tolist=lambda: [[1.0, 0.0] for _ in texts])

    monkeypatch.setitem(sys.modules, "sentence_transformers",
                        SimpleNamespace(SentenceTransformer=FakeTransformer))
    embed = load_minilm_embedder()
    assert embed(["example"]) == [[1.0, 0.0]]
    assert requested[0][1] == {"device": "cpu", "local_files_only": True}


def test_hybrid_semantic_reranks_controlled_lexical_match(tmp_path):
    import json

    base = {
        "category": "security", "severity": "warning",
        "standard": "MITRE CWE", "excerpt": "A reference standard",
        "url": "https://cwe.mitre.org/data/definitions/89.html",
        "languages": ["python"], "content_kind": "curated_summary",
    }
    lexical = {**base, "rule_id": "LEXICAL", "title": "password password", "keywords": "password password"}
    semantic = {**base, "rule_id": "SEMANTIC", "title": "credential assurance",
                "keywords": "semantic_target"}
    path = tmp_path / "sample_rules.json"
    path.write_text(json.dumps([lexical, semantic]), encoding="utf-8")

    def fake_embed(texts):
        # Semantics come from the *test* vector mapping, not a live model.
        return [[1.0, 0.0] if "semantic_target" in t else
                [1.0, 0.0] if t == "password" else [0.0, 1.0] for t in texts]

    lexical_only = KnowledgeRetrieverTool(path)
    hybrid = KnowledgeRetrieverTool(path, embedder=fake_embed, semantic_weight=0.8)
    assert lexical_only.search("password", top_k=2)[0]["rule_id"] == "LEXICAL"
    assert hybrid.search("password", top_k=2)[0]["rule_id"] == "SEMANTIC"


def test_semantic_weight_requires_valid_bounds():
    with pytest.raises(ValueError, match="semantic_weight"):
        KnowledgeRetrieverTool(semantic_weight=1.1)


def test_runtime_semantic_opt_in_and_explicit_disable(monkeypatch):
    calls = []
    def cached_loader():
        calls.append(True)
        return lambda texts: [[1.0, 0.0] for _ in texts]
    monkeypatch.setenv("RAG_ENABLE_SEMANTIC", "true")
    monkeypatch.setattr("rag.embeddings.load_minilm_embedder", cached_loader)
    assert KnowledgeRetrieverTool().vectors is not None
    assert KnowledgeRetrieverTool(semantic_enabled=False).vectors is None
    assert len(calls) == 1


def test_runtime_missing_model_falls_back_to_bm25(monkeypatch):
    monkeypatch.setenv("RAG_ENABLE_SEMANTIC", "true")
    monkeypatch.setattr("rag.embeddings.load_minilm_embedder", lambda: None)
    engine = KnowledgeRetrieverTool()
    assert engine.vectors is None
    assert any(r["rule_id"] == "CWE-89" for r in engine.search("SQL injection"))
