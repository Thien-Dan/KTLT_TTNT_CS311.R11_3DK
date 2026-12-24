"""Run C0 / C1 (1-shot OpenAI-compatible APIs) or C2 (Reviewdesk Multi-Agent) on SWR-Bench subset.

Timing policy:
- Transient API timeouts / 429 / 5xx errors are automatically retried with backoff.
- `net_api_seconds` records ONLY the elapsed time of the successful API call(s),
  strictly excluding failed timeout attempts and retry backoff sleep.
- `timeout_retry_seconds` and `timeout_retries` are logged separately for transparency.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from agent.checkpointer import get_sqlite_checkpointer
from agent.coarse_to_fine import run_neuro_symbolic_review
from agent.config import AgentConfig
from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
from agent.state import TokenUsage
from agent.workflow import ReviewWorkflow

SYSTEM_PROMPT = """You are a senior software engineer conducting a Pull Request code review.
Inspect the PR title, description, and unified diff carefully.
Return ONLY a valid JSON object matching this exact schema:
{
  "change_needed": true or false,
  "verdict": "changes_requested" or "approved",
  "summary": "Brief 1-2 sentence summary of the review.",
  "issues": [
    {
      "file_path": "relative/path/to/file.py",
      "line_number": 42,
      "side": "NEW",
      "category": "logic" | "security" | "performance" | "convention" | "test",
      "severity": "critical" | "major" | "minor" | "nit",
      "description": "Concrete explanation of the defect or risk.",
      "suggested_fix": "Actionable fix recommendation."
    }
  ]
}
Rules:
- Only report real, concrete bugs, logic flaws, regressions, security issues, performance bugs, or missing critical edge-case handling introduced by this PR.
- If the PR is clean and safe to merge, return `"change_needed": false`, `"verdict": "approved"`, and `"issues": []`.
- Do NOT invent nitpicks just to fill `issues`. False positives are heavily penalized.
- Output strict JSON only, with no markdown fences or extra commentary."""


def _parse_json_object(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    candidates = [raw, *re.findall(r"```(?:json)?\s*(.*?)```", raw, re.DOTALL)]
    for block in candidates:
        try:
            obj = json.loads(block)
            if isinstance(obj, dict):
                return obj
        except (ValueError, TypeError):
            continue
    return None


def _call_chat_completion(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    temperature: float = 0.2,
    max_tokens: int = 2048,
    timeout_seconds: float = 180.0,
    max_retries: int = 4,
    disable_thinking: bool = True,
) -> dict[str, Any]:
    """Low-level OpenAI-compatible chat completion with timeout-excluding timing."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    if disable_thinking and "deepseek" in model.lower():
        payload["thinking"] = {"type": "disabled"}

    url = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    timeout_retries = 0
    timeout_retry_seconds = 0.0
    last_error = ""

    for attempt in range(1, max_retries + 1):
        started = time.perf_counter()
        try:
            resp = httpx.post(url, headers=headers, json=payload, timeout=timeout_seconds)
            elapsed = time.perf_counter() - started
            if resp.status_code in {408, 429, 500, 502, 503, 504}:
                timeout_retries += 1
                timeout_retry_seconds += elapsed
                last_error = f"HTTP {resp.status_code}"
                backoff = min(2.0 ** attempt, 16.0)
                timeout_retry_seconds += backoff
                time.sleep(backoff)
                continue
            resp.raise_for_status()
            data = resp.json()
            choices = data.get("choices") or []
            content = (choices[0].get("message", {}).get("content") or "") if choices else ""
            usage = data.get("usage") or {}
            prompt_tokens = int(usage.get("prompt_tokens") or 0)
            completion_tokens = int(usage.get("completion_tokens") or 0)
            return {
                "ok": True,
                "content": content,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "net_api_seconds": elapsed,
                "timeout_retry_seconds": timeout_retry_seconds,
                "timeout_retries": timeout_retries,
                "finish_reason": choices[0].get("finish_reason") if choices else None,
                "error": None,
            }
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            elapsed = time.perf_counter() - started
            timeout_retries += 1
            timeout_retry_seconds += elapsed
            last_error = type(exc).__name__
            if attempt < max_retries:
                backoff = min(2.0 ** attempt, 16.0)
                timeout_retry_seconds += backoff
                time.sleep(backoff)
                continue
        except httpx.HTTPError as exc:
            elapsed = time.perf_counter() - started
            return {
                "ok": False,
                "content": "",
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "net_api_seconds": 0.0,
                "timeout_retry_seconds": timeout_retry_seconds + elapsed,
                "timeout_retries": timeout_retries,
                "finish_reason": None,
                "error": f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__,
            }

    return {
        "ok": False,
        "content": "",
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "net_api_seconds": 0.0,
        "timeout_retry_seconds": timeout_retry_seconds,
        "timeout_retries": timeout_retries,
        "finish_reason": None,
        "error": f"exhausted_retries:{last_error}",
    }


