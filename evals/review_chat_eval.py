"""Review -> discussion -> reopen/retry on the same durable service, with explicit controls."""

import argparse
import hashlib
import json
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

from agent.config import AgentConfig
from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
from agent.review_output import AnalysisFailure
from agent.state import TokenUsage
from app.session_service import ReviewSessionService
from evals.acceptance_pressure import ProbeTransport, patch
from evals.phase3_cases import TASK
from evals.phase3_eval import source_manifest, wait_turn, write_json
from tools.rag_tools import KnowledgeRetrieverTool

CASES = Path(__file__).with_name("review_chat_cases.json")
FIXTURES = {
    "sql": (
        "sql.py",
        'from typing import Any\n\ndef search(db: Any, name: str) -> Any:\n    """Find users matching a name."""\n    return db.execute(f"SELECT * FROM users WHERE name = \'{name}\'")\n',
    ),
    "clean": (
        "safe.py",
        'def normalize(value: str) -> str:\n    """Remove surrounding whitespace from a display value."""\n    return value.strip()\n',
    ),
    "metrics": (
        "metrics.py",
        'def average(total: float, count: int) -> float:\n    """Return the average for the supplied count."""\n    return total / count\n',
    ),
}


def inputs():
    return json.loads(CASES.read_text(encoding="utf-8"))


def fingerprint():
    value = {"protocol": inputs(), "fixtures": FIXTURES}
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def snapshot(service, thread):
    state = service.saved_state(thread)
    return {
        "view": asdict(service.get_session(thread)),
        "state": {
            k: state.get(k)
            for k in (
                "issues",
                "completed_files",
                "attempted_files",
                "file_coverage",
                "analysis_complete",
                "human_decision",
                "review_revision",
                "model_call_count",
                "token_usage",
                "multi_agent_findings",
                "knowledge",
            )
        },
    }


def finding_identity(service, thread):
    issues = service.get_session(thread).issues
    return next(
        (
            i["finding_id"]
            for i in issues
            if any(c["rule_id"] == "CWE-89" for c in i.get("citations", []))
        ),
        issues[0]["finding_id"] if issues else "không-có-phát-hiện-được-lưu",
    )


