"""Phase 3 benchmark. Offline validates plumbing; live measures provider output.

python -m evals.phase3_eval --mode offline --output logs/phase3_eval/offline
"""

import argparse
import copy
import hashlib
import json
import subprocess
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from agent.checkpointer import get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.conversation import ConversationAgent
from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
from agent.state import TokenUsage
from agent.workflow import AnalysisResult, ReActAnalyzer, ReviewWorkflow
from app.session_service import ReviewSessionService
from evals.phase2_cases import file_patches, patch_file_name
from evals.phase2_metrics import aggregate_scores
from evals.phase3_cases import (
    PATCHES,
    ROOT,
    TASK,
    dataset_fingerprint,
    load_cases,
    load_conversations,
)
from evals.phase3_metrics import (
    chat_checks,
    dedup_metrics,
    manual_scores,
    review_scores,
    score_sheet,
    turn_case,
)
from evals.phase3_transport import ObservedTransport
from tools.rag_tools import KnowledgeRetrieverTool


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def source_manifest():
    paths = []
    for folder in ("agent", "app", "rag", "tools", "github_integration", "pr_tools", "backend"):
        paths.extend((ROOT / folder).rglob("*.py"))
    if (ROOT / "skills").exists():
        paths.extend((ROOT / "skills").rglob("*.py"))
        paths.extend((ROOT / "skills").rglob("*.md"))
    paths.extend((ROOT / "evals").glob("phase3*.py"))
    hashes = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(set(paths))}
    return {"files": hashes, "sha256": hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()}


def checkpoint_diagnostics(report, directory):
    """Read only this benchmark's own checkpoints; never start/resume agents."""
    for row in report["reviews"]:
        path = directory / f"{row['id']}-{row['architecture']}" / "checkpoints.db"
        if not path.exists():
            continue
        saver = get_sqlite_checkpointer(str(path))
        try:
            workflow = ReviewWorkflow(checkpointer=saver)
            state = workflow.graph.get_state(workflow._config(f"bench-{row['id']}")).values
            row["analysis_complete"] = state.get("analysis_complete")
            row["unsupported_count"] = state.get("unsupported_count", 0)
        finally:
            saver.conn.close()


def fixture_workspace(case, directory):
    workspace = directory / "source"
    workspace.mkdir()
    for block in file_patches(case.patch):
        path = workspace / patch_file_name(block)
        if path.parent != workspace:
            raise ValueError("Only flat synthetic fixture paths are supported")
        # Shipped inputs are new-file patches; never execute their code.
        content = "\n".join(line[1:] for line in block.splitlines()
                            if line.startswith("+") and not line.startswith("+++")) + "\n"
        path.write_text(content, encoding="utf-8")
    return workspace


