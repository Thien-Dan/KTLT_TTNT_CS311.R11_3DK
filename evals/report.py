"""Combine repeated runs into one Markdown report.

    python -m evals.report logs/evals/baseline/*/results.json --output docs/<new file>.md

Every run is graded again with the current answer keys. Runs that differ in code, settings
or PRs are refused, and runs that did not review every PR are listed but not averaged.
Per-bug details leave out the held-out PRs, so they stay unseen while the agent changes.
"""

import argparse
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from statistics import mean
from typing import Any

from evals.prs.make_pr import PRS
from evals.run import case_ids, grade, split_ids

ARCHITECTURES = ("multi", "single")
SAME_SETTINGS = ("mode", "target", "base_sha", "config", "source_manifest")
DETECTION = {"precision": "Precision", "recall": "Recall", "f1": "F1"}


def check_comparable(runs: list[dict[str, Any]]) -> None:
    for run in runs[1:]:
        for key in SAME_SETTINGS:
            if run[key] != runs[0][key]:
                raise ValueError(f"Runs cannot be combined: {key} differs")
    heads: dict[str, str] = {}
    for review in (review for run in runs for review in run["reviews"]):
        if heads.setdefault(review["id"], review["head_sha"]) != review["head_sha"]:
            raise ValueError(f"Runs cannot be combined: {review['id']} differs")


def spread(values: list[float | None], style: Callable[[float], str]) -> str:
    """Return "mean (min–max)". Runs without a value are left out, and the number used is shown."""
    known = [value for value in values if value is not None]
    if not known:
        return "–"
    text = f"{style(mean(known))} ({style(min(known))}–{style(max(known))})"
    return text if len(known) == len(values) else f"{text}, {len(known)}/{len(values)} lần có số liệu"


def percent(value: float) -> str:
    return f"{value:.1%}"


def number(value: float) -> str:
    return f"{value:.2f}"


def table(header: list[str], rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(row) + " |" for row in (header, ["---"] * len(header), *rows)] + [""]