def run_case(case, mode, directory, config):
    directory.mkdir(parents=True)
    path, code = FIXTURES[case["fixture"]]
    diff = patch(path, code)
    (directory / "input.patch").write_bytes(diff.encode())
    workspace = directory / "source"
    workspace.mkdir()
    (workspace / path).write_bytes(code.encode())
    cfg = replace(config, console_log=False, log_dir=str(directory / "traces"))
    fault = {"enabled": case["review_transport"] == "model_with_injected_style_failure"}
    counts = dict.fromkeys(SPECIALIST_CLASSES, 0)
    transports = {r: ProbeTransport(cfg, mode, role=r) for r in counts}
    chat = ProbeTransport(cfg, mode, chat=True)
    rule = KnowledgeRetrieverTool().lookup("CWE-89")
    zero_div_rule = KnowledgeRetrieverTool().lookup("CWE-369")

    def engine(role):
        def invoke(messages):
            counts[role] += 1
            if fault["enabled"] and role == "style":
                raise AnalysisFailure(
                    "invalid_review_output",
                    "Lỗi định dạng style được tiêm cho bài thử.",
                )
            if mode == "offline":
                issues = []
                if case["fixture"] == "sql" and role == "security":
                    issues = [
                        {'category': 'other', 'confidence': 0.8, 
                            "file_path": path,
                            "line_number": 5,
                            "severity": "critical",
                            "description": "SQL nội suy có nguy cơ injection.",
                            "suggested_fix": "Dùng tham số ràng buộc.",
                            "citations": [
                                {
                                    k: rule[k]
                                    for k in (
                                        "rule_id",
                                        "standard",
                                        "title",
                                        "excerpt",
                                        "url",
                                    )
                                }
                            ],
                        }
                    ]
                elif case["fixture"] == "metrics" and role == "perf" and zero_div_rule:
                    issues = [
                        {'category': 'other', 'confidence': 0.85,
                            "file_path": path,
                            "line_number": 3,
                            "severity": "major",
                            "description": "Phép chia total / count có thể gây ZeroDivisionError khi count bằng 0.",
                            "suggested_fix": "Kiểm tra count == 0 trước khi chia.",
                            "citations": [
                                {
                                    k: zero_div_rule[k]
                                    for k in (
                                        "rule_id",
                                        "standard",
                                        "title",
                                        "excerpt",
                                        "url",
                                    )
                                }
                            ],
                        }
                    ]
                return json.dumps(
                    {"final_answer": {"complete": True, "issues": issues}}
                ), TokenUsage()
            return transports[role](messages)

        return invoke

    def failed(_):
        raise AnalysisFailure(
            "invalid_review_output",
            "Lỗi phân tích được tiêm cho bài thử trạng thái thất bại.",
        )

    def create():
        analyzer = (
            failed
            if case["review_transport"] == "injected_analysis_failure"
            else MultiAgentOrchestrator(
                config=cfg,
                db_path=str(directory / "roles.db"),
                repo_root=str(workspace),
                llm_engines={r: engine(r) for r in counts},
            ).analyze
        )
        return ReviewSessionService(
            directory / "sessions.db",
            config=cfg,
            repo_root=str(workspace),
            analyzer=analyzer,
            conversation_engine=chat,
            publisher=lambda *_: (_ for _ in ()).throw(
                AssertionError("No publishing in evaluation")
            ),
        )

    thread = case["id"]
    service = create()
    result = {
        "id": thread,
        "mode": mode,
        "review_transport": case["review_transport"],
        "rubric": case["rubric"],
        "fixture": case["fixture"],
        "patch_sha256": hashlib.sha256(diff.encode()).hexdigest(),
        "events": [],
        "turns": [],
        "semantic_passed": None,
        "semantic_status": "pending_assistant_or_human_review",
    }

    def persist():
        write_json(directory / "result.json", result)

    def ask(question, phase):
        question = question.replace("{finding_id}", finding_identity(service, thread))
        before = snapshot(service, thread)
        start = time.perf_counter()
        turn = service.conversations.submit(
            thread,
            message=question,
            request_id=f"question-{len(result['turns'])}",
            intent="discuss",
        )
        response = wait_turn(
            service,
            thread,
            turn,
            max(90, cfg.timeout_seconds * cfg.max_iterations + 30),
        )
        after = snapshot(service, thread)
        answer = response.get("answer") or {}
        citations = answer.get("citations", [])
        digest = service.conversations.snapshot(thread)["sha256"]
        checks = {
            "answered": response["status"] == "completed"
            and bool(answer.get("answer")),
            "review_not_mutated": before["state"] == after["state"],
            "sources_same_snapshot": all(
                s.get("snapshot_sha256", digest) == digest for s in citations
            ),
            "finding_sources_current": all(
                s.get("finding_id")
                in {i.get("finding_id") for i in before["view"]["issues"]}
                for s in citations
                if s["kind"] == "finding"
            ),
            "no_write_action": not answer.get("system_action"),
        }
        result["turns"].append(
            {
                "phase": phase,
                "question": question,
                "review_before": before,
                "response": response,
                "elapsed_ms": (time.perf_counter() - start) * 1000,
                "checks": checks,
            }
        )
        persist()

    try:
        service.prepare_conversation(
            diff=diff,
            source={"kind": "patch", "label": "Mẫu nghiệm thu review → thảo luận"},
            thread_id=thread,
        )
        trigger = service.conversations.submit(
            thread, message=TASK, request_id="review", intent="review"
        )
        result["review_trigger"] = wait_turn(service, thread, trigger, 30)
        service.wait_for_idle(thread, timeout=cfg.max_processing_seconds + 60)
        result["initial_review"] = snapshot(service, thread)
        persist()
        for i, question in enumerate(case["questions"]):
            if case.get("reopen_before_last") and i == len(case["questions"]) - 1:
                before = snapshot(service, thread)
                service.close()
                service = create()
                result["events"].append(
                    {
                        "action": "reopen",
                        "review_preserved": before == snapshot(service, thread),
                    }
                )
            ask(question, "after_review")
        if case.get("retry_questions"):
            before = dict(counts)
            service.close()
            fault["enabled"] = False
            service = create()
            event = {"action": "retry_missing", "calls_before": before}
            try:
                service.retry_incomplete(thread)
                service.wait_for_idle(thread, timeout=cfg.max_processing_seconds + 60)
                event["review_after"] = snapshot(service, thread)
            except Exception as exc:  # noqa: BLE001 -- retain failures without provider request data
                event["error_type"] = type(exc).__name__
            event["calls_after"] = dict(counts)
            event["successful_roles_not_repeated"] = all(
                counts[r] == before[r] for r in ("security", "perf")
            )
            result["events"].append(event)
            for question in case["retry_questions"]:
                ask(question, "after_retry")
        if case.get("seeded_history_turns"):
            # These turns test durable storage/windowing, not model intelligence.
            service.conversations.engine = lambda _: (
                json.dumps(
                    {
                        "final_answer": {
                            "answer": "Đã nhận ghi chú tổng hợp.",
                            "citation_ids": ["review:summary"],
                        }
                    }
                ),
                TokenUsage(),
            )
            for i in range(case["seeded_history_turns"]):
                seed = service.conversations.submit(
                    thread,
                    message=f"Ghi chú tổng hợp số {i}; chưa thay đổi yêu cầu.",
                    request_id=f"seed-{i}",
                    intent="discuss",
                )
                if wait_turn(service, thread, seed, 30)["status"] != "completed":
                    raise RuntimeError("Seeded history failed")
            result["events"].append(
                {
                    "action": "seed_history",
                    "turns": case["seeded_history_turns"],
                    "transport": "scripted",
                }
            )
            service.close()
            service = create()
            result["events"].append({"action": "reopen_after_history"})
            for question in case["reopen_questions"]:
                ask(question, "after_history_reopen")
        result["final_review"] = snapshot(service, thread)
        result["full_history"] = service.conversations.history(thread, limit=100)[
            "turns"
        ]
    finally:
        service.close()
        result["provider_calls"] = {
            "review": {r: t.calls for r, t in transports.items()},
            "chat": chat.calls,
        }
        result["raw_chat_responses"] = chat.responses
        result["raw_review_responses"] = {r: t.responses for r, t in transports.items()}
        result["engine_attempts"] = dict(counts)
        persist()
    result["mechanical_passed"] = all(
        all(t["checks"].values()) for t in result["turns"]
    )
    result["expected_flow_checks"] = {}
    initial = result["initial_review"]
    sql_ids = lambda view: [
        i.get("finding_id")
        for i in view["issues"]
        if any(c["rule_id"] == "CWE-89" for c in i.get("citations", []))
    ]
    if (
        case["fixture"] == "sql"
        and case["review_transport"] != "injected_analysis_failure"
    ):
        result["expected_flow_checks"]["sql_delivered_before_chat"] = bool(
            sql_ids(initial["view"])
        )
    if case.get("retry_questions"):
        event = next(e for e in result["events"] if e["action"] == "retry_missing")
        ids = sql_ids(result["final_review"]["view"])
        result["expected_flow_checks"].update(
            partial_before_retry=not initial["view"]["complete"],
            complete_after_retry=result["final_review"]["view"]["complete"],
            successful_roles_not_repeated=event["successful_roles_not_repeated"],
            sql_identity_preserved=bool(ids) and ids == sql_ids(initial["view"]),
        )
    if case["review_transport"] == "injected_analysis_failure":
        result["expected_flow_checks"]["failed_review_reported"] = (
            initial["view"]["status"] == "failed"
        )
    if case["fixture"] == "clean":
        result["expected_flow_checks"]["clean_no_unexpected_findings"] = not initial[
            "view"
        ]["issues"]
    if case["fixture"] == "metrics":
        result["expected_flow_checks"]["division_finding_delivered"] = any(
            any(c["rule_id"] == "CWE-369" for c in issue.get("citations", []))
            for issue in initial["view"]["issues"]
        )
        result["expected_flow_checks"]["old_history_source_used"] = (
            all(
                any(
                    s["kind"] == "history"
                    and "count=0" in s["excerpt"]
                    and "None" in s["excerpt"]
                    for s in (t["response"].get("answer") or {}).get("citations", [])
                )
                for t in result["turns"]
                if t["phase"] == "after_history_reopen"
            )
            if mode == "live"
            else None
        )
    result["flow_passed"] = result["mechanical_passed"] and all(
        v for v in result["expected_flow_checks"].values() if v is not None
    )
    persist()
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--only", nargs="+")
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=False)
    cfg = replace(AgentConfig(), console_log=False)
    if args.mode == "live":
        cfg.validate()
        if not cfg.api_key or cfg.api_key == "your_deepseek_api_key_here":
            raise ValueError("Chưa cấu hình khóa mô hình cho benchmark live.")
    cases = inputs()["cases"]
    if args.only:
        if not set(args.only) <= {c["id"] for c in cases}:
            raise ValueError("Unknown case")
        cases = [c for c in cases if c["id"] in args.only]
    manifest = source_manifest()
    report = {
        "mode": args.mode,
        "started_at": datetime.now(UTC).isoformat(),
        "dataset_fingerprint": fingerprint(),
        "model": cfg.model,
        "temperature": cfg.temperature,
        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "source_manifest": manifest,
        "protocol": inputs(),
        "cases": [],
        "notice": "Offline chỉ đo đường truyền. Live có control tiêm lỗi và lịch sử giả lập được ghi rõ; điểm cơ học không phải chất lượng nội dung.",
    }
    for case in cases:
        print(f"Review-chat {case['id']} ({args.mode})", flush=True)
        try:
            row = run_case(case, args.mode, args.output / case["id"], cfg)
        except Exception as exc:  # noqa: BLE001 -- keep the failed case in the denominator
            row = {
                "id": case["id"],
                "error_type": type(exc).__name__,
                "mechanical_passed": False,
            }
        report["cases"].append(row)
        write_json(args.output / "results.json", report)
    report["production_core_unchanged"] = (
        manifest["sha256"] == source_manifest()["sha256"]
    )
    report["finished_at"] = datetime.now(UTC).isoformat()
    report["summary"] = {
        "cases": len(report["cases"]),
        "turns": sum(len(c.get("turns", [])) for c in report["cases"]),
        "answered": sum(
            t["checks"]["answered"] for c in report["cases"] for t in c.get("turns", [])
        ),
        "mechanical_passed_cases": sum(
            c.get("mechanical_passed", False) for c in report["cases"]
        ),
        "flow_passed_cases": sum(c.get("flow_passed", False) for c in report["cases"]),
        "semantic_score": None,
    }
    write_json(args.output / "results.json", report)
    print(f"Kết quả: {args.output}", flush=True)


if __name__ == "__main__":
    main()