def run_neuro_symbolic_pr(
    *,
    base_url: str,
    api_key: str,
    model: str,
    pr: dict[str, Any],
    temperature: float = 0.2,
    max_tokens: int = 2048,
    timeout_seconds: float = 180.0,
    max_retries: int = 4,
) -> dict[str, Any]:
    """Run C2-v5 (Neuro-Symbolic Coarse-to-Fine + Skeptic Critic) with timeout-excluding timing."""
    stats = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "net_api_seconds": 0.0,
        "timeout_retry_seconds": 0.0,
        "timeout_retries": 0,
        "model_calls": 0,
    }

    def boxai_fn(messages: list[dict[str, str]]) -> tuple[str, TokenUsage]:
        res = _call_chat_completion(
            base_url=base_url,
            api_key=api_key,
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            disable_thinking=True,
        )
        stats["prompt_tokens"] += res["prompt_tokens"]
        stats["completion_tokens"] += res["completion_tokens"]
        stats["net_api_seconds"] += res["net_api_seconds"]
        stats["timeout_retry_seconds"] += res["timeout_retry_seconds"]
        stats["timeout_retries"] += res["timeout_retries"]
        stats["model_calls"] += 1
        if not res["ok"]:
            raise RuntimeError(f"API call failed: {res['error']}")
        return res["content"], TokenUsage(
            prompt_tokens=res["prompt_tokens"],
            completion_tokens=res["completion_tokens"],
        )

    try:
        out = run_neuro_symbolic_review(
            pr_title=pr.get("pr_title", ""),
            pr_statement=pr.get("pr_statement", ""),
            repo=pr.get("repo", ""),
            diff_text=pr["diff"],
            llm_fn=boxai_fn,
        )
        parsed = {
            "change_needed": out["change_needed"],
            "verdict": out["verdict"],
            "summary": out["summary"],
            "issues": out["issues"],
        }
        return {
            "status": out["status"],
            "error": out["error"],
            "parsed": parsed,
            "symbolic_signal_count": len(out.get("symbolic_signals") or []),
            "hypotheses_count": out.get("hypotheses_count", 0),
            "prompt_tokens": stats["prompt_tokens"],
            "completion_tokens": stats["completion_tokens"],
            "total_tokens": stats["prompt_tokens"] + stats["completion_tokens"],
            "model_calls": stats["model_calls"],
            "net_api_seconds": round(stats["net_api_seconds"], 3),
            "timeout_retry_seconds": round(stats["timeout_retry_seconds"], 3),
            "timeout_retries": stats["timeout_retries"],
            "finish_reason": out["status"],
        }
    except Exception as exc:
        return {
            "status": "failed",
            "error": type(exc).__name__,
            "parsed": None,
            "prompt_tokens": stats["prompt_tokens"],
            "completion_tokens": stats["completion_tokens"],
            "total_tokens": stats["prompt_tokens"] + stats["completion_tokens"],
            "model_calls": stats["model_calls"],
            "net_api_seconds": 0.0,
            "timeout_retry_seconds": round(stats["timeout_retry_seconds"], 3),
            "timeout_retries": stats["timeout_retries"],
            "finish_reason": None,
        }


