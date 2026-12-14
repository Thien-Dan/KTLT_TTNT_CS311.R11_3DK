"""Run the three Phase 2 use cases: python -m evals.phase2_demo --help."""

import argparse
import json
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from agent.checkpointer import get_sqlite_checkpointer
from agent.compressor import estimate_tokens
from agent.config import AgentConfig
from agent.workflow import (
    HumanDecision,
    ReActAnalyzer,
    ReviewWorkflow,
    default_compressor,
)
from evals.phase2_cases import (
    HUMAN_EDIT,
    OfflineDemoLLM,
    file_patches,
    load_cases,
    validate_findings,
    validate_result,
)
from tools.rag_tools import KnowledgeRetrieverTool


class AuditedAnalyzer:
    def __init__(self, analyzer, path: Path):
        self.analyzer, self.path = analyzer, path

    def __call__(self, state):
        name = state["files"][0]["file_path"]
        self._record("started", name)
        result = self.analyzer(state)
        self._record("completed", name)
        return result

    def _record(self, event, name):
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"event": event, "file": name,
                                     "time": datetime.now(UTC).isoformat()}) + "\n")


@contextmanager
def open_workflow(directory: Path, mode: str, config: AgentConfig):
    engine = KnowledgeRetrieverTool()
    saver = get_sqlite_checkpointer(str(directory / "checkpoints.sqlite3"))
    try:
        analyzer = ReActAnalyzer(config=config, retriever=engine,
                                  llm_engine=OfflineDemoLLM() if mode == "offline" else None)
        yield ReviewWorkflow(analyzer=AuditedAnalyzer(analyzer, directory / "analysis_calls.jsonl"),
                             retriever=engine, checkpointer=saver)
    finally:
        saver.conn.close()


def run_case(case_id: str, *, mode: str, output_dir: Path, resume: bool = False,
             stop_after_pause: bool = False, thread_id: str | None = None,
             config: AgentConfig | None = None) -> dict:
    if mode not in {"offline", "live"}:
        raise ValueError("Mode must be offline or live")
    case = load_cases()[case_id]
    directory = Path(output_dir) / case_id
    directory.mkdir(parents=True, exist_ok=True)
    config = replace(config or AgentConfig(), log_dir=str(directory / "traces"), console_log=False)
    if mode == "offline":
        config.api_key = ""
    elif not config.api_key or config.api_key == "your_deepseek_api_key_here":
        raise ValueError("DEEPSEEK_API_KEY is required for live mode")
    active_id = thread_id or case.thread_id
    metadata_path = directory / "run.json"
    if resume:
        previous = json.loads(metadata_path.read_text(encoding="utf-8"))
        if previous["mode"] != mode or previous["thread_id"] != active_id:
            raise ValueError("Resume must use the original mode and thread ID")
    elif metadata_path.exists():
        raise ValueError("Demo output already exists; use --resume or choose a fresh output directory")
    else:
        metadata_path.write_text(json.dumps({"mode": mode, "thread_id": active_id}), encoding="utf-8")
    stats = {
        "files": len(file_patches(case.patch)), "diff_lines": len(case.patch.splitlines()),
        "original_tokens_estimate": estimate_tokens(case.patch),
        "compressed_tokens_estimate": sum(estimate_tokens(default_compressor(block, []))
                                            for block in file_patches(case.patch)),
    }
    stats["compression_reduction_estimate"] = 1 - stats["compressed_tokens_estimate"] / stats["original_tokens_estimate"]
    errors = []
    with open_workflow(directory, mode, config) as workflow:
        def pause():
            state = workflow.graph.get_state(workflow._config(active_id)).values
            return bool(case.pause_after_files and len(state.get("completed_files", [])) >= case.pause_after_files)

        if resume:
            result = workflow.get_result(active_id)
            if result.status == "paused":
                # Four files already done: the deliberate pause has served its purpose.
                callback = pause if len(result.completed_files) < (case.pause_after_files or 0) else None
                result = workflow.resume_processing(active_id, pause_signal=callback)
        else:
            result = workflow.start(case.patch, thread_id=active_id, task_description=case.task_description,
                                    pause_signal=pause if case.pause_after_files else None)
        if case.pause_after_files and result.status == "paused" and len(result.completed_files) == case.pause_after_files:
            (directory / "pause.json").write_text(json.dumps(result.model_dump(), indent=2), encoding="utf-8")
            if stop_after_pause:
                summary = {"case": case_id, "mode": mode, "stage": "paused", "passed": False,
                           "pause_verified": True, "thread_id": active_id, "statistics": stats,
                           "result": result.model_dump(), "errors": []}
                (directory / "result.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
                return summary
    # New saver and analyzer, using only disk checkpoints for continuation.
    with open_workflow(directory, mode, config) as workflow:
        if result.status == "paused" and case.pause_after_files and len(result.completed_files) == case.pause_after_files:
            result = workflow.resume_processing(active_id)
        if result.status == "awaiting_review":
            errors.extend(validate_findings(case, result.issues))
            if not errors:
                updates = []
                if case.id == "style":
                    index = next(i for i, issue in enumerate(result.issues)
                                 if any(c["rule_id"] == "PEP8:E722" for c in issue["citations"]))
                    updates = [{"index": index, "suggested_fix": HUMAN_EDIT}]
                result = workflow.resume(active_id, HumanDecision(
                    action="edit" if updates else "approve", updates=updates,
                    reviewer="tech-lead" if case.id == "style" else "security-lead",
                    comment="Controlled Phase 2 demo", merge_blocked=True if case.id == "security" else None))
        errors.extend(validate_result(case, result))
    calls_path = directory / "analysis_calls.jsonl"
    calls = ([json.loads(line) for line in calls_path.read_text(encoding="utf-8").splitlines()]
             if calls_path.exists() else [])
    counts = Counter(call["file"] for call in calls if call["event"] == "started")
    if case.id == "large-pr":
        if not (directory / "pause.json").exists():
            errors.append("Missing deliberate four-file pause checkpoint")
        if len(counts) != 8 or any(count != 1 for count in counts.values()):
            errors.append("Expected eight file analyses without repeating completed files")
    summary = {"case": case_id, "mode": mode, "stage": result.status, "passed": not errors,
               "thread_id": active_id, "statistics": stats, "analysis_calls": dict(counts),
               "usage_kind": "estimated_mock" if mode == "offline" else "provider_reported",
               "result": result.model_dump(), "errors": list(dict.fromkeys(errors))}
    (directory / "result.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if result.report:
        (directory / "report.md").write_text(result.report, encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=["all", *load_cases()], default="all")
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--stop-after-pause", action="store_true")
    args = parser.parse_args()
    if args.resume and (args.output_dir is None or args.case == "all"):
        parser.error("--resume requires --output-dir and one specific --case")
    if args.stop_after_pause and args.case != "large-pr":
        parser.error("--stop-after-pause is only supported with --case large-pr")
    directory = args.output_dir or Path("logs/phase2_demo") / (datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    summaries = []
    for case_id in load_cases() if args.case == "all" else [args.case]:
        summaries.append(run_case(case_id, mode=args.mode, output_dir=directory,
                                  resume=args.resume, stop_after_pause=args.stop_after_pause))
    print(json.dumps({"output_dir": str(directory), "cases": summaries}, indent=2))
    raise SystemExit(0 if all(row["passed"] or row.get("pause_verified") for row in summaries) else 1)


if __name__ == "__main__":
    main()
