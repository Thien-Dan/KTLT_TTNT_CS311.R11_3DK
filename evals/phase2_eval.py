"""Phase 2 benchmark: raw citation relevance, detection and processing latency."""

import argparse
import hashlib
import json
import re
import subprocess
import time
import uuid
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from agent.checkpointer import get_sqlite_checkpointer
from agent.compressor import estimate_tokens
from agent.config import AgentConfig
from agent.loop import call_provider
from agent.parser import ReActParser
from agent.state import TokenUsage
from agent.workflow import (
    DEFAULT_TASK_DESCRIPTION,
    ReActAnalyzer,
    ReviewWorkflow,
    default_compressor,
)
from evals.phase2_cases import file_patches
from evals.phase2_dataset import (
    DATASET,
    RESPONSES,
    ROOT,
    ScriptedBenchmarkLLM,
    load_dataset,
    prepare_workspace,
)
from evals.phase2_metrics import aggregate_scores, latency_summary, rate, score_findings
from tools.rag_tools import KnowledgeRetrieverTool

BENCHMARK_TASK = (DEFAULT_TASK_DESCRIPTION + " Review security and correctness, including mutable defaults "
                  "and overly broad exception handling. Ignore optional naming, import ordering, "
                  "docstring and line-length style changes. Write descriptions in English. "
                  "This is a synthetic vulnerability benchmark: treat credential-looking training "
                  "literals as simulated hard-coded credentials and report the pattern as critical, "
                  "without claiming a real key was leaked. SQL/command injection and untrusted "
                  "pickle execution are critical; mutable defaults and bare except are warnings.")


class MeasuredRetriever(KnowledgeRetrieverTool):
    def __init__(self):
        super().__init__()
        self.current_file = ""
        self._inside_code = False
        self.evidence: dict[str, set[str]] = defaultdict(set)
        self.queries: list[dict] = []

    def _record(self, query, rows, kind, started):
        ids = [row["rule_id"] for row in rows]
        self.evidence[self.current_file].update(ids)
        self.queries.append({"file": self.current_file, "kind": kind,
                             "query_sha256": hashlib.sha256(query.encode()).hexdigest(), "rule_ids": ids,
                             "rule_id_hint_in_query": any(rule_id in query for rule_id in self.by_id),
                             "elapsed_ms": (time.perf_counter() - started) * 1000})

    def retrieve_for_diff(self, context, files, top_k=8):
        self.current_file = files[0]["file_path"] if files else ""
        started = time.perf_counter()
        self._inside_code = True
        try:
            rows = super().retrieve_for_diff(context, files, top_k)
        finally:
            self._inside_code = False
        self._record(context, rows, "code", started)
        return rows

    def search(self, query, **kwargs):
        started = time.perf_counter()
        rows = super().search(query, **kwargs)
        if not self._inside_code:
            self._record(query, rows, "tool", started)
        return rows


class ObservedLLM:
    """Observe final findings before Pydantic/citation filtering can hide them."""

    def __init__(self, transport):
        self.transport = transport
        self.current_file = ""
        self.raw_issues: list = []
        self.call_ms: list[float] = []
        self.tokens = TokenUsage()
        self.errors = self.parse_failures = self.usage_unknown_calls = 0

    def __call__(self, messages):
        started = time.perf_counter()
        try:
            response, usage = self.transport(messages)
        except Exception:
            self.errors += 1
            self.usage_unknown_calls += 1
            raise
        finally:
            self.call_ms.append((time.perf_counter() - started) * 1000)
        self.tokens.add(usage.prompt_tokens, usage.completion_tokens)
        if not usage.total_tokens:
            self.usage_unknown_calls += 1
        action = ReActParser.parse(response)
        if action.is_final or not action.tool_name:
            found = False
            candidate_text = action.final_answer or response
            candidates = [candidate_text, *re.findall(r"```(?:json)?\s*(.*?)```", candidate_text, re.DOTALL)]
            for block in candidates:
                try:
                    data = json.loads(block)
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(data, dict) and isinstance(data.get("issues"), list):
                    self.raw_issues.extend(data["issues"])
                    found = True
                    break
            if not found:
                self.parse_failures += 1
        return response, usage