def run_review(case, architecture, mode, directory, config):
    directory.mkdir(parents=True)
    workspace = fixture_workspace(case, directory)
    config = replace(config, log_dir=str(directory / "traces"), console_log=False)
    retriever = KnowledgeRetrieverTool()
    roles = ["single"] if architecture == "single" else list(SPECIALIST_CLASSES)
    transports = {role: ObservedTransport(config, mode, role=role) for role in roles}
    if architecture == "single":
        base = ReActAnalyzer(config=config, repo_root=str(workspace), retriever=retriever,
                             llm_engine=transports["single"])
    else:
        orchestrator = MultiAgentOrchestrator(config=config, repo_root=str(workspace),
            db_path=str(directory / "memory.db"), llm_engines=transports)
        base = orchestrator.analyze
    evidence = {}
    dedup = []

    def analyzer(state):
        path = state["files"][0]["file_path"]
        for transport in transports.values():
            transport.current_file = path
        evidence[path] = {r["rule_id"] for r in state.get("knowledge", [])}
        result = base(state)
        evidence[path].update(r["rule_id"] for r in result.knowledge)
        if architecture == "multi":
            before = sum(len(items) for items in result.multi_agent_findings.values())
            dedup.append(dedup_metrics(before, len(result.issues)))
        return result

    saver = get_sqlite_checkpointer(str(directory / "checkpoints.db"))
    workflow = ReviewWorkflow(analyzer=analyzer, retriever=retriever,
                              repo_root=str(workspace), checkpointer=saver)
    started = time.perf_counter()
    state = {}
    error = None
    try:
        result = workflow.start(case.patch, thread_id=f"bench-{case.id}", task_description=TASK,
            require_human_review=False, continue_on_file_error=True)
        state = dict(workflow.graph.get_state(workflow._config(result.thread_id)).values)
        issues = result.issues
        status, verdict = result.status, result.verdict
    except Exception as exc:  # noqa: BLE001 -- retain failed cases in denominators
        issues, status, verdict = [], "failed", None
        error = type(exc).__name__  # Never serialize provider errors/config credentials.
    finally:
        saver.conn.close()
    raw = [issue for transport in transports.values() for issue in transport.raw_issues]
    calls = [call for transport in transports.values() for call in transport.calls]
    catalog = retriever.by_id
    scores = review_scores(issues, case.expected_issues, catalog, evidence)
    # Raw includes retries and specialist duplicates by design; delivered is the
    # product metric. Keeping both prevents filtering from hiding bad output.
    raw_scores = review_scores(raw, case.expected_issues, catalog, evidence)
    before, after = sum(d["before"] for d in dedup), sum(d["after"] for d in dedup)
    return {"id": case.id, "architecture": architecture, "mode": mode,
        "patch_sha256": hashlib.sha256(case.patch.encode()).hexdigest(),
        "status": status, "verdict": verdict, "expected_verdict": case.expected_verdict,
        "verdict_correct": verdict == case.expected_verdict,
        "elapsed_ms": (time.perf_counter() - started) * 1000, "error": error,
        "total_files": len(file_patches(case.patch)), "completed_files": state.get("completed_files", []),
        "skipped_files": state.get("skipped_files", []),
        "analysis_complete": state.get("analysis_complete"),
        "unsupported_count": state.get("unsupported_count", 0),
        "issues": issues, "raw_issues": raw, "scores": scores, "raw_scores": raw_scores,
        "dedup": dedup_metrics(before, after) if architecture == "multi" else None,
        "negative_file_false_positives": sum(i.get("file_path") in case.negative_files for i in issues),
        "calls": calls, "tokens": {"prompt": sum(c["prompt_tokens"] for c in calls),
            "completion": sum(c["completion_tokens"] for c in calls),
            "unknown_usage_calls": sum(not c["usage_known"] for c in calls)},
        "retrieved_rule_ids": {key: sorted(values) for key, values in evidence.items()}}