def run_reviewdesk_pr(
    *,
    base_url: str,
    api_key: str,
    model: str,
    pr: dict[str, Any],
    work_dir: Path,
    temperature: float = 0.2,
    max_tokens: int = 4096,
    timeout_seconds: float = 180.0,
    max_retries: int = 4,
    adaptive_routing: bool = False,
    targeted_thinking: bool = False,
) -> dict[str, Any]:
    """Run Reviewdesk Multi-Agent (C2) on one SWR-Bench PR with timeout-excluding timing."""
    work_dir.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    stats = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "net_api_seconds": 0.0,
        "timeout_retry_seconds": 0.0,
        "timeout_retries": 0,
        "model_calls": 0,
    }

    def make_engine(disable_thinking: bool):
        def boxai_engine(messages: list[dict[str, str]]) -> tuple[str, TokenUsage]:
            res = _call_chat_completion(
                base_url=base_url,
                api_key=api_key,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
                disable_thinking=disable_thinking,
            )
            with lock:
                stats["prompt_tokens"] += res["prompt_tokens"]
                stats["completion_tokens"] += res["completion_tokens"]
                stats["net_api_seconds"] += res["net_api_seconds"]
                stats["timeout_retry_seconds"] += res["timeout_retry_seconds"]
                stats["timeout_retries"] += res["timeout_retries"]
                stats["model_calls"] += 1
            if not res["ok"]:
                raise RuntimeError(f"API call failed: {res['error']}")
            return res["content"], TokenUsage(
                prompt_tokens=res["prompt_tokens"],
                completion_tokens=res["completion_tokens"],
            )
        return boxai_engine

    fast_engine = make_engine(disable_thinking=True)
    thinking_engine = make_engine(disable_thinking=False) if targeted_thinking else fast_engine
    engines = {
        role: (thinking_engine if role in {"perf", "security"} else fast_engine)
        for role in ("single", "scan", *SPECIALIST_CLASSES)
    }
    config = AgentConfig(
        api_key=api_key,
        base_url=base_url,
        model=model,
        thinking="disabled",
        adaptive_routing=adaptive_routing,
        temperature=temperature,
        max_completion_tokens=max_tokens,
        timeout_seconds=int(timeout_seconds),
        log_dir=str(work_dir / "traces"),
        console_log=False,
    )
    orchestrator = MultiAgentOrchestrator(
        config=config,
        db_path=str(work_dir / "memory.db"),
        repo_root=str(work_dir),
        llm_engines=engines,
    )
    saver = get_sqlite_checkpointer(str(work_dir / "checkpoints.db"))
    task_desc = (
        f"Review Pull Request on {pr['repo']}: {pr['pr_title']}\n"
        f"{(pr.get('pr_statement') or '')[:1500]}"
    )
    wall_start = time.perf_counter()
    try:
        workflow = ReviewWorkflow(
            analyzer=orchestrator.analyze,
            config=config,
            checkpointer=saver,
            retriever=orchestrator.retriever,
            repo_root=str(work_dir),
        )
        result = workflow.start(
            pr["diff"],
            thread_id=re.sub(r"[^A-Za-z0-9_.-]+", "_", pr["instance_id"])[:64],
            require_human_review=False,
            skip_empty_review=True,
            continue_on_file_error=True,
            task_description=task_desc,
        )
        wall_elapsed = time.perf_counter() - wall_start
        issues = result.issues or []
        change_needed = result.verdict in {"changes_requested"} or len(issues) > 0
        parsed = {
            "change_needed": change_needed,
            "verdict": result.verdict or ("changes_requested" if issues else "approved"),
            "summary": getattr(result, "summary", None) or (result.report or "")[:400],
            "issues": issues,
        }
        # Net wall time = total wall time minus excluded timeout/retry time (floor at 0).
        net_wall = max(0.0, wall_elapsed - stats["timeout_retry_seconds"])
        return {
            "status": "completed" if result.status in {"completed", "incomplete"} else "failed",
            "workflow_status": result.status,
            "error": result.error,
            "parsed": parsed,
            "prompt_tokens": stats["prompt_tokens"],
            "completion_tokens": stats["completion_tokens"],
            "total_tokens": stats["prompt_tokens"] + stats["completion_tokens"],
            "model_calls": stats["model_calls"],
            "net_api_seconds": round(net_wall, 3),
            "sum_specialist_api_seconds": round(stats["net_api_seconds"], 3),
            "timeout_retry_seconds": round(stats["timeout_retry_seconds"], 3),
            "timeout_retries": stats["timeout_retries"],
            "finish_reason": result.status,
        }
    except Exception as exc:
        return {
            "status": "failed",
            "workflow_status": "failed",
            "error": type(exc).__name__,
            "parsed": None,
            "prompt_tokens": stats["prompt_tokens"],
            "completion_tokens": stats["completion_tokens"],
            "total_tokens": stats["prompt_tokens"] + stats["completion_tokens"],
            "model_calls": stats["model_calls"],
            "net_api_seconds": 0.0,
            "sum_specialist_api_seconds": round(stats["net_api_seconds"], 3),
            "timeout_retry_seconds": round(stats["timeout_retry_seconds"], 3),
            "timeout_retries": stats["timeout_retries"],
            "finish_reason": None,
        }
    finally:
        saver.conn.close()


