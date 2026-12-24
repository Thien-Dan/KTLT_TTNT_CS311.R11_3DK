"""Build a deterministic, stratified subset of SWR-Bench PRs with valid unified diffs.

    python -m evals.swr_subset --input logs/swr_bench/swr_datasets_d5c5.jsonl --output logs/swr_bench/subset_20.jsonl --size 20 --seed 42
"""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from agent.diff import parse_diff


def build_unified_diff(row: dict[str, Any]) -> str:
    """Reconstruct a standard `diff --git` patch from SWR-Bench `pr_commits`."""
    commits = row.get("pr_commits") or []
    # Use the first PR commit that carries file diffs (initial PR state before review fixes),
    # or concatenate all PR commits if each touches distinct files.
    seen_files: dict[str, list[str]] = {}
    for commit in commits:
        for entry in commit.get("diff") or []:
            file_path = (entry.get("file") or "").strip()
            patch = entry.get("patch") or ""
            if not file_path or not patch.strip():
                continue
            if file_path not in seen_files:
                seen_files[file_path] = []
            # Keep only the first commit's patch per file to avoid conflicting hunks
            # across sequential commits in the same PR.
            if not seen_files[file_path]:
                seen_files[file_path].append(patch.rstrip("\n"))
    chunks: list[str] = []
    for file_path, patches in seen_files.items():
        body = "\n".join(patches)
        chunks.append(
            f"diff --git a/{file_path} b/{file_path}\n"
            f"--- a/{file_path}\n"
            f"+++ b/{file_path}\n"
            f"{body}\n"
        )
    return "".join(chunks)


def is_eligible(row: dict[str, Any], diff_text: str, *, max_lines: int = 450, max_files: int = 6) -> tuple[bool, int, int]:
    if not diff_text or len(diff_text) > 35_000:
        return False, 0, 0
    lines = diff_text.splitlines()
    if not (15 <= len(lines) <= max_lines):
        return False, len(lines), 0
    try:
        parsed = parse_diff(diff_text)
    except Exception:
        return False, len(lines), 0
    py_files = [f for f in parsed if f.path.endswith(".py")]
    if not py_files or len(parsed) > max_files:
        return False, len(lines), len(parsed)
    return True, len(lines), len(parsed)


def sample_stratified(
    rows: list[dict[str, Any]],
    *,
    size: int = 20,
    buggy_ratio: float = 0.7,
    seed: int = 42,
    max_lines: int = 450,
    max_files: int = 6,
) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    buggy_by_repo: dict[str, list[dict[str, Any]]] = defaultdict(list)
    clean_by_repo: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for row in rows:
        diff_text = build_unified_diff(row)
        ok, line_count, file_count = is_eligible(row, diff_text, max_lines=max_lines, max_files=max_files)
        if not ok:
            continue
        item = {
            "instance_id": row["instance_id"],
            "repo": row["repo"],
            "base_commit": row.get("base_commit", ""),
            "pr_title": row.get("pr_title", ""),
            "pr_statement": (row.get("pr_statement") or "")[:3000],
            "change_introduced": bool(row.get("change_introduced")),
            "changes": row.get("changes") or [],
            "diff": diff_text,
            "diff_lines": line_count,
            "file_count": file_count,
        }
        if item["change_introduced"] and item["changes"]:
            buggy_by_repo[item["repo"]].append(item)
        elif not item["change_introduced"]:
            clean_by_repo[item["repo"]].append(item)

    def round_robin_pick(buckets: dict[str, list[dict[str, Any]]], target: int) -> list[dict[str, Any]]:
        repos = sorted(buckets.keys())
        for r in repos:
            rng.shuffle(buckets[r])
        picked: list[dict[str, Any]] = []
        while len(picked) < target:
            progressed = False
            for r in repos:
                if buckets[r] and len(picked) < target:
                    picked.append(buckets[r].pop())
                    progressed = True
            if not progressed:
                break
        return picked

    target_buggy = round(size * buggy_ratio)
    target_clean = size - target_buggy
    selected = round_robin_pick(buggy_by_repo, target_buggy) + round_robin_pick(clean_by_repo, target_clean)
    rng.shuffle(selected)
    return selected


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Path to swr_datasets_d5c5.jsonl")
    parser.add_argument("--output", type=Path, required=True, help="Path to write stratified subset JSONL")
    parser.add_argument("--size", type=int, default=20)
    parser.add_argument("--buggy-ratio", type=float, default=0.7)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-lines", type=int, default=450)
    parser.add_argument("--max-files", type=int, default=6)
    args = parser.parse_args()

    raw_rows = [json.loads(line) for line in args.input.read_text(encoding="utf-8").splitlines() if line.strip()]
    subset = sample_stratified(
        raw_rows,
        size=args.size,
        buggy_ratio=args.buggy_ratio,
        seed=args.seed,
        max_lines=args.max_lines,
        max_files=args.max_files,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in subset) + "\n",
        encoding="utf-8",
    )
    buggy = sum(1 for x in subset if x["change_introduced"])
    clean = len(subset) - buggy
    repos = sorted({x["repo"] for x in subset})
    print(json.dumps({
        "output": str(args.output),
        "total": len(subset),
        "buggy": buggy,
        "clean": clean,
        "repos_count": len(repos),
        "repos": repos,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
