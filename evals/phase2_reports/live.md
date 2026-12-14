# Phase 2 benchmark

Mode: **live** · 2026-11-18T15:09:52.600597+00:00

Controlled, English, annotated examples; this small run does not establish general model accuracy.

Quality runs: 12; completed: 100.0%.
Negative controls: 5/5 detected as expected; excluded from quality aggregates.

## Quality metrics (raw model output before filtering)

- Citation precision: 100.0% (18/18).
- Catalog metadata precision: 100.0%.
- Citation coverage: 100.0%; uncited findings: 0.
- Supported-issue coverage: 100.0%.
- Detection precision/recall: 100.0% / 100.0%.
- TP/FP/FN: 11/0/0.
- Delivered-finding recall after production filtering: 100.0%.
- Clean-code pass rate: 100.0%.
- Retrieval primary-rule recall: 100.0%.

## Processing latency

- All quality attempts: n=12, mean/median/p95 (ms) = 5481.96/3101.84/16731.93
- Completed quality attempts: n=12, mean/median/p95 (ms) = 5481.96/3101.84/16731.93
- Model calls: n=28, mean/median/p95 (ms) = 2329.52/2088.10/3502.55
- Reviewer resume/report: n=12, mean/median/p95 (ms) = 10.24/9.20/15.49

Human feedback is scripted, so human wait time is 0 and is not a measured human response time.
Token usage (provider reported): {'prompt_tokens': 46004, 'completion_tokens': 10813, 'total_tokens': 56817}; usage-unknown calls: 0.
Compression ratios describe only the diff token estimate, not total provider cost or elapsed-time savings.

## Per-run results

| Case | Kind | Status | TP/FP/FN | Citation precision | Processing ms | Check |
|---|---|---|---|---|---|---|
| demo-security | quality | completed | 2/0/0 | 100.0% | 5556.73 | pass |
| demo-large-pr | quality | completed | 3/0/0 | 100.0% | 30390.51 | pass |
| demo-style | quality | completed | 2/0/0 | 100.0% | 3583.16 | pass |
| untrusted-pickle | quality | completed | 1/0/0 | 100.0% | 2567.50 | pass |
| shell-command | quality | completed | 1/0/0 | 100.0% | 2843.60 | pass |
| tls-verification | quality | completed | 1/0/0 | 100.0% | 3172.15 | pass |
| temporary-file | quality | completed | 1/0/0 | 100.0% | 3031.53 | pass |
| clean-query | quality | completed | 0/0/0 | n/a (denominator=0) | 2925.29 | pass |
| clean-arithmetic | quality | completed | 0/0/0 | n/a (denominator=0) | 1835.40 | pass |
| clean-default | quality | completed | 0/0/0 | n/a (denominator=0) | 3207.21 | pass |
| clean-subprocess | quality | completed | 0/0/0 | n/a (denominator=0) | 2796.18 | pass |
| clean-secret-config | quality | completed | 0/0/0 | n/a (denominator=0) | 3874.24 | pass |
| control-missing-citation | control | incomplete | 1/0/1 | n/a (denominator=0) | 33.49 | pass |
| control-forged-citation | control | incomplete | 1/0/1 | 0.0% | 31.70 | pass |
| control-irrelevant-citation | control | completed | 1/0/1 | 0.0% | 26.39 | pass |
| control-provider-timeout | control | paused | 0/0/2 | n/a (denominator=0) | 14.96 | pass |
| control-malformed-output | control | failed | 0/0/2 | n/a (denominator=0) | 21.31 | pass |

## Definitions and limits

Citation precision = unique returned citations matching catalog metadata, retrieved evidence, and the matched finding's allowed rule IDs / unique returned citations.
Finding matching is one-to-one by file, affected line and annotated English concept groups in the description/fix. It is a deterministic relevance rubric, not a semantic proof.
Missing citations affect coverage. Empty denominators are null/n/a, never 100%. Failed/paused attempts remain in quality counts, recall and failure metrics.
Valid-but-irrelevant citations are negative controls: the benchmark flags them even when the production metadata verifier accepts them.
Each run exposes only its patch's source files to codebase_search; expected annotations and scripted answers are outside that workspace.
p95 uses linear interpolation at index (n-1)*0.95. Component retrieval/model times are included in analysis time and must not be added to it again.
See the JSON report for raw/delivered scores, denominators, per-citation decisions, query hashes, configuration and fingerprints.
