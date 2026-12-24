# Code review knowledge catalog

The official JSON catalog contains 74 independently citable, curated summaries. It does not
download or store complete copies of the linked websites.

Normal review and chat also ingest the deployed `../knowledge/`: 24 convention
rules, 18 checklist items, architecture and three ADRs. The combined index has
120 chunks: 98 citable rules and 22 context chunks. Checklist and architecture
context cannot be cited as proof of a convention violation. These team documents
describe the configured ecommerce target; they are not universal standards.

- `rules.json`: 28 CWE, OWASP 2021, PEP and Google Python rules.
  Stable IDs are preserved. Python style rules carry a language filter. The four
  required demo rules have examples and specific false-positive notes.
- `python_stdlib.json`: five additional Python 3.11 documentation chunks covering
  untrusted pickle data, shell commands, TLS verification, temporary filenames
  and file-handle lifetime.
- `owasp_cheatsheets.json`: three prevention-oriented chunks covering SQL
  injection, secret management and SSRF.
- `auth_authz.json`: nine authentication and authorization rules.
- `performance_leaks.json`: nine resource management and performance rules.
- `typing_architecture.json`: nine maintainability and type-safety references.
- `testing_documentation.json`: eight testing and documentation references.
- `python_data_contracts.json`: two Python data-contract and schema-validation rules.
- `typescript_quality.json`: one TypeScript quality and type-safety reference.

The eight added sources were checked on **2026-11-18**. Their `reviewed_at` and
`source_version` record this review. Original rules without a recorded review
date are not represented as freshly verified. OWASP 2021 remains explicitly
versioned; it is not presented as the latest OWASP Top 10 edition.

## Chunking and adding sources

One JSON object describes one guideline. Keep the rule, its preconditions,
mitigation and caveats together; do not split a security condition from the
exception that makes it safe. Example snippets are illustrative and synthetic;
they may depend on application-defined validation helpers.

Before adding a rule:

1. Read an official primary source and link the relevant section.
2. Write a short summary, not a copied page. Use a stable unique `rule_id`.
3. Fill `category`, `severity`, `title`, `standard`, `url`, `excerpt`,
   `pattern_description`, `remediation`, `keywords` and `languages`.
4. Add `applies_when`, `false_positive_notes`, `bad_example`, `good_example`,
   `source_version`, `reviewed_at` and `content_kind: curated_summary`.
5. Put the object in one of the JSON lists in this directory and run
   `python -m rag validate`. Duplicate IDs, unknown fields and unofficial URLs
   are rejected. Changes alter the catalog fingerprint.
6. Add raw-code retrieval cases and safe counterexamples. Do not put the expected
   CWE/PEP identifier in the code query merely to make a test pass.

The approved team source of truth is `../knowledge/CONVENTIONS.md`. Each `##`
section becomes a rule; its YAML supplies `group`, `languages` and `paths`, and
the excerpt preserves examples and exceptions. Retrieval and citation validation
both apply language/path filters. Exceptions require inspecting the code and are
never turned into automatic violation detectors.

Only Markdown deployed with this service is ingested. Documents in a target PR
cannot replace the corpus. Internal source links point to the team's GitHub
`knowledge/` directory for navigation; `source_version` hashes the exact deployed
text and the catalog fingerprint pins the index used for a review. The validator
does not fetch or attest that the moving GitHub `main` URL matches local edits.
New reviews obtain a refreshed immutable index after an edit. Old paused reviews
or pending decisions refuse to continue with a changed corpus.

## Storage

JSON files are the durable chunk store. `RuleCatalog` validates them; the
retriever constructs BM25 term statistics in RAM on initialization. An optional
embedding callable also keeps its vectors in RAM. There is no persistent vector
database, automatic web crawler or automatic embedding download.

SQLite stores review checkpoints, including the evidence actually retrieved and
the catalog fingerprint. It is separate from the source catalog.

## Phase 3 — Module 1 extension

The extended catalogs bring the official JSON corpus to 74 curated rules across
9 files (98 citable rules including 24 `CONV-*` team rules, plus 22 context chunks
= 120 chunks total). They cover authorization, identity, resource management,
performance, typing/architecture, and testing/documentation. Numeric thresholds
(e.g., complexity > 10 or long functions) are local review heuristics, **not**
thresholds mandated by MITRE, PEPs or Google's guide. PEP 484 annotations are
optional in Python; the missing-annotation signal is a candidate for projects
that explicitly require public type hints.

Code queries now combine the supplied code with Python AST structure when parsing
is possible. There is no regex-to-rule-ID mapping. Retrieval still applies
language/path metadata, and retrieved candidates are not findings. Partial or
non-Python code remains text; no runtime analysis is claimed.

### Offline hybrid mode

BM25 works without optional dependencies. To enable multilingual dense retrieval,
install the optional dependencies and explicitly cache the weights before a review:

```powershell
python -m pip install -r requirements-rag.txt
python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('paraphrase-multilingual-MiniLM-L12-v2', device='cpu')"
$env:RAG_ENABLE_SEMANTIC = "true"
```

The retriever reuses the local model across instances. Document vectors are held
in its existing in-memory index and searched by cosine similarity; no separate
vector database service is needed for this small corpus. To inject an embedder:

```python
from rag.embeddings import load_minilm_embedder
from rag.retriever import KnowledgeRetrieverTool

embedder = load_minilm_embedder()  # None if package / cached weights are missing
retriever = KnowledgeRetrieverTool(embedder=embedder, semantic_weight=0.35)
```

Model weights are never fetched implicitly during a code review. Hybrid scores
normalize BM25 on the current candidate set before blending with cosine scores;
semantic improvements must be measured against labeled queries, not assumed.
Source excerpts are human-written summaries rather than verbatim quotations.

Run `python -m rag validate` and `python -m pytest tests/retrieval/test_rag_signals.py tests/retrieval/test_rag_hybrid.py -q`.

Inspect metadata-filtered results with
`python -m rag search "print logger" --file-path app/services/order.py --top-k 5`.
For a retrieval evaluation, choose a new output directory for each command:

```powershell
python -m evals.rag_eval --mode bm25 --output logs/evals/rag-bm25-new
python -m evals.rag_eval --mode hybrid --output logs/evals/rag-hybrid-new
```

These commands measure Recall@5 on labeled synthetic development hunks without
sending labels to the retriever. Hybrid mode requires real cached weights and
refuses to report a semantic score when they are unavailable. Retrieval scores
do not measure finding accuracy; the live development PR evaluation stays separate.
