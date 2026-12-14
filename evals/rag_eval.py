"""Measure UC-02 rule retrieval on synthetic development hunks without an LLM."""

import argparse
import hashlib
import json
from pathlib import Path

from evals.phase3_eval import source_manifest
from rag.embeddings import load_minilm_embedder
from rag.query import build_code_query, changed_code
from rag.retriever import KnowledgeRetrieverTool

DATASET = Path(__file__).with_name('rag_cases.json')


def code_patch(case):
    path, code = case['file_path'], case['code']
    return (f'diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n'
            f'@@ -0,0 +1,{len(code.splitlines())} @@\n' + ''.join('+' + line + '\n' for line in code.splitlines()))


def evaluate(engine, cases):
    predictions = []
    for case in cases:
        patch = code_patch(case)
        query = build_code_query(patch).text + ' ' + changed_code(patch)
        rows = engine.search(query, top_k=5, standard='Quy ước nhóm 52', file_paths=[case['file_path']])
        supplied = engine.retrieve_for_diff(patch, [{'file_path': case['file_path']}])
        predictions.append({'id': case['id'], 'rule_ids': [r['rule_id'] for r in rows],
            'initial_evidence_ids': [r['rule_id'] for r in supplied],
            'query_sha256': hashlib.sha256(query.encode()).hexdigest()})
    hits = expected = initial_hits = 0
    for case, result in zip(cases, predictions, strict=True):
        labels = set(case['expected_rules'])
        result['expected_rules'] = sorted(labels)
        result['hits'] = len(labels & set(result['rule_ids']))
        result['metadata_ok'] = not set(case.get('excluded_rules', [])) & set(result['rule_ids'])
        hits += result['hits']
        expected += len(labels)
        initial_hits += len(labels & set(result['initial_evidence_ids']))
    return {'expected': expected, 'hits': hits, 'recall_at_5': hits / expected if expected else None,
        'initial_evidence_recall': initial_hits / expected if expected else None,
        'metadata_ok': all(r['metadata_ok'] for r in predictions), 'cases': predictions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['bm25', 'hybrid'], required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    embedder = load_minilm_embedder() if args.mode == 'hybrid' else None
    if args.mode == 'hybrid' and embedder is None:
        parser.error('Hybrid evaluation requires installed sentence-transformers and cached model weights.')
    engine = KnowledgeRetrieverTool(embedder=embedder, semantic_enabled=False)
    dataset = json.loads(DATASET.read_text(encoding='utf-8'))
    result = evaluate(engine, dataset['cases'])
    result.update(mode=args.mode, dataset_sha256=hashlib.sha256(DATASET.read_bytes()).hexdigest(),
        catalog_fingerprint=engine.catalog.fingerprint, source_manifest=source_manifest(),
        vector_count=len(engine.vectors) if engine.vectors else 0,
        vector_dimensions=len(engine.vectors[0]) if engine.vectors else 0,
        limit='Synthetic development retrieval; does not measure finding accuracy or held-out PR recall.')
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: result[key] for key in ('mode', 'expected', 'hits', 'recall_at_5', 'initial_evidence_recall', 'metadata_ok', 'vector_count')}))
    raise SystemExit(0 if result['recall_at_5'] >= 0.8 and result['metadata_ok'] else 1)


if __name__ == '__main__':
    main()