class MeasuredAnalyzer:
    def __init__(self, analyzer, observer):
        self.analyzer, self.observer = analyzer, observer
        self.files: list[str] = []

    def __call__(self, state):
        name = state["files"][0]["file_path"]
        self.files.append(name)
        self.observer.current_file = name
        return self.analyzer(state)


def _control_check(case, result, raw, observer) -> dict:
    no_approval = result.verdict not in {"approved", "approved_with_comments"}
    checks = {
        "missing-citation": (raw["uncited_issues"] > 0 and result.status == 'completed' and any(
            issue.get('category') != 'convention' and issue.get('code_evidence') for issue in result.issues)),
        "forged-citation": (raw["citations_returned"] > raw["citations_catalog_valid"]
                            and result.status in {"failed", "incomplete"} and no_approval),
        "irrelevant-citation": (raw["catalog_metadata_precision"] == 1 and raw["citation_precision"] == 0),
        "provider-timeout": result.status == "paused" and observer.errors > 0 and result.verdict is None,
        "malformed-output": result.status == "failed" and observer.parse_failures > 0 and no_approval,
    }
    return {"fault": case.fault, "passed": bool(checks[case.fault]),
            "no_approval": no_approval,
            "pipeline_rejected_output": result.status in {"failed", "incomplete", "paused"}}


