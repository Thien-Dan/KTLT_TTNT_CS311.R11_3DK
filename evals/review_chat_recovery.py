"""One explicit recovery per recorded failure, on copies; never overwrite measured runs."""

import argparse
import hashlib
import json
import shutil
from dataclasses import replace
from pathlib import Path

from agent.checkpointer import get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
from agent.workflow import ReviewWorkflow
from app.session_service import ReviewSessionService
from evals.acceptance_pressure import ProbeTransport
from evals.phase3_cases import load_conversations
from evals.phase3_eval import run_conversation, source_manifest, wait_turn, write_json
from evals.review_chat_eval import snapshot


def hashes(directory):
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in directory.glob("*.db")
    }


def copy_workspace(original, target):
    before = hashes(original)
    shutil.copytree(original, target, ignore=shutil.ignore_patterns("traces", "*.json"))
    assert hashes(target) == before
    return before


def recover_chat(original, case, index, output, config):
    output.mkdir(parents=True)
    before_hash = copy_workspace(original, output / "workspace")
    workspace = output / "workspace"
    cfg = replace(config, log_dir=str(output / "traces"))
    transport = ProbeTransport(cfg, "live", chat=True)

    def forbidden(_):
        raise AssertionError("Recovery discussion must not rerun review")

    service = ReviewSessionService(
        workspace / "sessions.db",
        config=cfg,
        repo_root=str(workspace / "source"),
        conversation_engine=transport,
        analyzer=forbidden,
    )
    thread = case["id"]
    question = case["turns"][index]["question"]
    try:
        before = snapshot(service, thread)
        turn = service.conversations.submit(
            thread, message=question, request_id=f"recovery-{index}", intent="discuss"
        )
        response = wait_turn(
            service, thread, turn, config.timeout_seconds * config.max_iterations + 60
        )
        after = snapshot(service, thread)
        result = {
            "case": thread,
            "original_turn_index": index,
            "question": question,
            "original_response": case["turns"][index]["response"],
            "response": response,
            "review_unchanged": before == after,
            "review_before": before,
            "review_after": after,
            "context_note": "Gửi lại câu hỏi ở cuối bản sao phiên, có thêm các lượt đã hoàn tất sau câu hỏi lỗi; không phải replay cùng lịch sử tiền tố.",
            "provider_calls": transport.calls,
            "raw_responses": transport.responses,
        }
    finally:
        service.close()
    result["original_databases_unchanged"] = hashes(original) == before_hash
    assert result["original_databases_unchanged"] and result["review_unchanged"]
    write_json(output / "result.json", result)
    return result


def recover_large(original, output, config):
    output.mkdir(parents=True)
    before_hash = copy_workspace(original, output / "workspace")
    workspace = output / "workspace"
    cfg = replace(config, log_dir=str(output / "traces"))
    transports = {
        role: ProbeTransport(cfg, "live", role=role) for role in SPECIALIST_CLASSES
    }
    orchestrator = MultiAgentOrchestrator(
        config=cfg,
        repo_root=str(workspace / "source"),
        db_path=str(workspace / "memory.db"),
        llm_engines=transports,
    )

    def analyze(state):
        for transport in transports.values():
            transport.current_file = state["files"][0]["file_path"]
        return orchestrator.analyze(state)

    saver = get_sqlite_checkpointer(str(workspace / "checkpoints.db"))
    workflow = ReviewWorkflow(
        analyzer=analyze, checkpointer=saver, repo_root=str(workspace / "source")
    )
    thread = "bench-large-live"
    try:
        before = dict(workflow.graph.get_state(workflow._config(thread)).values)
        recovered = workflow.retry_incomplete(thread)
        after = dict(workflow.graph.get_state(workflow._config(thread)).values)
        result = {
            "original_status": before.get("status"),
            "status": recovered.status,
            "completed_files": recovered.completed_files,
            "issues": recovered.issues,
            "file_coverage": after.get("file_coverage"),
            "token_usage_before": before.get("token_usage"),
            "token_usage_after": after.get("token_usage"),
            "model_calls_before": before.get("model_call_count"),
            "model_calls_after": after.get("model_call_count"),
            "provider_calls": {r: t.calls for r, t in transports.items()},
            "raw_responses": {r: t.responses for r, t in transports.items()},
            "before_coverage": before.get("file_coverage"),
            "successful_roles_reused": not transports["security"].calls
            and not transports["style"].calls,
            "new_calls_only_metrics": all(
                c["file"] == "metrics.py" for t in transports.values() for c in t.calls
            ),
        }
    finally:
        saver.conn.close()
    result["original_databases_unchanged"] = hashes(original) == before_hash
    assert result["original_databases_unchanged"]
    write_json(output / "result.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--e2e", type=Path, required=True)
    parser.add_argument("--legacy", type=Path, required=True)
    parser.add_argument("--large", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=False)
    cfg = replace(AgentConfig(), console_log=False)
    cfg.validate()
    if not cfg.api_key:
        raise ValueError("Chưa cấu hình API.")
    manifest = source_manifest()
    report = {
        "source_manifest": manifest,
        "original_e2e": str(args.e2e),
        "chats": [],
        "legacy": [],
        "policy": "Một lần thử lại mỗi phần đã thất bại; giữ nguyên kết quả lần đầu và SQLite gốc. Không tự lặp tới khi đạt.",
    }
    original = json.loads((args.e2e / "results.json").read_text(encoding="utf-8"))
    for case in original["cases"]:
        for index, turn in enumerate(case.get("turns", [])):
            if turn["checks"]["answered"]:
                continue
            print(f"Recover chat {case['id']}/{index}", flush=True)
            report["chats"].append(
                recover_chat(
                    args.e2e / case["id"],
                    case,
                    index,
                    args.output / f"{case['id']}-{index}",
                    cfg,
                )
            )
            write_json(args.output / "results.json", report)
    old = json.loads(args.legacy.read_text(encoding="utf-8"))
    cases = {c["id"]: c for c in load_conversations()}
    for row in old["conversations"]:
        if row["category"] == "intent" or all(
            t.get("answer") for t in row.get("turns", [])
        ):
            continue
        print(f"Recover legacy case {row['id']}", flush=True)
        report["legacy"].append(
            run_conversation(
                cases[row["id"]], "live", args.output / f"legacy-{row['id']}", cfg
            )
        )
        write_json(args.output / "results.json", report)
    print("Recover large missing unit", flush=True)
    report["large"] = recover_large(args.large, args.output / "large", cfg)
    report["production_core_unchanged"] = (
        manifest["sha256"] == source_manifest()["sha256"]
    )
    write_json(args.output / "results.json", report)
    print(f"Kết quả: {args.output}", flush=True)


if __name__ == "__main__":
    main()