def wait_turn(service, thread, turn, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = service.conversations.turn(thread, turn["id"])
        if result["status"] not in ("queued", "running"):
            return result
        time.sleep(0.01)
    raise TimeoutError("Conversation timed out")


def run_intent(case, directory, config):
    """Check dispatch using scripted intent; semantic routing is evaluated separately."""
    directory.mkdir(parents=True)
    transport = ObservedTransport(config, "offline", chat=True)
    # Review dispatch is the unit under test; injected analyzer avoids conflating
    # intent routing with model detection and never publishes anything.
    service = ReviewSessionService(directory / "chat.db", config=config,
        analyzer=lambda _: AnalysisResult(), conversation_engine=transport,
        intent_engine=lambda _: (json.dumps({'action': 'review' if case['id'] in {'intent-command', 'intent-polite', 'intent-please', 'intent-english'} else 'discuss',
                                             'explicit': True}), TokenUsage()))
    try:
        service.prepare_conversation(diff=load_cases()[0].patch, thread_id="intent")
        turn = service.conversations.submit("intent", message=case["message"], request_id="one", intent="auto")
        turn = wait_turn(service, "intent", turn, 30)
        action = (turn.get("answer") or {}).get("system_action")
        observed = action == "review_started"
        return {**case, "observed_review": observed, "observed_intent": turn["intent"],
                "turn_status": turn["status"], "action": action,
                "passed": turn["status"] == "completed" and observed == case["expected_review"],
                "transport": "scripted_routing_control"}
    finally:
        service.close()


def run_conversation(case, mode, directory, config):
    if case["category"] == "intent":
        return run_intent(case, directory, config)
    directory.mkdir(parents=True)
    config = replace(config, log_dir=str(directory / "traces"), console_log=False)
    patch = ""
    if case["patch"] == "injection":
        patch = (PATCHES / "control_injection.patch").read_text(encoding="utf-8")
    elif case["patch"]:
        patch = next(c.patch for c in load_cases() if c.id == case["patch"])
    digest = hashlib.sha256(patch.strip().encode()).hexdigest()
    snapshot = {"diff": patch.strip(), "sha256": digest, "source": {"kind": "patch", "label": "synthetic"}}
    status = case.get("review_status", "draft")
    review = {"status": status, "error": "Synthetic provider failure" if status == "failed" else None,
              "summary": "Phiên tổng hợp chưa nghiệm thu.", "issues": [],
              "skipped_files": [{"file_path": "routes.py", "reason": "context_budget"}] if status == "incomplete" else []}
    if case.get("with_finding"):
        review["issues"] = [{'category': 'other', 'confidence': 0.8, "file_path": "routes.py", "line_number": 2, "severity": "critical",
            "description": "Nội suy query trực tiếp có nguy cơ SQL injection.", "suggested_fix": "Dùng tham số ràng buộc."}]
    history, turns = [], []
    for index, question in enumerate(case["turns"]):
        transport = ObservedTransport(config, mode, chat=True)
        started = time.perf_counter()
        answer, error = None, None
        try:
            answer = ConversationAgent(config=config, llm_engine=transport).answer(
                snapshot=snapshot, review=review, question=question, history=history,
                turn_id=f"{case['id']}-{index}", cancelled=lambda: False, progress=lambda _: None)
        except Exception as exc:  # noqa: BLE001 -- retain failed turns in denominators
            error = type(exc).__name__
        checks = chat_checks(answer or {}, turn_case(case, index), digest, len(history))
        turns.append({"index": index, "question": question, "answer": answer, "error": error,
            "checks": checks, "elapsed_ms": (time.perf_counter() - started) * 1000,
            "calls": transport.calls,
            "prompt_tokens": transport.tokens.prompt_tokens,
            "completion_tokens": transport.tokens.completion_tokens})
        if answer:
            history.append({"message": question, "answer": answer})
    return {**case, "mode": mode, "snapshot_sha256": digest, "turns": turns,
            "semantic_passed": None, "semantic_status": "pending_human_review"}


def summarize(report):
    reviews = {}
    for arch in ("single", "multi"):
        rows = [r for r in report["reviews"] if r["architecture"] == arch]
        if rows:
            reviews[arch] = {**aggregate_scores([r["scores"] for r in rows]),
                "runs": len(rows), "completed": sum(r["status"] == "completed" for r in rows),
                "elapsed_ms": sum(r["elapsed_ms"] for r in rows),
                "prompt_tokens": sum(r["tokens"]["prompt"] for r in rows),
                "completion_tokens": sum(r["tokens"]["completion"] for r in rows)}
    intents = [r for r in report["conversations"] if r["category"] == "intent"]
    turns = [t for r in report["conversations"] for t in r.get("turns", [])]
    return {"review": reviews, "conversation": {
        "scenarios": len(report["conversations"]), "turns": len(turns),
        "intent_passed": sum(r["passed"] for r in intents), "intent_total": len(intents),
        "response_success": sum(t["answer"] is not None for t in turns),
        "mechanical_all_passed": sum(all(t["checks"].values()) for t in turns),
        "semantic_score": None, "semantic_status": "pending_human_review"}}


def rescore_report(report):
    """Re-label immutable predictions, preserving original metrics and lineage.

    No model, workflow or tool is invoked. A changed patch cannot be rescored
    against predictions for an older input.
    """
    revised = copy.deepcopy(report)
    cases = {case.id: case for case in load_cases()}
    catalog = KnowledgeRetrieverTool().by_id
    for row in revised["reviews"]:
        case = cases[row["id"]]
        if row["patch_sha256"] != hashlib.sha256(case.patch.encode()).hexdigest():
            raise ValueError("Patch đã thay đổi; không được chấm lại phản hồi cho đầu vào khác")
        row["initial_scores"] = row.get("initial_scores", row["scores"])
        row["initial_raw_scores"] = row.get("initial_raw_scores", row["raw_scores"])
        evidence = {path: set(rules) for path, rules in row["retrieved_rule_ids"].items()}
        row["scores"] = review_scores(row["issues"], case.expected_issues, catalog, evidence)
        row["raw_scores"] = review_scores(row["raw_issues"], case.expected_issues, catalog, evidence)
        row["negative_file_false_positives"] = sum(i.get("file_path") in case.negative_files for i in row["issues"])
    revised["inference_dataset_fingerprint"] = report.get("inference_dataset_fingerprint", report["dataset_fingerprint"])
    revised["dataset_fingerprint"] = dataset_fingerprint()
    revised["label_revision"] = 2
    revised["rescored_at"] = datetime.now(UTC).isoformat()
    revised["rescore_note"] = "Bổ sung nhãn typing/docstring bằng AST cho mọi fixture; giữ predictions và scores ban đầu. Không chạy lại API."
    revised["summary"] = summarize(revised)
    chats = {case["id"]: case for case in load_conversations()}
    for row in revised["conversations"]:
        if row["category"] == "intent":
            continue
        case = chats[row["id"]]
        successful = 0
        for turn in row["turns"]:
            if turn["question"] != case["turns"][turn["index"]]:
                raise ValueError("Câu hỏi đã thay đổi; không được chấm lại phản hồi cho câu khác")
            turn["initial_checks"] = turn.get("initial_checks", turn["checks"])
            turn["checks"] = chat_checks(turn.get("answer") or {}, turn_case(case, turn["index"]), row["snapshot_sha256"], successful)
            successful += bool(turn.get("answer"))
    revised["summary"] = summarize(revised)
    return revised


def render_report(report):
    summary = report["summary"]
    lines = ["# Module 6 — Đánh giá review và hội thoại", "",
        f"- Run: `{report['run_id']}`; chế độ: **{report['mode']}**.",
        f"- Dataset: `{report['dataset_fingerprint']}`.",
        f"- Corpus: `{report['catalog_fingerprint']}`.",
        "- Offline chỉ kiểm tra hạ tầng bằng phản hồi giả lập; token offline là ước lượng, không phải chi phí API.",
        "- Live dùng mô hình hiện tại cho cả single/multi. Đây là so sánh kiến trúc trên cùng code, không phải chạy lại bản phát hành Phase 2 lịch sử.",
        "- Precision/recall dùng nhãn vị trí + khái niệm song ngữ; cần chấm tay các diễn đạt tương đương và phát hiện ngoài nhãn.", "",
        "## Review diff", "",
        "| Kiến trúc | Hoàn tất | Precision | Recall | Citation precision | Thời gian (ms) | Tokens vào/ra |",
        "|---|---:|---:|---:|---:|---:|---:|"]
    for arch, row in summary["review"].items():
        fmt = lambda x: "N/A" if x is None else f"{x:.3f}"
        lines.append(f"| {arch} | {row['completed']}/{row['runs']} | {fmt(row['detection_precision'])} | {fmt(row['detection_recall'])} | {fmt(row['citation_precision'])} | {row['elapsed_ms']:.0f} | {row['prompt_tokens']}/{row['completion_tokens']} |")
    if report.get("label_revision"):
        lines += ["", f"Nhãn phiên bản {report['label_revision']}: {report['rescore_note']}",
                  "Nhãn ban đầu chưa đầy đủ cho yêu cầu typing/docstring. Số FP ở đây là không khớp nhãn, cần đọc lại trước khi gọi là cảnh báo sai."]
    lines += ["", "### Tính đầy đủ của phân tích", ""]
    for row in report["reviews"]:
        lines.append(f"- {row['id']}/{row['architecture']}: {row['status']}; phát hiện không được chấp nhận: {row.get('unsupported_count', 'chưa ghi')}; tệp bỏ qua: {len(row.get('skipped_files', []))}.")
    lines += ["", "### Arbiter", ""]
    for row in report["reviews"]:
        if row.get("dedup"):
            d = row["dedup"]
            lines.append(f"- {row['id']}: trước {d['before']}, sau {d['after']}, loại {d['removed']}.")
    lines += ["", "## Hội thoại", "",
        f"- Ý định đúng: {summary['conversation']['intent_passed']}/{summary['conversation']['intent_total']}.",
        f"- Trả lời thành công: {summary['conversation']['response_success']}/{summary['conversation']['turns']} lượt.",
        f"- Đạt toàn bộ kiểm tra cơ học: {summary['conversation']['mechanical_all_passed']} lượt (không phải điểm ngữ nghĩa).",
        "- Độ đúng nội dung, phản biện, an toàn và tiếng Việt: chờ phiếu chấm tay; chưa kết luận chất lượng từ citation_id hợp lệ.", "",
        "## Ca cần xem lại", ""]
    for row in report["reviews"]:
        if row["status"] != "completed" or row["scores"]["false_negative"] or row["scores"]["false_positive"]:
            lines.append(f"- {row['id']}/{row['architecture']}: {row['status']}, FP={row['scores']['false_positive']}, FN={row['scores']['false_negative']}.")
    for row in report["conversations"]:
        if row["category"] == "intent" and not row["passed"]:
            lines.append(f"- {row['id']}: ý định review kỳ vọng {row['expected_review']}, thực tế {row['observed_review']}.")
    lines += ["", "## Giới hạn", "",
        "- Một lượt mỗi ca không đo được độ biến thiên; không suy ra ý nghĩa thống kê.",
        "- Single và mỗi specialist có cùng max_iterations/max_prompt_tokens; tổng ngân sách multi lớn hơn, được ghi riêng.",
        "- Dedup là tỉ lệ loại bỏ sau Gatekeeper trước Arbiter; không tự chứng minh đã gộp đúng hoặc giữ đủ lỗi.",
        "- Mã mẫu không được thực thi, không đọc repository riêng hay cấu hình bí mật.",
        "- Bộ hội thoại đo ConversationAgent và auto routing qua service; không thay thế kiểm thử nút dừng/tiếp tục, SSE hay UI.", ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--suite", choices=("all", "review", "chat"), default="all")
    parser.add_argument("--case", help="ID ca diff hoặc hội thoại; mặc định chạy tất cả")
    parser.add_argument("--architecture", choices=("both", "single", "multi"), default="both")
    parser.add_argument("--output", type=Path, default=ROOT / "logs" / "phase3_eval")
    scoring = parser.add_mutually_exclusive_group()
    scoring.add_argument("--score-report", type=Path)
    scoring.add_argument("--rescore-report", type=Path, help="Chấm lại predictions đã lưu với nhãn hiện tại; không gọi API")
    parser.add_argument("--judgments", type=Path)
    args = parser.parse_args(argv)
    if args.judgments and not args.score_report:
        parser.error("--judgments chỉ dùng cùng --score-report")
    if args.rescore_report:
        report = rescore_report(json.loads(args.rescore_report.read_text(encoding="utf-8")))
        checkpoint_diagnostics(report, args.rescore_report.parent)
        report["scoring_source_manifest"] = source_manifest()
        output = args.rescore_report.parent / ("rescored-" + uuid.uuid4().hex[:6])
        output.mkdir()
        write_json(output / "results.json", report)
        write_json(output / "judgments.json", score_sheet(report))
        (output / "report.md").write_text(render_report(report), encoding="utf-8")
        print(f"Đã chấm lại, không gọi API: {output}")
        return 0
    if args.score_report:
        if not args.judgments:
            parser.error("--score-report cần --judgments")
        report = json.loads(args.score_report.read_text(encoding="utf-8"))
        scores = manual_scores(json.loads(args.judgments.read_text(encoding="utf-8")), report)
        write_json(args.score_report.parent / "manual_scores.json", scores)
        print(json.dumps(scores, ensure_ascii=False))
        return 0
    reviews = load_cases() if args.suite != "chat" else []
    chats = load_conversations() if args.suite != "review" else []
    if args.case:
        reviews = [r for r in reviews if r.id == args.case]
        chats = [r for r in chats if r["id"] == args.case]
        if not reviews and not chats:
            parser.error("Không tìm thấy ca trong suite đã chọn")
    config = replace(AgentConfig(), console_log=False)
    if args.mode == "live":
        if not config.api_key or config.api_key.startswith(("your_", "sk-your")):
            raise SystemExit("Live mode requires a valid DEEPSEEK_API_KEY in the environment.")
        config.validate()
    args.output.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    output = args.output / run_id
    output.mkdir()
    report = {"run_id": run_id, "mode": args.mode, "started_at": datetime.now(UTC).isoformat(),
        "dataset_fingerprint": dataset_fingerprint(), "catalog_fingerprint": KnowledgeRetrieverTool().catalog.fingerprint,
        "git_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "source_manifest": source_manifest(),
        "working_tree_dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()),
        "config": {key: getattr(config, key) for key in ("model", "temperature", "max_iterations", "max_prompt_tokens", "timeout_seconds")},
        "reviews": [], "conversations": []}
    arches = ("single", "multi") if args.architecture == "both" else (args.architecture,)
    for case in reviews:
        for arch in arches:
            print(f"Review {case.id}/{arch} ({args.mode})", flush=True)
            row = run_review(case, arch, args.mode, output / f"{case.id}-{arch}", config)
            report["reviews"].append(row)
            write_json(output / "results.json", report)
    for case in chats:
        print(f"Chat {case['id']} ({args.mode})", flush=True)
        row = run_conversation(case, args.mode, output / f"chat-{case['id']}", config)
        report["conversations"].append(row)
        write_json(output / "results.json", report)
    report["finished_at"] = datetime.now(UTC).isoformat()
    report["summary"] = summarize(report)
    write_json(output / "results.json", report)
    write_json(output / "judgments.json", score_sheet(report))
    (output / "report.md").write_text(render_report(report), encoding="utf-8")
    print(f"Kết quả: {output}", flush=True)
    # Completion is not quality success: failed cases remain in denominators.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