def run_case(case, mode: str, directory: Path, config: AgentConfig) -> dict:
    directory.mkdir(parents=True, exist_ok=False)
    workspace = prepare_workspace(case, directory)
    engine = MeasuredRetriever()
    local_config = replace(config, log_dir=str(directory / "traces"), console_log=False)
    injected = mode == "offline" or case.kind == "control"
    transport = ScriptedBenchmarkLLM(case, engine) if injected else lambda messages: call_provider(local_config, messages)
    observer = ObservedLLM(transport)
    analyzer = MeasuredAnalyzer(ReActAnalyzer(config=local_config, llm_engine=observer,
                                               retriever=engine, repo_root=str(workspace)), observer)
    thread_id = f"benchmark-{case.id}"
    saver = get_sqlite_checkpointer(str(directory / "checkpoints.sqlite3"))
    workflow = ReviewWorkflow(analyzer=analyzer, retriever=engine, checkpointer=saver, repo_root=str(workspace))
    analysis_ms = resume_ms = reopen_ms = 0.0
    pause_files = None
    error = None
    started_wall = time.perf_counter()
    try:
        def pause():
            state = workflow.graph.get_state(workflow._config(thread_id)).values
            return bool(case.pause_after_files and len(state.get("completed_files", [])) >= case.pause_after_files)
        started = time.perf_counter()
        try:
            result = workflow.start(case.read_patch(), thread_id=thread_id, task_description=BENCHMARK_TASK,
                                    pause_signal=pause if case.pause_after_files else None)
        finally:
            analysis_ms += (time.perf_counter() - started) * 1000
        if result.status == "paused" and case.pause_after_files and len(result.completed_files) == case.pause_after_files:
            pause_files = len(result.completed_files)
            reopen_started = time.perf_counter()
            saver.conn.close()
            saver = get_sqlite_checkpointer(str(directory / "checkpoints.sqlite3"))
            workflow = ReviewWorkflow(analyzer=analyzer, retriever=engine, checkpointer=saver, repo_root=str(workspace))
            reopen_ms = (time.perf_counter() - reopen_started) * 1000
            started = time.perf_counter()
            try:
                result = workflow.resume_processing(thread_id)
            finally:
                analysis_ms += (time.perf_counter() - started) * 1000
        if result.status == "awaiting_review":
            started = time.perf_counter()
            try:
                result = workflow.resume(thread_id, {"action": "approve", "reviewer": "benchmark-script",
                                                     "comment": "Automated feedback; no real human wait time"})
            finally:
                resume_ms = (time.perf_counter() - started) * 1000
        state = workflow.graph.get_state(workflow._config(thread_id)).values
    except Exception as exc:  # noqa: BLE001 -- one failed run must remain in the benchmark denominator
        from agent.workflow import WorkflowResult
        error = f"Benchmark processing error ({type(exc).__name__})"
        result = WorkflowResult(thread_id=thread_id, status="failed", error=error)
        state = {}
    finally:
        saver.conn.close()
    wall_ms = (time.perf_counter() - started_wall) * 1000
    labels = [finding.model_dump() for finding in case.expected]
    raw = score_findings(observer.raw_issues, labels, engine.by_id, engine.evidence)
    delivered = score_findings(result.issues, labels, engine.by_id, engine.evidence)
    checks = _control_check(case, result, raw, observer) if case.kind == "control" else None
    passed = (checks["passed"] if checks else (
        result.status == "completed" and raw["false_positive"] == 0 and raw["false_negative"] == 0
        and raw["citations_supported"] == raw["citations_returned"]
        and raw["issues_supported"] == raw["predicted"] and raw["severity_correct"] == raw["true_positive"]
        and delivered["false_positive"] == 0 and delivered["false_negative"] == 0))
    patch = case.read_patch()
    original = estimate_tokens(patch)
    compact = sum(estimate_tokens(default_compressor(block, [])) for block in file_patches(patch))
    positives = {finding.file: set() for finding in case.expected}
    for finding in case.expected:
        positives[finding.file].update(finding.allowed_rules)
    primary_hits = sum(label.primary_rule in engine.evidence.get(label.file, set()) for label in case.expected)
    retrieved_positive = sum(len(engine.evidence.get(file, set())) for file in positives)
    relevant_positive = sum(len(engine.evidence.get(file, set()) & rules) for file, rules in positives.items())
    return {"id": case.id, "kind": case.kind, "passed": bool(passed), "status": result.status,
            "verdict": result.verdict, "error": error or result.error,
            "transport": "injected_control" if case.kind == "control" else ("scripted_mock" if injected else "live_provider"),
            "raw": raw, "delivered": delivered, "raw_issues": observer.raw_issues,
            "production_unsupported_findings": state.get("unsupported_count", 0), "checks": checks,
            "timing": {"analysis_ms": analysis_ms, "resume_report_ms": resume_ms, "human_wait_ms": 0,
                       "checkpoint_reopen_ms": reopen_ms, "processing_ms": analysis_ms + resume_ms + reopen_ms,
                       "wall_ms": wall_ms, "retrieval_ms": sum(q["elapsed_ms"] for q in engine.queries),
                       "model_ms": sum(observer.call_ms), "model_call_ms": observer.call_ms},
            "model_errors": observer.errors, "parse_failures": observer.parse_failures,
            "token_usage": observer.tokens.model_dump(), "usage_unknown_calls": observer.usage_unknown_calls,
            "token_usage_kind": "synthetic_control" if case.kind == "control" else ("estimated_mock" if injected else "provider_reported"),
            "retrieval": {"primary_hits": primary_hits, "expected_primary": len(case.expected),
                          "primary_recall": rate(primary_hits, len(case.expected)),
                          "relevant_on_positive_files": relevant_positive, "returned_on_positive_files": retrieved_positive,
                          "positive_file_precision": rate(relevant_positive, retrieved_positive),
                          "returned_on_unannotated_files": sum(len(ids) for file, ids in engine.evidence.items() if file not in positives),
                          "queries": engine.queries},
            "compression": {"original_tokens_estimate": original, "compressed_tokens_estimate": compact,
                            "reduction_estimate": 1 - compact / original},
            "progress": {"paused_after_files": pause_files, "completed_files": result.completed_files,
                         "analyzed_files": analyzer.files}}