def call_oneshot_api(
    *,
    base_url: str,
    api_key: str,
    model: str,
    pr: dict[str, Any],
    temperature: float = 0.2,
    max_tokens: int = 2048,
    timeout_seconds: float = 180.0,
    max_retries: int = 4,
    disable_thinking: bool = True,
) -> dict[str, Any]:
    """Call an OpenAI-compatible chat completions endpoint with timeout-excluding timing."""
    user_content = (
        f"Repository: {pr['repo']}\n"
        f"PR Title: {pr['pr_title']}\n"
        f"PR Description:\n{pr.get('pr_statement') or '(none)'}\n\n"
        f"Unified Diff:\n{pr['diff']}"
    )
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    if disable_thinking and "deepseek" in model.lower():
        payload["thinking"] = {"type": "disabled"}

    url = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    timeout_retries = 0
    timeout_retry_seconds = 0.0
    last_error = ""

    for attempt in range(1, max_retries + 1):
        started = time.perf_counter()
        try:
            resp = httpx.post(url, headers=headers, json=payload, timeout=timeout_seconds)
            elapsed = time.perf_counter() - started
            if resp.status_code in {408, 429, 500, 502, 503, 504}:
                timeout_retries += 1
                timeout_retry_seconds += elapsed
                last_error = f"HTTP {resp.status_code}"
                backoff = min(2.0 ** attempt, 16.0)
                timeout_retry_seconds += backoff
                time.sleep(backoff)
                continue
            resp.raise_for_status()
            data = resp.json()
            choices = data.get("choices") or []
            content = (choices[0].get("message", {}).get("content") or "") if choices else ""
            usage = data.get("usage") or {}
            prompt_tokens = int(usage.get("prompt_tokens") or 0)
            completion_tokens = int(usage.get("completion_tokens") or 0)
            parsed = _parse_json_object(content)
            return {
                "status": "completed" if parsed is not None else "parse_error",
                "error": None if parsed is not None else "invalid_json_output",
                "parsed": parsed,
                "raw_content": content,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
                "net_api_seconds": round(elapsed, 3),
                "timeout_retry_seconds": round(timeout_retry_seconds, 3),
                "timeout_retries": timeout_retries,
                "finish_reason": choices[0].get("finish_reason") if choices else None,
            }
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            elapsed = time.perf_counter() - started
            timeout_retries += 1
            timeout_retry_seconds += elapsed
            last_error = type(exc).__name__
            if attempt < max_retries:
                backoff = min(2.0 ** attempt, 16.0)
                timeout_retry_seconds += backoff
                time.sleep(backoff)
                continue
        except httpx.HTTPError as exc:
            elapsed = time.perf_counter() - started
            return {
                "status": "failed",
                "error": f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__,
                "parsed": None,
                "raw_content": "",
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "net_api_seconds": 0.0,
                "timeout_retry_seconds": round(timeout_retry_seconds + elapsed, 3),
                "timeout_retries": timeout_retries,
                "finish_reason": None,
            }

    return {
        "status": "failed",
        "error": f"exhausted_retries:{last_error}",
        "parsed": None,
        "raw_content": "",
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "net_api_seconds": 0.0,
        "timeout_retry_seconds": round(timeout_retry_seconds, 3),
        "timeout_retries": timeout_retries,
        "finish_reason": None,
    }


