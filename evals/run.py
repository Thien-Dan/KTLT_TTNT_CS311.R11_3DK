"""Review evaluation PRs from local diffs, then grade the saved results.

    python -m evals.run --all --mode mock --output logs/evals/mock
    python -m evals.run --split dev --mode live --max-cost 2 --output logs/evals/live
    python -m evals.run --case PR01 PR02 --mode live --max-cost 1 --output logs/evals/live
    python -m evals.run --grade logs/evals/live/<run>/results.json

Mock mode only checks the pipeline: its model never reports a bug. Live mode costs API
tokens. Answer keys are opened only after every review has finished.
"""

import argparse
import json
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import litellm
import yaml

from agent.checkpointer import get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
from agent.state import TokenUsage
from agent.workflow import ReviewWorkflow
from evals.cost import Meter, load_prices
from evals.phase3_eval import source_manifest, write_json
from evals.prs.make_pr import (
    BASE_SHA,
    DEFAULT_TARGET,
    PRS,
    TARGET_URL,
    BuiltPR,
    LocalSource,
    build_pr,
    fetch_target,
)
from evals.score import from_product, load_truth, score_cases

SPLITS = Path(__file__).with_name("splits.yaml")
SPLIT_NAMES = ("dev", "holdout", "large")


def mock_engine(_messages: list[dict[str, str]]) -> tuple[str, TokenUsage]:
    return '{"final_answer": {"coverage_status": "full", "issues": []}}', TokenUsage()


def case_ids(prefix: str = "PR") -> list[str]:
    return sorted(path.parent.name for path in PRS.glob(f"{prefix}[0-9]*/change.patch"))


def split_ids(split: str) -> list[str]:
    """Return the PRs in a split. "large" is separate; "dev" is every other PR outside "holdout"."""
    if split == "large":
        return case_ids("LARGE")
    holdout = yaml.safe_load(SPLITS.read_text(encoding="utf-8"))["holdout"]
    return [pr_id for pr_id in case_ids() if (pr_id in holdout) == (split == "holdout")]


def review_pr(pr: BuiltPR, directory: Path, config: AgentConfig, engines: dict | None = None,
              architecture: str = "multi", plan_only: bool = False) -> dict[str, Any]:
    """Review one PR with the product's settings. A crash is recorded as a failed case.

    "single" matches the product with ENABLE_MULTI_AGENT=false.
    """
    config = replace(config, log_dir=str(directory / "traces"), console_log=False)
    source = LocalSource(pr.repo)
    orchestrator = MultiAgentOrchestrator(config=config, db_path=str(directory / "memory.db"),
                                          repo_root=str(pr.repo), llm_engines=engines, github_client=source)
    saver = get_sqlite_checkpointer(str(directory / "checkpoints.db"))
    started = time.perf_counter()
    outcome: dict[str, Any] = {"id": pr.id, "head_sha": pr.head_sha, "status": "failed", "issues": []}
    try:
        # Pass the bound method itself: the workflow looks up should_stage_review on it, so
        # wrapping it would silently turn off the scan pass that the product uses on large PRs.
        # Without an analyzer, the workflow uses its single agent.
        workflow = ReviewWorkflow(analyzer=orchestrator.analyze if architecture == "multi" else None,
                                  llm_engine=engines["single"] if engines and architecture == "single" else None,
                                  config=config, checkpointer=saver, retriever=orchestrator.retriever,
                                  repo_root=str(pr.repo), github_client=source)
        result = workflow.start(
            pr.diff, thread_id=pr.id, require_human_review=False, skip_empty_review=True,
            continue_on_file_error=True,
            pause_signal=(lambda state: state.get('status') == 'planned') if plan_only else None,
            review_source={"github_context": {"owner": "eval", "repo": "target", "head_sha": pr.head_sha}})
        state = workflow.graph.get_state(workflow._config(pr.id)).values
        outcome |= {"status": result.status, "issues": result.issues, "verdict": result.verdict, "error": result.error,
                    "total_files": result.total_files, "completed_files": result.completed_files,
                    "file_coverage": result.file_coverage}
        outcome |= {key: state.get(key) for key in (
            "skipped_files", "ignored_files", "budget_stop", "unsupported_count", "token_usage",
            "model_call_count", "catalog_fingerprint", "impact_plan")}
    except Exception as exc:  # noqa: BLE001 -- a crashed review must stay in the results
        outcome["error"] = type(exc).__name__  # Provider messages may contain request data.
    finally:
        saver.conn.close()
    return outcome | {"elapsed_seconds": round(time.perf_counter() - started, 1)}