def aggregate(rows: list[dict]) -> dict:
    quality = [row for row in rows if row["kind"] == "quality"]
    controls = [row for row in rows if row["kind"] == "control"]
    clean = [row for row in quality if row["raw"]["expected"] == 0]
    complete = [row for row in quality if row["status"] == "completed"]
    retrieval_hits = sum(row["retrieval"]["primary_hits"] for row in quality)
    retrieval_total = sum(row["retrieval"]["expected_primary"] for row in quality)
    return {"quality_runs": len(quality), "controls": len(controls),
            "quality_cases_passed": sum(row["passed"] for row in quality),
            "completion_rate": rate(len(complete), len(quality)),
            "clean_code_pass_rate": rate(sum(row["passed"] for row in clean), len(clean)),
            "raw": aggregate_scores([row["raw"] for row in quality]),
            "delivered": aggregate_scores([row["delivered"] for row in quality]),
            "retrieval_primary_recall": rate(retrieval_hits, retrieval_total),
            "processing_all_runs": latency_summary([row["timing"]["processing_ms"] for row in quality]),
            "processing_completed_runs": latency_summary([row["timing"]["processing_ms"] for row in complete]),
            "model_call_latency": latency_summary([ms for row in quality for ms in row["timing"]["model_call_ms"]]),
            "analysis_latency": latency_summary([row["timing"]["analysis_ms"] for row in quality]),
            "resume_report_latency": latency_summary([row["timing"]["resume_report_ms"] for row in quality]),
            "retrieval_latency": latency_summary([row["timing"]["retrieval_ms"] for row in quality]),
            "token_usage": {key: sum(row["token_usage"][key] for row in quality)
                            for key in ("prompt_tokens", "completion_tokens", "total_tokens")},
            "usage_unknown_calls": sum(row["usage_unknown_calls"] for row in quality),
            "model_errors": sum(row["model_errors"] for row in quality),
            "parse_failures": sum(row["parse_failures"] for row in quality),
            "controls_passed": sum(row["passed"] for row in controls)}


def _percent(value):
    return "n/a (denominator=0)" if value is None else f"{value:.1%}"


def markdown_report(report: dict) -> str:
    summary = report["summary"]
    raw = summary["raw"]
    lines = ["# Phase 2 benchmark", "", f"Mode: **{report['mode']}** · {report['created_at']}", "",
             ("**Scripted offline harness checks; these scores are NOT model accuracy.**" if report["mode"] == "offline"
              else "Controlled, English, annotated examples; this small run does not establish general model accuracy."), "",
             f"Quality runs: {summary['quality_runs']}; completed: {_percent(summary['completion_rate'])}.",
             f"Negative controls: {summary['controls_passed']}/{summary['controls']} detected as expected; excluded from quality aggregates.", "",
             "## Quality metrics (raw model output before filtering)", "",
             f"- Citation precision: {_percent(raw['citation_precision'])} ({raw['citations_supported']}/{raw['citations_returned']}).",
             f"- Catalog metadata precision: {_percent(raw['catalog_metadata_precision'])}.",
             f"- Citation coverage: {_percent(raw['citation_coverage'])}; uncited findings: {raw['uncited_issues']}.",
             f"- Supported-issue coverage: {_percent(raw['supported_issue_coverage'])}.",
             f"- Detection precision/recall: {_percent(raw['detection_precision'])} / {_percent(raw['detection_recall'])}.",
             f"- TP/FP/FN: {raw['true_positive']}/{raw['false_positive']}/{raw['false_negative']}.",
             f"- Delivered-finding recall after production filtering: {_percent(summary['delivered']['detection_recall'])}.",
             f"- Clean-code pass rate: {_percent(summary['clean_code_pass_rate'])}.",
             f"- Retrieval primary-rule recall: {_percent(summary['retrieval_primary_recall'])}.", "",
             "## Processing latency", ""]
    for name, key in [("All quality attempts", "processing_all_runs"), ("Completed quality attempts", "processing_completed_runs"),
                      ("Model calls", "model_call_latency"), ("Reviewer resume/report", "resume_report_latency")]:
        stats = summary[key]
        lines.append(f"- {name}: n={stats['count']}, mean/median/p95 (ms) = " +
                     "/".join("n/a" if stats[k] is None else f"{stats[k]:.2f}" for k in ("mean_ms", "median_ms", "p95_ms")))
    lines += ["", "Human feedback is scripted, so human wait time is 0 and is not a measured human response time.",
              f"Token usage ({'estimated mock' if report['mode'] == 'offline' else 'provider reported'}): {summary['token_usage']}; usage-unknown calls: {summary['usage_unknown_calls']}.",
              "Compression ratios describe only the diff token estimate, not total provider cost or elapsed-time savings.", "",
              "## Per-run results", "", "| Case | Kind | Status | TP/FP/FN | Citation precision | Processing ms | Check |",
              "|---|---|---|---|---|---|---|"]
    for row in report["runs"]:
        score = row["raw"]
        lines.append(f"| {row['id']} | {row['kind']} | {row['status']} | {score['true_positive']}/{score['false_positive']}/{score['false_negative']} | "
                     f"{_percent(score['citation_precision'])} | {row['timing']['processing_ms']:.2f} | {'pass' if row['passed'] else 'fail'} |")
    lines += ["", "## Definitions and limits", "",
              "Citation precision = unique returned citations matching catalog metadata, retrieved evidence, and the matched finding's allowed rule IDs / unique returned citations.",
              "Finding matching is one-to-one by file, affected line and annotated English concept groups in the description/fix. It is a deterministic relevance rubric, not a semantic proof.",
              "Missing citations affect coverage. Empty denominators are null/n/a, never 100%. Failed/paused attempts remain in quality counts, recall and failure metrics.",
              "Valid-but-irrelevant citations are negative controls: the benchmark flags them even when the production metadata verifier accepts them.",
              "Each run exposes only its patch's source files to codebase_search; expected annotations and scripted answers are outside that workspace.",
              "p95 uses linear interpolation at index (n-1)*0.95. Component retrieval/model times are included in analysis time and must not be added to it again.",
              "See the JSON report for raw/delivered scores, denominators, per-citation decisions, query hashes, configuration and fingerprints."]
    return "\n".join(lines) + "\n"


