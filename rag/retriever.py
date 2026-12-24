"""BM25 retrieval with code signals and optional semantic reranking."""

import math
import os
from collections import Counter
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

from agent.diff import parse_diff
from agent.severity import normalize_severity
from rag.catalog import DEFAULT_CATALOG, RuleCatalog, rule_applies
from rag.project_knowledge import DEFAULT_KNOWLEDGE
from rag.query import build_code_query, changed_code, tokens

Embedder = Callable[[list[str]], list[list[float]]]


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        raise ValueError("Embedding dimensions must be nonempty and consistent")
    norm = math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))
    return sum(x*y for x, y in zip(a, b, strict=True)) / norm if norm else 0.0


class KnowledgeRetrieverTool:
    def __init__(self, catalog_path: str | Path = DEFAULT_CATALOG,
                 embedder: Embedder | None = None,
                 semantic_weight: float = 0.35,
                 semantic_enabled: bool | None = None,
                 knowledge_path: str | Path | None = None) -> None:
        if semantic_enabled is None:
            semantic_enabled = os.getenv("RAG_ENABLE_SEMANTIC", "false").lower() in {"true", "1", "yes"}
        if embedder is None and semantic_enabled:
            from rag.embeddings import load_minilm_embedder
            embedder = load_minilm_embedder()
        if not 0.0 <= semantic_weight <= 1.0:
            raise ValueError("semantic_weight must be between 0 and 1")
        self.semantic_weight = semantic_weight
        self.catalog_path = Path(catalog_path)
        self.knowledge_path = (knowledge_path if knowledge_path is not None else
                               DEFAULT_KNOWLEDGE if self.catalog_path == DEFAULT_CATALOG else None)
        self.catalog = RuleCatalog(catalog_path, knowledge_path=self.knowledge_path)
        self._source_fingerprint = self.catalog.fingerprint
        self.rules = self.catalog.rules
        self.by_id = self.catalog.by_id
        self.documents = [" ".join(str(r.get(k, "")) for k in (
            "rule_id", "title", "keywords", "pattern_description", "excerpt",
            "remediation", "applies_when", "bad_example")) for r in self.rules]
        self.terms = [Counter(tokens(doc)) for doc in self.documents]
        self.lengths = [sum(c.values()) for c in self.terms]
        self.avg_length = sum(self.lengths) / len(self.lengths)
        self.df = Counter(t for terms in self.terms for t in terms)
        self.embedder = embedder
        self.vectors = embedder(self.documents) if embedder else None
        # The embedding adapter is opt-in; without a model, retrieval stays offline BM25.
        if self.vectors is not None:
            if len(self.vectors) != len(self.rules):
                raise ValueError("Embedding count does not match rule count")
            for vector in self.vectors:
                _cosine(self.vectors[0], vector)

    def current(self):
        """Return a new immutable index after trusted documents change; retain old snapshots."""
        catalog = RuleCatalog(self.catalog_path, knowledge_path=self.knowledge_path)
        if catalog.fingerprint == self._source_fingerprint:
            return self
        latest = getattr(self, '_latest_index', None)
        if latest is not None and catalog.fingerprint == latest._source_fingerprint:
            return latest
        self._latest_index = KnowledgeRetrieverTool(self.catalog_path, embedder=self.embedder,
            semantic_weight=self.semantic_weight, semantic_enabled=False, knowledge_path=self.knowledge_path)
        return self._latest_index

    def search(self, query: str, *, top_k: int = 5, category: str | None = None,
               severity: str | None = None, standard: str | None = None,
               rule_ids: list[str] | None = None, language: str | None = None,
               file_paths: list[str] | None = None) -> list[dict[str, Any]]:
        if not query.strip() or top_k < 1:
            return []
        terms = Counter(tokens(query))
        query_vector = None
        if self.embedder:
            vectors = self.embedder([query])
            if len(vectors) != 1:
                raise ValueError("Expected exactly one query embedding")
            query_vector = vectors[0]
        # Score filtered candidates first, then normalize BM25 before blending.
        # Unnormalized BM25 can dominate a [-1, 1] cosine similarity.
        candidates: list[tuple[int, float, float]] = []
        for i, rule in enumerate(self.rules):
            if category and rule["category"].lower() != category.lower():
                continue
            if severity and normalize_severity(rule["severity"]) != normalize_severity(severity):
                continue
            if standard and standard.lower() not in rule["standard"].lower():
                continue
            if rule_ids is not None and rule["rule_id"] not in rule_ids:
                continue
            if language and not ({"any", language.lower()} & set(rule["languages"])):
                continue
            if file_paths is not None and (file_paths or rule['content_kind'].startswith('project_')) and not any(
                    rule_applies(rule, path) for path in file_paths):
                continue
            bm25 = 0.0
            for term, frequency in terms.items():
                tf = self.terms[i][term]
                if tf:
                    idf = math.log(1 + (len(self.rules) - self.df[term] + 0.5) / (self.df[term] + 0.5))
                    bm25 += frequency * idf * tf * 2.2 / (
                        tf + 1.2 * (0.25 + 0.75 * self.lengths[i] / self.avg_length))
            cosine = (max(0.0, _cosine(query_vector, self.vectors[i]))
                      if query_vector is not None and self.vectors is not None else 0.0)
            candidates.append((i, bm25, cosine))

        max_bm25 = max((score for _, score, _ in candidates), default=0.0)
        ranked: list[tuple[float, str, dict[str, Any]]] = []
        for i, lexical, semantic in candidates:
            if self.vectors is None:
                score = lexical
            else:
                weight = self.semantic_weight
                score = ((1.0 - weight) * (lexical / max_bm25 if max_bm25 else 0.0)
                         + weight * semantic)
            if score > 0:
                ranked.append((score, self.rules[i]["rule_id"], self.rules[i]))
        ranked.sort(key=lambda row: (-row[0], row[1]))
        return [dict(deepcopy(rule), score=round(score, 5)) for score, _, rule in ranked[:top_k]]

    def search_relevant(self, query: str, *, top_k: int = 5, **filters) -> list[dict[str, Any]]:
        """Do not fill top-k with generic security/user/run keyword matches."""
        generic = {'security','secure','code','review','check','user','run','standard','best','practice',
                   'practices','using','application','system','general','guide','guidelines','file','configuration'}
        meaningful = set(tokens(query)) - generic
        if not meaningful:
            return []
        file_paths = filters.get('file_paths') or []
        has_code_files = any(
            str(p).lower().endswith(('.py', '.ts', '.tsx', '.js', '.jsx', '.go', '.java', '.rs'))
            for p in file_paths
        )
        has_docker_files = any(
            'docker' in str(p).lower() or 'compose' in str(p).lower()
            for p in file_paths
        )
        if ({'docker', 'dockerfile'} & meaningful or ('container' in meaningful and not has_code_files)) and (
            not file_paths or has_docker_files
        ):
            filters.setdefault('language', 'docker')
        candidates = self.search(query,top_k=len(self.rules),**filters)
        requested = {word.strip('.,:;()[]`').casefold() for word in query.split()}
        candidates.sort(key=lambda row: row['rule_id'].casefold() not in requested)
        return [row for row in candidates if row['content_kind'] == 'project_rule'
            or (self.vectors is not None and row['content_kind'].startswith('project_'))
            or meaningful & (set(tokens(' '.join(str(row.get(key,''))
            for key in ('rule_id','title','keywords','pattern_description','applies_when')))) - generic)][:top_k]

    def retrieve_for_diff(self, context: str, files: list[dict[str, Any]],
                          top_k: int = 8) -> list[dict[str, Any]]:
        if top_k < 1:
            return []
        if (not context.lstrip().startswith("diff --git ")
                and not any(c in context for c in ("\n", "(", "="))):
            return self.search(context, top_k=top_k)
        query = build_code_query(context)
        code = changed_code(context)
        paths = [f.get("file_path", "") for f in files]
        if not paths:
            try:
                paths = [file.path for file in parse_diff(context)]
            except ValueError:
                paths = []
        language = None
        if paths and all(p.endswith(".py") for p in paths):
            language = "python"
        elif paths and all(p.endswith((".ts", ".tsx", ".mts", ".cts")) for p in paths):
            language = "typescript"
        ranking = self.search_relevant(query.text + ' ' + code, top_k=len(self.rules),
                                       language=language, file_paths=paths)
        project = [dict(rule, retrieval_reason='project_rule') for rule in ranking
                   if rule['content_kind'] == 'project_rule']
        selected = project[:min(5, top_k)]
        for hint in query.text.splitlines():
            selected.extend(dict(row, retrieval_reason='syntax_context') for row in self.search_relevant(
                hint, top_k=1, language=language, file_paths=paths) if row['content_kind'] != 'project_context')
        seen = {rule['rule_id'] for rule in selected}
        for rule in ranking:
            if rule['rule_id'] not in seen:
                selected.append(dict(rule, retrieval_reason='code_and_syntax_retrieval'))
                seen.add(rule['rule_id'])
        unique = {row['rule_id']: row for row in selected}
        return list(unique.values())[:top_k]

    def __call__(self, context: str, files: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return self.retrieve_for_diff(context, files)

    def lookup(self, rule_id: str) -> dict[str, Any] | None:
        return deepcopy(self.by_id[rule_id]) if rule_id in self.by_id else None