def grade(reviews: list[dict[str, Any]], prs: Path = PRS) -> dict[str, Any]:
    """Score the main PR set, then each split on its own. Large PRs only count in their own split."""
    cases = [{
        "id": review["id"],
        "truth": load_truth(prs / review["id"] / "truth.yaml"),
        "findings": [from_product(issue) for issue in review["issues"]],
        "completed": review["status"] == "completed",
    } for review in reviews]
    by_split = {split: score_cases([case for case in cases if case["id"] in split_ids(split)])
                for split in SPLIT_NAMES}
    return score_cases([case for case in cases if case["id"] not in split_ids("large")]) | {"splits": by_split}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    all_ids = case_ids() + split_ids("large")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--all", action="store_true", help="review every PR, including the large ones")
    what.add_argument("--split", choices=SPLIT_NAMES, help="review only one split")
    what.add_argument("--case", nargs="+", choices=all_ids, metavar="ID")
    what.add_argument("--grade", type=Path, metavar="RESULTS",
                      help="grade saved results again, without any model calls")
    parser.add_argument("--mode", choices=("mock", "live"))
    parser.add_argument("--architecture", choices=("multi", "single"), default="multi")
    parser.add_argument('--plan-only', action='store_true', help='stop after impact planning; no unit review or bug score')
    parser.add_argument("--max-cost", type=float, metavar="USD",
                        help="required in live mode; stops before a review that could pass this limit")
    parser.add_argument("--output", type=Path, help="each run gets its own new folder here")
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET, help="bare clone, created if missing")
    args = parser.parse_args()

    if args.grade:
        results = args.grade
    else:
        if not args.mode or not args.output:
            parser.error("--mode and --output are required to run reviews")
        config = AgentConfig()
        if args.plan_only and (args.architecture != 'multi' or not config.impact_planner):
            parser.error('--plan-only requires multi architecture and AGENT_IMPACT_PLANNER=true')
        if args.mode == "live" and config.api_key in ("", "your_deepseek_api_key_here"):
            parser.error("live mode needs DEEPSEEK_API_KEY")
        if args.mode == "live" and args.max_cost is None:
            parser.error("live mode needs --max-cost")
        engines = dict.fromkeys(["single", "scan", *SPECIALIST_CLASSES], mock_engine) if args.mode == "mock" else None
        if engines is not None:
            engines['planner'] = lambda _: ('{"summary":"Mock plumbing only","questions":[]}', TokenUsage())
        # Mock mode makes no provider calls, so it needs no prices.
        prices = load_prices(config.model) if args.mode == "live" else {"input": 0.0, "output": 0.0}
        meter = Meter(litellm.completion, prices)
        target = fetch_target(args.target)
        run = args.output / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        run.mkdir(parents=True)
        results = run / "results.json"
        settings = asdict(config)
        settings.pop("api_key")
        report: dict[str, Any] = {
            'scope': 'plan_only' if args.plan_only else 'review',
            "mode": args.mode, "architecture": args.architecture, "target": TARGET_URL,
            "base_sha": BASE_SHA, "config": settings,
            "source_manifest": source_manifest(), "reviews": []}
        pr_ids = args.case or (split_ids(args.split) if args.split else all_ids)
        for index, pr_id in enumerate(pr_ids):
            reservation = 2 * (config.max_prompt_tokens + min(1600, config.max_completion_tokens)) if args.plan_only else config.max_review_tokens
            if args.mode == "live" and meter.cost() + meter.review_limit(reservation) > args.max_cost:
                report["not_reviewed"] = pr_ids[index:]
                write_json(results, report)
                print(f"Stopped at the cost limit. Not reviewed: {', '.join(pr_ids[index:])}", flush=True)
                break
            pr = build_pr(pr_id, target, run / pr_id / "repo")
            first_call = len(meter.calls)
            with patch.object(litellm, "completion", meter):
                options = {'plan_only': True} if args.plan_only else {}
                review = review_pr(pr, run / pr_id, config, engines, args.architecture, **options)
            report["reviews"].append(review | {"usage": meter.summary(first_call)})
            report["usage"] = meter.summary()
            write_json(results, report)
            print(f"{pr_id}: {review['status']}, up to ${report['usage']['max_cost_usd']:.4f} in total", flush=True)

    data = json.loads(results.read_text(encoding='utf-8'))
    if data.get('scope') == 'plan_only':
        print(json.dumps({'scope': 'plan_only', 'not_reviewed': data.get('not_reviewed', []),
                          'reviews': [{name: review.get(name) for name in ('id', 'status', 'error', 'impact_plan')}
                                      for review in data['reviews']]}, ensure_ascii=False, indent=2))
        print(f'Results: {results}')
        return
    scores = grade(data["reviews"])
    write_json(results.with_name("scores.json"), scores)
    hidden = ("by_category", "per_case", "splits")
    summary = {key: value for key, value in scores.items() if key not in hidden}
    large = scores["splits"]["large"]
    print(json.dumps(summary | {"large": {key: large[key] for key in ("cases", "completed", "overall")}}, indent=2))
    print(f"Results: {results}")


if __name__ == "__main__":
    main()