def render(runs: list[dict[str, Any]]) -> str:
    """Render runs, which are results.json contents with a "name" added."""
    if any(run.get('scope') == 'plan_only' for run in runs):
        raise ValueError('Kết quả plan_only không phải benchmark phát hiện lỗi review.')
    check_comparable(runs)
    expected = set(case_ids() + split_ids("large"))
    complete = [run for run in runs if {review["id"] for review in run["reviews"]} == expected]
    scores = {run["name"]: grade(run["reviews"]) for run in complete}
    groups = {name: [run for run in complete if run["architecture"] == name] for name in ARCHITECTURES}

    def across(group: list[dict[str, Any]], style: Callable[[float], str],
               pick: Callable[[dict[str, Any]], float | None]) -> str:
        return spread([pick(scores[run["name"]]) for run in group], style)

    config = runs[0]["config"]
    keys = hashlib.sha256(b"".join(
        (PRS / pr_id / "truth.yaml").read_bytes().replace(b"\r\n", b"\n") for pr_id in sorted(expected))).hexdigest()
    served = sorted({model for run in runs for model in run["usage"]["served_models"]})
    lines = [
        (f"- Chế độ: `{runs[0]['mode']}`. Model: `{config['model']}`, API trả về: "
        f"{', '.join(f'`{model}`' for model in served) or 'không có'}."),
        f"- Suy luận: `{config['thinking']}`. Temperature: {config['temperature']}.",
        f"- Repo mục tiêu: {runs[0]['target']} ở commit `{runs[0]['base_sha']}`.",
        f"- SHA-256 của mã nguồn agent: `{runs[0]['source_manifest']['sha256']}`.",
        f"- SHA-256 của đáp án: `{keys}`.",
        "- Mỗi ô ghi trung bình (thấp nhất–cao nhất) của các lần chạy đủ PR.",
        "", "## Các lần chạy", "",
    ]
    lines += table(
        ["Lần chạy", "Kiến trúc", "PR đã chạy", "PR hoàn tất", "Lượt gọi", "Gọi lỗi", "Bị cắt", "Chi phí tối đa (USD)"],
        [[run["name"], run["architecture"], f"{len(run['reviews'])}/{len(expected)}"
          + ("" if run in complete else " (**không tính trung bình**)"),
          str(sum(review["status"] == "completed" for review in run["reviews"])),
          *(str(run["usage"][key]) for key in ("calls", "failed_calls", "truncated_calls")),
          f"{run['usage']['max_cost_usd']:.4f}"] for run in runs])

    sections = {"20 PR": None, "Tập phát triển": "dev", "Tập giữ lại": "holdout", "PR lớn": "large"}
    for title, split in sections.items():
        def part(score: dict[str, Any], split: str | None = split) -> dict[str, Any]:
            return score["splits"][split] if split else score

        rows = [[label, *(across(groups[name], percent, lambda s, key=key: part(s)["overall"][key])
                          for name in ARCHITECTURES)] for key, label in DETECTION.items()]
        for label, key in (("Tỉ lệ báo sai", "false_alarm_rate"), ("Đúng dòng", "line_accuracy")):
            rows.append([label, *(across(groups[name], percent, lambda s, key=key: part(s)[key])
                                  for name in ARCHITECTURES)])
        rows.append(["Tỉ lệ suggestion hợp lệ", *(across(groups[name], percent, lambda s: part(s)["suggestions"]["apply_rate"])
                                                   for name in ARCHITECTURES)])
        if split == "large":
            rows.append(["Chênh lệch Recall so với 20 PR", *(across(
                groups[name], lambda v: f"{v:+.1%}",
                lambda s: (s["splits"]["large"]["overall"]["recall"] - s["overall"]["recall"]
                           if s["splits"]["large"]["overall"]["recall"] is not None and s["overall"]["recall"] is not None else None),
            ) for name in ARCHITECTURES)])
        rows.append(["PR hoàn tất", *(across(groups[name], number, lambda s: part(s)["completed"])
                                      for name in ARCHITECTURES)])
        if split != "large":
            for label, key in (("PR sạch hoàn tất", "completed"), ("Finding mỗi PR sạch", "mean_findings"),
                               ("Finding major trở lên mỗi PR sạch", "mean_major_or_critical")):
                rows.append([label, *(across(groups[name], number, lambda s, key=key: part(s)["clean"][key])
                                      for name in ARCHITECTURES)])
        lines += [f"## {title}", "", *table(["Chỉ số", *ARCHITECTURES], rows)]

    lines += ["## Theo loại lỗi (20 PR)", "", *table(
        ["Loại", *(f"{label} {name}" for name in ARCHITECTURES for label in DETECTION.values())],
        [[category, *(across(groups[name], percent, lambda s, key=key, category=category:
                             s["by_category"][category][key]) for name in ARCHITECTURES for key in DETECTION)]
         for category in ("logic", "security", "performance", "convention", "test")])]

    def per_pr(group: list[dict[str, Any]], style: Callable[[float], str],
               pick: Callable[[dict[str, Any]], float]) -> str:
        return spread([mean(pick(review) for review in run["reviews"]) for run in group], style)

    usage_rows = [[label, *(per_pr(groups[name], number, lambda r, key=key: r["usage"][key])
                            for name in ARCHITECTURES)]
                  for label, key in (("Lượt gọi", "calls"), ("Token đầu vào", "prompt_tokens"),
                                     ("Trong đó đọc từ cache", "cached_tokens"), ("Token đầu ra", "completion_tokens"),
                                     ("Token suy luận", "reasoning_tokens"))]
    usage_rows.append(["Chi phí tối đa (USD)", *(per_pr(groups[name], lambda v: f"{v:.4f}",
                       lambda r: r["usage"]["max_cost_usd"]) for name in ARCHITECTURES)])
    usage_rows.append(["Thời gian (giây)", *(per_pr(groups[name], number, lambda r: r["elapsed_seconds"])
                                             for name in ARCHITECTURES)])
    lines += ["## Trung bình mỗi PR (22 PR)", "", *table(["Chỉ số", *ARCHITECTURES], usage_rows)]

    lines += ["## Số lần tìm thấy từng lỗi", "", "Không liệt kê các PR thuộc tập giữ lại.", ""]
    visible = sorted(split_ids("dev")) + split_ids("large")

    def found(name: str, pr_id: str, bug: str) -> str:
        rows = [row for run in groups[name] for row in
                (*scores[run["name"]]["per_case"], *scores[run["name"]]["splits"]["large"]["per_case"])
                if row["id"] == pr_id]
        return f"{sum(bug not in row['missed'] for row in rows)}/{len(rows)}"

    def done(name: str, pr_id: str) -> str:
        reviews = [review for run in groups[name] for review in run["reviews"] if review["id"] == pr_id]
        return f"{sum(review['status'] == 'completed' for review in reviews)}/{len(reviews)}"

    # With no findings, every bug is missed, which lists all the bugs.
    empty = grade([{"id": pr_id, "issues": [], "status": "completed"} for pr_id in visible])
    bugs = {row["id"]: row["missed"] for row in (*empty["per_case"], *empty["splits"]["large"]["per_case"])}
    lines += table(
        ["PR", "Lỗi", *(f"Tìm thấy ({name})" for name in ARCHITECTURES),
         *(f"Hoàn tất ({name})" for name in ARCHITECTURES)],
        [[pr_id, bug or "PR sạch", *(found(name, pr_id, bug) if bug else "–" for name in ARCHITECTURES),
          *(done(name, pr_id) for name in ARCHITECTURES)]
         for pr_id in visible for bug in (bugs[pr_id] or [""])])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("results", nargs="+", type=Path)
    parser.add_argument("--title", default="Kết quả đánh giá")
    parser.add_argument("--output", type=Path, required=True, help="a new file; existing files are never overwritten")
    args = parser.parse_args()
    runs = [json.loads(path.read_text(encoding="utf-8")) | {"name": path.parent.name} for path in sorted(args.results)]
    if len({run["name"] for run in runs}) != len(runs):
        parser.error("each results.json must be in a folder with a different name")
    text = f"# {args.title}\n\n{render(runs)}"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8", newline="\n") as file:
        file.write(text)
    print(f"Report: {args.output}")


if __name__ == "__main__":
    main()
