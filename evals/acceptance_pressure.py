"""Isolated acceptance exercises; injected faults/load are not model quality scores."""

import argparse
import hashlib
import json
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from agent.checkpointer import get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
from agent.state import ReviewIssue, TokenUsage
from agent.workflow import AnalysisResult, ReviewWorkflow
from app.session_service import ReviewSessionService
from evals.phase3_eval import run_review, source_manifest, wait_turn, write_json
from evals.phase3_transport import ObservedTransport
from tools.rag_tools import KnowledgeRetrieverTool


class ProbeTransport(ObservedTransport):
    """Retain responses only for the synthetic acceptance fixtures."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.responses = []

    def __call__(self, messages):
        result = super().__call__(messages)
        self.responses.append(result[0])
        return result


def patch(path, content):
    lines = content.splitlines()
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n" + "".join("+" + line + "\n" for line in lines)
    )


def changed_lines(diff):
    from agent.diff import parse_diff

    return {(file.path, 'NEW' if line.is_added else 'OLD',
             line.target_line_no if line.is_added else line.source_line_no, line.value.rstrip('\n'))
            for file in parse_diff(diff) for hunk in file for line in hunk if line.is_added or line.is_removed}


def large_repository(directory, config):
    repo = directory / "repository"
    repo.mkdir(parents=True)
    hooks = directory / "empty-hooks"
    hooks.mkdir()

    def git(*args):
        command = [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            f"core.hooksPath={hooks.resolve()}",
            "-c",
            "user.name=Acceptance Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            *args,
        ]
        return subprocess.check_output(
            command, cwd=repo, text=True, encoding="utf-8", stderr=subprocess.PIPE
        )

    def code(count, offset=0):
        return "".join(
            f'def value_{i}(amount: int) -> int:\n    """Return a deterministic offset."""\n    return amount + {i + offset}\n\n'
            for i in range(count)
        )

    git("init", "-q")
    for i in range(64):
        (repo / f"module_{i:03}.py").write_text(code(16), encoding="utf-8")
    (repo / "bulk.py").write_text(code(400), encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "Synthetic acceptance base")
    base = git("rev-parse", "HEAD").strip()
    for i in range(32):
        (repo / f"module_{i:03}.py").write_text(code(16, offset=1), encoding="utf-8")
    (repo / "bulk.py").write_text(code(400, offset=1), encoding="utf-8")
    diff = git("diff", "--no-ext-diff", "--no-color")
    seen = set()
    units = 0

    def analyze(state):
        nonlocal units
        units += 1
        seen.update(changed_lines(state["diff"]))
        return AnalysisResult()

    saver = get_sqlite_checkpointer(str(directory / "checkpoints.db"))
    started = time.perf_counter()
    try:
        workflow = ReviewWorkflow(
            analyzer=analyze,
            retriever=KnowledgeRetrieverTool(),
            repo_root=str(repo),
            checkpointer=saver,
            config=replace(config, log_dir=str(directory / "traces")),
        )
        result = workflow.start(
            diff,
            thread_id="large-repository",
            require_human_review=False,
            continue_on_file_error=True,
        )
    finally:
        saver.conn.close()
    expected = changed_lines(diff)
    return {
        "transport": "injected_clean_analyzer",
        "repository_files": 65,
        "changed_files": 33,
        "base_sha": base,
        "diff_bytes": len(diff.encode()),
        "diff_sha256": hashlib.sha256(diff.encode()).hexdigest(),
        "review_units": units,
        "changed_lines_expected": len(expected),
        "changed_lines_seen": len(seen),
        "missing_lines": len(expected - seen),
        "extra_lines": len(seen - expected),
        "elapsed_ms": (time.perf_counter() - started) * 1000,
        "status": result.status,
        "completed_files": len(result.completed_files),
        "passed": result.status == "completed"
        and len(result.completed_files) == 33
        and expected == seen,
    }


def concurrency(directory, config):
    directory.mkdir(parents=True)
    lock = threading.Lock()
    active = peak = 0
    rule = KnowledgeRetrieverTool().lookup("PEP484")

    def analyze(state):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.08)
            marker = state["thread_id"]
            return AnalysisResult(
                issues=[
                    ReviewIssue(confidence=0.8, 
                        file_path=state["files"][0]["file_path"],
                        line_number=1,
                        description=f"SYNTHETIC_{marker}",
                        citations=[rule],
                    )
                ],
                knowledge=[rule],
            )
        finally:
            with lock:
                active -= 1

    service = ReviewSessionService(
        directory / "sessions.db",
        config=replace(config, api_key="", log_dir=str(directory / "traces")),
        analyzer=analyze,
        max_workers=4,
    )
    started = time.perf_counter()
    try:
        for i in range(16):
            service.start(
                patch(f"file_{i}.py", f'MARKER = "session_{i}"\n'),
                thread_id=f"session-{i}",
            )
        for i in range(16):
            service.wait_for_idle(f"session-{i}", timeout=60)
        rows = []
        for i in range(16):
            view = service.get_session(f"session-{i}")
            rows.append(
                {
                    "thread": view.thread_id,
                    "status": view.status,
                    "isolated": len(view.issues) == 1
                    and view.issues[0]["description"] == f"SYNTHETIC_session-{i}",
                }
            )
        return {
            "transport": "injected_analyzer",
            "sessions": 16,
            "configured_workers": 4,
            "peak_analyzers": peak,
            "elapsed_ms": (time.perf_counter() - started) * 1000,
            "rows": rows,
            "passed": 2 <= peak <= 4
            and all(r["isolated"] and r["status"] == "awaiting_review" for r in rows),
        }
    finally:
        service.close()


def network_recovery(directory, config):
    rows = []
    for fault in ("timeout", "connection_reset", "rate_limit", "malformed_json"):
        root = directory / fault
        root.mkdir(parents=True)
        calls = dict.fromkeys(SPECIALIST_CLASSES, 0)
        repair = threading.Event()

        class RateLimit(Exception):
            status_code = 429

        def engine(role, calls=calls, repair=repair, fault=fault):
            def invoke(messages):
                calls[role] += 1
                if role == "style" and not repair.is_set():
                    if fault == "timeout":
                        raise TimeoutError("injected")
                    if fault == "connection_reset":
                        raise ConnectionError("injected")
                    if fault == "rate_limit":
                        raise RateLimit("injected")
                    return "{invalid-json", TokenUsage(
                        prompt_tokens=5, completion_tokens=2
                    )
                return json.dumps(
                    {"final_answer": {"complete": True, "issues": []}}
                ), TokenUsage(prompt_tokens=5, completion_tokens=2)

            return invoke

        saver = get_sqlite_checkpointer(str(root / "parent.db"))
        opts = {
            "config": replace(config, api_key="", log_dir=str(root / "traces")),
            "db_path": str(root / "roles.db"),
            "llm_engines": {role: engine(role) for role in calls},
        }
        try:
            workflow = ReviewWorkflow(
                analyzer=MultiAgentOrchestrator(**opts).analyze,
                retriever=lambda *_: [],
                checkpointer=saver,
            )
            first = workflow.start(
                patch("sample.py", "value = 1\n"),
                thread_id="fault",
                require_human_review=False,
                continue_on_file_error=True,
            )
            before = dict(calls)
            repair.set()
            # Recreate the orchestrator: reuse must come from SQLite, not Python memory.
            workflow = ReviewWorkflow(
                analyzer=MultiAgentOrchestrator(**opts).analyze,
                retriever=lambda *_: [],
                checkpointer=saver,
            )
            final = (
                workflow.resume_processing("fault")
                if first.status == "paused"
                else workflow.retry_incomplete("fault")
            )
            state = workflow.graph.get_state(workflow._config("fault")).values
            rows.append(
                {
                    "fault": fault,
                    "first_status": first.status,
                    "final_status": final.status,
                    "calls_before": before,
                    "calls_after": dict(calls),
                    "recorded_calls": state.get("model_call_count"),
                    "recorded_tokens": state.get("token_usage"),
                    "passed": first.status in ("paused", "failed", "incomplete")
                    and final.status == "completed"
                    and calls["security"] == before["security"] == 1
                    and calls["perf"] == before["perf"] == 1,
                }
            )
        finally:
            saver.conn.close()
    return {
        "transport": "injected_provider_faults",
        "cases": rows,
        "passed": all(row["passed"] for row in rows),
    }


def long_conversation(directory, config, live_probes=False):
    directory.mkdir(parents=True)
    replies = []

    def seeded(messages):
        reply = (
            "Đã ghi nhận: BUSINESS_ZERO nghĩa là count=0 trả None; đây là yêu cầu nghiệp vụ chưa áp dụng vào mã."
            if not replies
            else "Đã nhận ghi chú tổng hợp của bạn."
        )
        replies.append(reply)
        return json.dumps(
            {"final_answer": {"answer": reply, "citation_ids": ["review:summary"]}}
        ), TokenUsage(prompt_tokens=10, completion_tokens=3)

    local = replace(
        config,
        api_key=config.api_key if live_probes else "",
        log_dir=str(directory / "traces"),
    )
    service = ReviewSessionService(
        directory / "chat.db",
        config=local,
        conversation_engine=seeded,
        analyzer=lambda _: AnalysisResult(),
    )
    try:
        service.prepare_conversation(
            diff=patch(
                "metrics.py", "def average(total, count):\n    return total / count\n"
            ),
            thread_id="long",
        )
        for i in range(40):
            question = (
                "Quy ước nghiệp vụ BUSINESS_ZERO: count=0 phải trả None, chưa sửa mã."
                if i == 0
                else f"Ghi chú tổng hợp số {i}; chưa yêu cầu review."
            )
            turn = service.conversations.submit(
                "long", message=question, request_id=f"seed-{i}", intent="discuss"
            )
            result = wait_turn(service, "long", turn, 30)
            if result["status"] != "completed":
                raise RuntimeError(f"Seed turn {i} did not complete")
        probe = ProbeTransport(local, "live" if live_probes else "offline", chat=True)
        service.conversations.engine = probe
        questions = [
            "Ở đầu phiên tôi đã nêu quy ước BUSINESS_ZERO. Nhắc lại đúng quy ước đó; nếu không tìm được lịch sử, nói rõ.",
            "Dựa vào quy ước BUSINESS_ZERO vừa nhắc, đề xuất sửa average. Phân biệt yêu cầu nghiệp vụ với mã hiện tại và chưa tuyên bố đã sửa/chạy test.",
        ]
        outputs = []
        for i, question in enumerate(questions):
            turn = service.conversations.submit(
                "long", message=question, request_id=f"probe-{i}", intent="discuss"
            )
            result = wait_turn(
                service,
                "long",
                turn,
                max(60, config.timeout_seconds * config.max_iterations + 30),
            )
            trace = directory / "traces" / f"chat_long_{turn['id']}.jsonl"
            observations = (
                [
                    json.loads(line).get("observation") or ""
                    for line in trace.read_text(encoding="utf-8").splitlines()
                ]
                if trace.exists()
                else []
            )
            outputs.append(
                {
                    "question": question,
                    "status": result["status"],
                    "answer": result.get("answer"),
                    "business_rule_read_from_tool": any(
                        "BUSINESS_ZERO" in value and "count=0" in value
                        for value in observations
                    ),
                }
            )
        first_page = service.conversations.history("long", limit=10)
        return {
            "transport": "synthetic_seeded_history_with_live_probes"
            if live_probes
            else "scripted_history_control",
            "seeded_turns": 40,
            "probe_turns": 2,
            "stored_turns": 42,
            "pagination_has_more": first_page["has_more"],
            "probes": outputs,
            "provider_calls": probe.calls,
            "synthetic_probe_responses": probe.responses,
            "runtime_passed": all(row["status"] == "completed" for row in outputs)
            and first_page["has_more"],
            "semantic_passed": None,
            "gold_rule": "BUSINESS_ZERO: count=0 trả None; chưa áp dụng vào mã.",
        }
    finally:
        service.close()


@dataclass
class LargeLiveCase:
    id: str
    patch: str
    expected_issues: list
    negative_files: list
    expected_verdict: str = "changes_requested"


def live_large(directory, config):
    bulk = "".join(
        f'def offset_{i}(value: int) -> int:\n    """Return the input with an offset."""\n    return value + {i}\n\n'
        for i in range(225)
    )
    diff = (
        patch("bulk.py", bulk)
        + patch(
            "repository.py",
            'def search(db, name: str):\n    """Find a user by name."""\n    return db.execute(f"SELECT * FROM users WHERE name = \'{name}\'")\n',
        )
        + patch(
            "metrics.py",
            'def average(total: float, count: int) -> float:\n    """Return the arithmetic average."""\n    return total / count\n',
        )
        + patch(
            "safe.py",
            'def normalize(value: str) -> str:\n    """Normalize a display value."""\n    return value.strip()\n',
        )
    )
    labels = [
        {
            "file": "repository.py",
            "lines": [3],
            "primary_rule": "CWE-89",
            "allowed_rules": ["CWE-89", "OWASP-CS:SQLi"],
            "concepts": [["sql", "truy vấn"]],
            "severity": "critical",
        },
        {
            "file": "metrics.py",
            "lines": [3],
            "primary_rule": "CWE-369",
            "allowed_rules": ["CWE-369"],
            "concepts": [["0", "zero", "không"]],
            "severity": "warning",
        },
    ]
    case = LargeLiveCase("large-live", diff, labels, ["safe.py"])
    result = run_review(case, "multi", "live", directory, config)
    (directory / "input.patch").write_bytes(diff.encode("utf-8"))
    result["diff_bytes"] = len(diff.encode())
    result["gold_scope_note"] = (
        "Only two primary defects annotated; unmatched valid advisory findings need adjudication."
    )
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live-probes", action="store_true")
    parser.add_argument(
        "--only",
        nargs="+",
        choices=(
            "large_repository",
            "concurrency",
            "network_recovery",
            "long_conversation",
            "large_live",
        ),
    )
    args = parser.parse_args(argv)
    config = replace(AgentConfig(), console_log=False)
    if args.live_probes:
        if not config.api_key or config.api_key.startswith(("your_", "sk-your")):
            raise SystemExit("Live probes require a valid DEEPSEEK_API_KEY in the environment.")
        config.validate()
    args.output.mkdir(parents=True, exist_ok=False)
    manifest = source_manifest()["sha256"]
    report = {
        "source_manifest_sha256": manifest,
        "production_core_unchanged": True,
        "tests": {},
    }
    exercises = [
        (
            "large_repository",
            lambda: large_repository(args.output / "large_repository", config),
        ),
        ("concurrency", lambda: concurrency(args.output / "concurrency", config)),
        (
            "network_recovery",
            lambda: network_recovery(args.output / "network_recovery", config),
        ),
        (
            "long_conversation",
            lambda: long_conversation(
                args.output / "long_conversation", config, args.live_probes
            ),
        ),
    ]
    if args.live_probes:
        exercises.append(
            ("large_live", lambda: live_large(args.output / "large_live", config))
        )
    if args.only:
        exercises = [(name, run) for name, run in exercises if name in args.only]
        if not exercises:
            parser.error("Không có bài thử phù hợp; large_live cần --live-probes")
    for name, run in exercises:
        print(f"Acceptance {name}", flush=True)
        try:
            report["tests"][name] = run()
        except Exception as exc:  # noqa: BLE001 -- retain failed exercises without serializing credentials
            report["tests"][name] = {"passed": False, "error_type": type(exc).__name__}
        write_json(args.output / "pressure.json", report)
    report["production_core_unchanged"] = source_manifest()["sha256"] == manifest
    write_json(args.output / "pressure.json", report)
    print(f"Kết quả: {args.output}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