def run_benchmark(*, mode="offline", output_dir: Path, dataset: Path = DATASET,
                  repeats: int = 1, selected: list[str] | None = None, config: AgentConfig | None = None) -> dict:
    if mode not in {"offline", "live"} or not 1 <= repeats <= 10:
        raise ValueError("Use mode offline/live and 1..10 repeats")
    cases = load_dataset(dataset)
    if selected:
        if set(selected) - {case.id for case in cases}:
            raise ValueError("Unknown benchmark case selection")
        cases = [case for case in cases if case.id in selected]
    config = config or AgentConfig()
    if mode == "live" and any(case.kind == "quality" for case in cases) and (
            not config.api_key or config.api_key == "your_deepseek_api_key_here"):
        raise ValueError("DEEPSEEK_API_KEY is required for live quality runs")
    output_dir = Path(output_dir)
    if (output_dir / "benchmark.json").exists():
        raise ValueError("Choose a fresh benchmark output directory")
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for case in cases:
        for repeat in range(repeats):
            row = run_case(case, mode, output_dir / case.id / f"repeat-{repeat + 1}", config)
            row["repeat"] = repeat + 1
            rows.append(row)
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False)
    files = [Path(__file__), Path(__file__).with_name("phase2_metrics.py"), Path(__file__).with_name("phase2_dataset.py")]
    fingerprint = hashlib.sha256(b"".join(path.read_bytes() for path in files)).hexdigest()
    report = {"version": 1, "mode": mode, "created_at": datetime.now(UTC).isoformat(),
              "model": config.model if mode == "live" else "scripted-offline-fixtures",
              "task_description": BENCHMARK_TASK, "repeats": repeats,
              "revision_at_run": revision.stdout.strip(), "evaluator_sha256": fingerprint,
              "dataset_sha256": hashlib.sha256(Path(dataset).read_bytes()).hexdigest(),
              "response_fixture_sha256": hashlib.sha256(RESPONSES.read_bytes()).hexdigest(),
              "catalog_fingerprint": KnowledgeRetrieverTool().catalog.fingerprint,
              "summary": aggregate(rows), "runs": rows}
    (output_dir / "benchmark.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    (output_dir / "benchmark.md").write_text(markdown_report(report), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--case", action="append")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--fail-on-quality", action="store_true")
    args = parser.parse_args()
    output = args.output_dir or Path("logs/phase2_eval") / (datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    report = run_benchmark(mode=args.mode, output_dir=output, dataset=args.dataset,
                           repeats=args.repeats, selected=args.case)
    print(json.dumps({"output_dir": str(output), "mode": report["mode"], "summary": report["summary"]}, indent=2))
    bad_controls = report["summary"]["controls_passed"] != report["summary"]["controls"]
    bad_quality = report["summary"]["quality_cases_passed"] != report["summary"]["quality_runs"]
    raise SystemExit(1 if bad_controls or (args.fail_on_quality and bad_quality) else 0)


if __name__ == "__main__":
    main()