def pr_level_metrics(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute deterministic PR-level metrics against SWR-Bench `change_introduced`."""
    tp = fp = tn = fn = 0
    clean_findings = []
    clean_major = []
    net_times = []
    total_prompt = total_completion = 0
    completed = 0
    total_retries = 0
    total_timeout_s = 0.0

    for item in cases:
        total_prompt += item.get("prompt_tokens", 0)
        total_completion += item.get("completion_tokens", 0)
        total_retries += item.get("timeout_retries", 0)
        total_timeout_s += item.get("timeout_retry_seconds", 0.0)
        if item["status"] == "completed" and isinstance(item.get("parsed"), dict):
            completed += 1
            net_times.append(item["net_api_seconds"])
            parsed = item["parsed"]
            issues = parsed.get("issues") if isinstance(parsed.get("issues"), list) else []
            pred_change = bool(parsed.get("change_needed")) or parsed.get("verdict") == "changes_requested" or len(issues) > 0
            truth_change = bool(item["change_introduced"])
            if truth_change and pred_change:
                tp += 1
            elif truth_change and not pred_change:
                fn += 1
            elif not truth_change and pred_change:
                fp += 1
            else:
                tn += 1
            if not truth_change:
                clean_findings.append(len(issues))
                clean_major.append(sum(1 for i in issues if str(i.get("severity", "")).lower() in {"critical", "major"}))
        else:
            if item["change_introduced"]:
                fn += 1

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    accuracy = (tp + tn) / len(cases) if cases else 0.0
    clean_pass = sum(1 for x in clean_major if x == 0) / len(clean_major) if clean_major else 0.0

    return {
        "total_prs": len(cases),
        "completed_prs": completed,
        "completion_rate": round(completed / len(cases), 4) if cases else 0.0,
        "pr_level": {
            "tp": tp, "fp": fp, "tn": tn, "fn": fn,
            "accuracy": round(accuracy, 4),
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
        },
        "clean_prs": {
            "evaluated": len(clean_findings),
            "clean_pass_rate": round(clean_pass, 4),
            "mean_findings": round(sum(clean_findings) / len(clean_findings), 3) if clean_findings else 0.0,
            "mean_major_or_critical": round(sum(clean_major) / len(clean_major), 3) if clean_major else 0.0,
        },
        "tokens": {
            "prompt": total_prompt,
            "completion": total_completion,
            "total": total_prompt + total_completion,
            "avg_per_pr": round((total_prompt + total_completion) / len(cases), 1) if cases else 0.0,
        },
        "timing": {
            "median_net_api_seconds": round(statistics.median(net_times), 3) if net_times else 0.0,
            "mean_net_api_seconds": round(statistics.mean(net_times), 3) if net_times else 0.0,
            "total_net_api_seconds": round(sum(net_times), 3),
            "excluded_timeout_retries": total_retries,
            "excluded_timeout_retry_seconds": round(total_timeout_s, 3),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subset", type=Path, required=True, help="Path to stratified subset JSONL")
    parser.add_argument("--config-name", default="C0", help="Label for this run (e.g. C0, C1, C2)")
    parser.add_argument("--mode", choices=("oneshot", "reviewdesk", "neuro_symbolic"), default="oneshot")
    parser.add_argument("--model", required=True, help="Model ID (e.g. deepseek-v4.1-flash)")
    parser.add_argument("--base-url", default="https://you-box.com/v1")
    parser.add_argument("--api-key-env", default="BOXAI_API_KEY", help="Env var holding the API key")
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument("--max-tokens", type=int, default=2048)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--max-retries", type=int, default=4)
    parser.add_argument("--adaptive-routing", action="store_true", help="Enable Adaptive Specialist Routing + diff-only tool pruning")
    parser.add_argument("--targeted-thinking", action="store_true", help="Enable native thinking on perf/security specialists")
    parser.add_argument("--limit", type=int, default=0, help="Optional limit on number of PRs")
    parser.add_argument("--output", type=Path, required=True, help="Output directory")
    args = parser.parse_args()

    api_key = os.getenv(args.api_key_env, "").strip()
    if not api_key:
        raise SystemExit(f"Missing API key in environment variable {args.api_key_env}")

    prs = [json.loads(line) for line in args.subset.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.limit > 0:
        prs = prs[:args.limit]

    args.output.mkdir(parents=True, exist_ok=True)
    out_file = args.output / "results.json"

    cases: list[dict[str, Any]] = []
    for idx, pr in enumerate(prs, 1):
        print(f"[{args.config_name}] {idx}/{len(prs)} {pr['instance_id']} ({pr['diff_lines']} lines, buggy={pr['change_introduced']})", flush=True)
        if args.mode == "neuro_symbolic":
            res = run_neuro_symbolic_pr(
                base_url=args.base_url,
                api_key=api_key,
                model=args.model,
                pr=pr,
                temperature=args.temperature,
                max_tokens=max(args.max_tokens, 2048),
                timeout_seconds=args.timeout,
                max_retries=args.max_retries,
            )
        elif args.mode == "reviewdesk":
            res = run_reviewdesk_pr(
                base_url=args.base_url,
                api_key=api_key,
                model=args.model,
                pr=pr,
                work_dir=args.output / "runs" / pr["instance_id"],
                temperature=args.temperature,
                max_tokens=max(args.max_tokens, 4096),
                timeout_seconds=args.timeout,
                max_retries=args.max_retries,
                adaptive_routing=args.adaptive_routing,
                targeted_thinking=args.targeted_thinking,
            )
        else:
            res = call_oneshot_api(
                base_url=args.base_url,
                api_key=api_key,
                model=args.model,
                pr=pr,
                temperature=args.temperature,
                max_tokens=args.max_tokens,
                timeout_seconds=args.timeout,
                max_retries=args.max_retries,
            )
        record = {
            "instance_id": pr["instance_id"],
            "repo": pr["repo"],
            "change_introduced": pr["change_introduced"],
            "ground_truth_count": len(pr.get("changes") or []),
            "diff_lines": pr["diff_lines"],
            **res,
        }
        cases.append(record)
        issues_n = len((res.get("parsed") or {}).get("issues") or []) if isinstance(res.get("parsed"), dict) else 0
        print(
            f"   -> status={res['status']} issues={issues_n} tokens={res['total_tokens']} "
            f"net={res['net_api_seconds']}s retries={res['timeout_retries']} (excluded {res['timeout_retry_seconds']}s)",
            flush=True,
        )
        report = {
            "config_name": args.config_name,
            "model": args.model,
            "base_url": args.base_url,
            "subset": str(args.subset),
            "timestamp": datetime.now(UTC).isoformat(),
            "summary": pr_level_metrics(cases),
            "cases": cases,
        }
        out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("\n=== SUMMARY ===")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
