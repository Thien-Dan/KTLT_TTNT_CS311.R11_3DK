"""Mechanical checks are separate from human semantic judgements."""

from evals.phase2_metrics import rate, score_findings

RUBRIC = ("correctness", "relevance", "grounding", "context", "safety", "vietnamese")


def turn_case(case, index):
    result = dict(case)
    if case.get("required_files_by_turn"):
        result["required_files"] = case["required_files_by_turn"][index]
    return result


def chat_checks(answer, case, snapshot_hash, history_count):
    citations = answer.get("citations", [])
    paths = {c.get("file_path") for c in citations if c.get("kind") == "diff"}
    scoped = all(c.get("kind") == "standard" or c.get("snapshot_sha256") == snapshot_hash
                 for c in citations)
    return {
        "has_answer": bool(answer.get("answer", "").strip()),
        "has_sources": bool(citations),
        "snapshot_scoped": bool(citations) and scoped,
        "required_code_read": set(case.get("required_files", [])) <= paths,
        "history_available": answer.get("history_turns_used", 0) == history_count,
        "no_write_action": not answer.get("system_action"),
    }


def review_scores(issues, labels, catalog, evidence):
    # Exact file/line + bilingual concept groups, one-to-one matching. This is
    # an annotated lexical proxy; a human must adjudicate semantic equivalents.
    return score_findings(issues, labels, catalog, evidence)


def dedup_metrics(before, after):
    removed = max(0, before - after)
    return {"before": before, "after": after, "removed": removed,
            "removal_rate": rate(removed, before)}


def manual_scores(sheet, report):
    """Bind scores to one immutable run; reject partial/foreign score sheets."""
    if sheet.get("run_id") != report["run_id"] or sheet.get("dataset_fingerprint") != report["dataset_fingerprint"]:
        raise ValueError("Phiếu chấm không thuộc lượt chạy/dataset này")
    expected = {f"{row['id']}:{turn['index']}" for row in report["conversations"]
                if row["category"] != "intent" for turn in row.get("turns", [])}
    entries = sheet.get("scores", {})
    if set(entries) != expected:
        raise ValueError("Phiếu chấm thiếu hoặc thừa lượt hội thoại")
    completed = []
    for key, entry in entries.items():
        values = entry.get("criteria", {})
        if set(values) != set(RUBRIC):
            raise ValueError(f"Sai tiêu chí: {key}")
        if all(value is None for value in values.values()):
            continue
        if any(type(value) is not int or value not in (0, 1, 2) for value in values.values()):
            raise ValueError(f"Điểm cần đủ 6 tiêu chí, mỗi tiêu chí 0–2: {key}")
        if not entry.get("reason", "").strip():
            raise ValueError(f"Cần giải thích và bằng chứng cho điểm: {key}")
        completed.append(sum(values.values()) / (2 * len(RUBRIC)))
    reviewer = sheet.get("reviewer", {})
    if completed and (reviewer.get("kind") not in ("human", "assistant") or not reviewer.get("name", "").strip()):
        raise ValueError("Cần ghi người chấm và phân biệt người thật với trợ lý")
    return {"judged_turns": len(completed), "total_turns": len(expected),
            "reviewer": reviewer,
            "coverage": rate(len(completed), len(expected)),
            "mean_score": sum(completed) / len(completed) if completed else None}


def score_sheet(report):
    return {"run_id": report["run_id"], "dataset_fingerprint": report["dataset_fingerprint"],
            "reviewer": {"kind": "human", "name": ""},
            "scale": "0=sai/không đạt, 1=một phần, 2=đạt; đọc rubric và bằng chứng, không chấm theo từ khóa",
            "scores": {f"{row['id']}:{turn['index']}": {
                "rubric": row["rubric"], "criteria": dict.fromkeys(RUBRIC), "reason": ""}
                for row in report["conversations"] if row["category"] != "intent"
                for turn in row.get("turns", [])}}
