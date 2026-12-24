# Phase 2 end-to-end use cases (D2)

These are synthetic training patches. No fixture contains a usable credential.
The training prompt explicitly treats credential-looking placeholders as simulated
hard-coded credentials; reports must not claim that a real credential was leaked.

## Inputs

- `security.patch`: login code with a formatted SQL query and a synthetic Stripe
  credential literal. Confirm both CWE-89/CWE-798 issues, block merge, export report.
- `large-pr.patch`: 8 backend files, 1,011 diff lines, mostly unchanged context.
  A secret-pattern issue is found before the intentional pause after file 4;
  mutable-default and bare-except issues appear after resume. The compressor
  removes unchanged context while preserving changed lines and original positions.
- `style.patch`: mutated default list and bare except. Edit the exception
  recommendation to `except (ValueError, KeyError, TypeError):` before reporting.

The mutable-default reference is **Google Python Style Guide 2.12**. The earlier
planning draft's 2.8 identifier is not the correct catalog entry for this rule.

`cases.json` defines input paths, expected findings and acceptance behavior.
`offline_responses.json` separately scripts the LLM responses for offline tests.
Runtime offline responses do not read the expected findings from `cases.json`.
They require an exact checksum match for a shipped compressed file patch and
copy citations only from evidence actually retrieved by the workflow. Arbitrary
or edited code is rejected rather than given canned findings.

## CLI: all cases offline

From the repository root, with Python 3.11+ and requirements installed:

```powershell
python -m evals.phase2_demo --case all --mode offline
```

The command prints its output directory and a JSON result per case. Offline mode
replaces only the LLM transport. It uses the real retriever, ReAct parser,
LangGraph workflow, SQLite saver, citation verifier and human-decision handling.
The CLI applies the scripted reviewer choices automatically; the Web flow below
requires pressing the actual reviewer controls.

Each case writes a report, result JSON, checkpoints and analysis-call audit.
Reports are generated under ignored `logs/phase2_demo/`. For the large PR, the
runner closes the original saver and creates a new one before continuing. It
checks that all eight files were analyzed once and that earlier findings survived.
Compression ratios are token **estimates**; offline token usage is likewise
estimated. They are not provider billing or model-accuracy measurements.

## CLI: separate processes for Pause and Resume

Use a fresh output directory for a new run:

```powershell
python -m evals.phase2_demo --case large-pr --mode offline --output-dir logs/phase2_demo/pause-example --stop-after-pause
python -m evals.phase2_demo --case large-pr --mode offline --output-dir logs/phase2_demo/pause-example --resume
```

The first command exits after four completed files, writes `pause.json` and reports
`pause_verified=true` with `passed=false` because the review is not finished.
The second command loads the saved SQLite thread `pr-refactor-large`, starts with
file 5 and generates the final report. Do not change mode or thread ID on resume.
`analysis_calls.jsonl` provides evidence that completed files were not repeated.

The four recovered files are 50% of the *file count*. This does not establish a
50% reduction in real elapsed time or provider tokens.

## Live CLI

Configure `DEEPSEEK_API_KEY` in `.env`, then use a separate fresh output directory:

```powershell
python -m evals.phase2_demo --case all --mode live --output-dir logs/phase2_demo/my-live-run
```

Live mode calls the configured provider and checks findings before applying the
demo reviewer decision, including expected files, severities and changed-line
locations. Unexpected findings, missing citations, provider failures
or a lost human edit produce a non-passing result; they are not converted into
approval. A paused thread can be inspected and resumed with the same case/mode/
directory. Outputs from live and offline runs are explicitly labelled.

## Web UI: the same three cases

Giao diện Streamlit cũ đã được thay thế hoàn toàn bằng giao diện React/Vite tại `frontend/` kết nối với FastAPI backend (`backend/main.py`). Để thử 3 kịch bản trên giao diện web, khởi chạy backend và frontend theo hướng dẫn tại `README.md`, sau đó đính kèm các bản vá tương ứng.

## Tests

```powershell
python -m pytest tests/workflow/test_offline_demo.py -q
```

## Recorded validation (2026-11-18)

- Full default suite: **138 passed, 4 skipped** (the original live test and three
  opt-in live UI variants are skipped by default).
- Live CLI: **3/3 cases passed**, including severity/citation/location checks.
- Opt-in live Streamlit AppTest: **3 passed, 3 offline variants deselected**.
- Ruff and patch whitespace checks passed.

See `validation.json` for a compact record of observed findings, source IDs,
positions, human decisions and per-file analysis counts. Reports and full traces
remain local under ignored logs. The first live attempt exposed model line-number
errors; the prompt now includes an authoritative changed-line map, and the
recorded successful runs use the stricter location checks. These results describe
only this small controlled demonstration, not general code-review accuracy.
