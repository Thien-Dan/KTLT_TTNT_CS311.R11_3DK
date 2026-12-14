"""Quick CLI demonstration; no GitHub writes and no real input code execution."""

import argparse
import json
from pathlib import Path

from rich.console import Console
from rich.table import Table

from evals.phase3_cases import ROOT
from evals.phase3_eval import main as evaluate


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("1", "2", "3", "4", "5"), default="1")
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--output", type=Path, default=ROOT / "logs" / "phase3_eval" / "demo")
    args = parser.parse_args(argv)
    evaluate(["--mode", args.mode, "--suite", "review", "--case", f"uc0{args.case}",
              "--output", str(args.output)])
    result = max(args.output.glob("*/results.json"), key=lambda p: p.stat().st_mtime_ns)
    data = json.loads(result.read_text(encoding="utf-8"))
    table = Table(title=f"Module 6 — {args.mode} — UC{args.case}")
    for heading in ("Kiến trúc", "Trạng thái", "Đúng / Dư / Thiếu", "Trích dẫn đúng", "Thời gian (ms)"):
        table.add_column(heading)
    for row in data["reviews"]:
        score = row["scores"]
        table.add_row(row["architecture"], row["status"],
            f"{score['true_positive']} / {score['false_positive']} / {score['false_negative']}",
            f"{score['citations_supported']}/{score['citations_returned']}", f"{row['elapsed_ms']:.0f}")
    console = Console()
    console.print(table)
    if args.mode == "offline":
        console.print("Phản hồi giả lập: chỉ kiểm tra hạ tầng, không phải điểm chất lượng mô hình.")
    console.print(f"Kết quả chi tiết: {result}")


if __name__ == "__main__":
    main()
