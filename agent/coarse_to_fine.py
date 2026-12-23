"""Neuro-Symbolic Coarse-to-Fine Multi-Agent Code Review Orchestrator (C2-v5).

Architecture:
1. Symbolic Layer (0 tokens): `extract_diff_signals` detects structural anomalies on OLD vs. NEW hunks.
2. Coarse PR-Level Triage (1 call): Inspects the WHOLE PR diff + PR description + symbolic signals
   to catch cross-file inconsistencies, API/contract flaws, and logic/security bugs, emitting targeted
   hypotheses (or short-circuiting cleanly on clean PRs).
3. Focused Specialist Synthesis + Skeptic Critic (1-2 calls, only when hypotheses exist):
   - Specialist drafts grounded, line-anchored findings using RAG standards where applicable.
   - Adversarial Skeptic Critic challenges each candidate finding against the raw diff & PR intent
     to eliminate false positives and nitpicks before final output.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from agent.ast_diff_signals import extract_diff_signals
from agent.finding_evidence import anchor_finding
from agent.state import ReviewIssue, TokenUsage

LLMFn = Callable[[list[dict[str, str]]], tuple[str, TokenUsage]]

TRIAGE_SYSTEM = """You are the Lead Triage Architect of a Neuro-Symbolic Multi-Agent Code Review system.
You receive:
- The Pull Request title, description, and COMPLETE unified diff across all changed files.
- Automated Symbolic AST/Diff Signals (potential typos, removed guards, type comparisons, API symmetry hints, and PR file surface).

Your job:
1. Analyze the ENTIRE PR holistically (including cross-file consistency between code, docs, templates, and tests).
2. Verify every Symbolic Signal — confirm real ones and discard benign ones.
3. Identify concrete defects introduced by the PR:
   - Logic / correctness / typo / boundary / regression bugs
   - Security / resource / performance defects
   - Concrete API design / backward compatibility breaks / parameter-name-vs-behavior mismatches / explicit contradictions between changed code and changed docs or PR checklist
4. STRICT PRECISION: Do NOT emit generic "please add unit tests", "update documentation", "remove commented-out code", or speculative style nitpicks. Only flag missing tests/templates if the PR explicitly claims to have updated them in its description/checklist or if the change is demonstrably broken without a companion template/test change. If the PR is clean and sound, return `"hypotheses": []`.

Return ONLY a valid JSON object:
{
  "thought": "Concise holistic analysis across all files and symbolic signals.",
  "pr_risk": "clean" | "low" | "medium" | "high",
  "hypotheses": [
    {
      "specialist": "logic" | "security" | "api_design" | "test",
      "file_path": "relative/path.py",
      "line_number": 42,
      "side": "NEW" | "OLD",
      "category": "logic" | "security" | "performance" | "convention" | "test",
      "severity": "critical" | "major" | "minor",
      "claim": "Specific technical defect or regression.",
      "evidence": "Exact changed line or cross-file contradiction."
    }
  ]
}
Keep at most 5 highest-impact hypotheses."""

CRITIC_SYSTEM = """You are the Adversarial Skeptic Critic in a Multi-Agent Code Review system.
Your job is to rigorously verify candidate review findings against the raw PR diff and PR description so that ONLY genuinely valuable, accurate, high-signal review comments survive.

For each candidate finding:
- KEEP (`"decision": "keep"`) ONLY if it is proven directly by the diff: a real bug, typo, regression, backward-compatibility break, concrete API/interface design flaw, naming-vs-behavior mismatch, security/resource bug, or an explicit contradiction with changed docs/checklist.
- REJECT (`"decision": "reject"`) if it is:
  * A generic "no unit tests were added" / "add more tests" / "update docs" comment without an explicit PR checklist contradiction
  * A trivial style/commented-code nitpick
  * Speculative about unseen files or pre-existing untouched code, or already handled by guards in the diff.
- Calibrate `"confidence"` accurately:
  * `0.85 - 1.00`: Undeniable defect, typo, or breaking change directly proven in the diff.
  * `0.65 - 0.84`: Concrete logic, API, or edge-case defect with clear impact.
  * `< 0.65`: Speculative, uncertain, or minor nitpick — prefer `"decision": "reject"`.

Return ONLY a valid JSON object:
{
  "thought": "Brief verification of each candidate.",
  "reviewed_issues": [
    {
      "candidate_index": 0,
      "decision": "keep" | "reject",
      "confidence": 0.85,
      "reason": "Why kept or rejected.",
      "refined_description": "Clear, concise, actionable review comment (if keep).",
      "refined_fix": "Concrete suggested fix (if keep)."
    }
  ]
}"""


def _parse_json_dict(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    for block in [raw, *re.findall(r"```(?:json)?\s*(.*?)```", raw, re.DOTALL)]:
        try:
            obj = json.loads(block)
            if isinstance(obj, dict):
                return obj
        except (ValueError, TypeError):
            continue
    return None


def _normalize_category(value: str | None) -> str:
    low = (value or "logic").strip().lower()
    if low in {"logic", "security", "performance", "convention", "test"}:
        return low
    if low in {"api_design", "interface", "correctness", "bug"}:
        return "logic"
    return "logic"


def _normalize_severity(value: str | None) -> str:
    low = (value or "major").strip().lower()
    return low if low in {"critical", "major", "minor", "nit"} else "major"


def run_neuro_symbolic_review(
    *,
    pr_title: str,
    pr_statement: str,
    repo: str,
    diff_text: str,
    llm_fn: LLMFn,
    min_confidence: float = 0.65,
) -> dict[str, Any]:
    """Execute the 3-stage Neuro-Symbolic Coarse-to-Fine review pipeline."""
    total_usage = TokenUsage()
    calls = 0

    # Stage 1: Symbolic AST/Diff Signal Extraction (0 tokens)
    symbolic = extract_diff_signals(diff_text)

    # Stage 2: Coarse PR-Level Triage (1 call seeing the entire PR)
    triage_user = (
        f"Repository: {repo}\n"
        f"PR Title: {pr_title}\n"
        f"PR Description:\n{(pr_statement or '(none)')[:2000]}\n\n"
        f"Symbolic Analysis (0-token pre-scan):\n"
        f"{json.dumps(symbolic, ensure_ascii=False, indent=2)}\n\n"
        f"Complete Unified Diff:\n{diff_text}"
    )
    triage_raw, u1 = llm_fn([
        {"role": "system", "content": TRIAGE_SYSTEM},
        {"role": "user", "content": triage_user},
    ])
    total_usage.add(u1.prompt_tokens, u1.completion_tokens)
    calls += 1
    triage = _parse_json_dict(triage_raw)
    if triage is None:
        return {
            "status": "parse_error",
            "error": "triage_invalid_json",
            "symbolic_signals": symbolic["signals"],
            "hypotheses_count": 0,
            "issues": [],
            "verdict": "approved",
            "change_needed": False,
            "summary": "",
            "token_usage": total_usage.model_dump(),
            "model_calls": calls,
        }

    hypotheses = triage.get("hypotheses") if isinstance(triage.get("hypotheses"), list) else []
    hypotheses = [h for h in hypotheses if isinstance(h, dict) and h.get("claim")][:5]

    # Clean PR short-circuit: 1 call total!
    if not hypotheses:
        return {
            "status": "completed",
            "error": None,
            "symbolic_signals": symbolic["signals"],
            "hypotheses_count": 0,
            "issues": [],
            "verdict": "approved",
            "change_needed": False,
            "summary": str(triage.get("thought") or "No concrete defects found."),
            "token_usage": total_usage.model_dump(),
            "model_calls": calls,
        }

    # Stage 3: Adversarial Skeptic Critic Verification (1 call verifying all candidates)
    critic_payload = {
        "repository": repo,
        "pr_title": pr_title,
        "pr_description": (pr_statement or "")[:1500],
        "symbolic_signals": symbolic["signals"],
        "candidates": [
            {
                "candidate_index": idx,
                "specialist": h.get("specialist", "logic"),
                "file_path": h.get("file_path", ""),
                "line_number": h.get("line_number"),
                "side": h.get("side", "NEW"),
                "category": _normalize_category(h.get("category")),
                "severity": _normalize_severity(h.get("severity")),
                "claim": h.get("claim", ""),
                "evidence": h.get("evidence", ""),
            }
            for idx, h in enumerate(hypotheses)
        ],
    }
    critic_user = (
        f"Candidates to verify:\n{json.dumps(critic_payload, ensure_ascii=False, indent=2)}\n\n"
        f"Raw Unified Diff:\n{diff_text}"
    )
    critic_raw, u2 = llm_fn([
        {"role": "system", "content": CRITIC_SYSTEM},
        {"role": "user", "content": critic_user},
    ])
    total_usage.add(u2.prompt_tokens, u2.completion_tokens)
    calls += 1
    critic = _parse_json_dict(critic_raw)

    kept_issues: list[dict[str, Any]] = []
    if critic and isinstance(critic.get("reviewed_issues"), list):
        by_idx = {
            r["candidate_index"]: r
            for r in critic["reviewed_issues"]
            if isinstance(r, dict) and isinstance(r.get("candidate_index"), int)
        }
        for idx, h in enumerate(hypotheses):
            verdict_row = by_idx.get(idx)
            if not verdict_row or str(verdict_row.get("decision", "")).lower() != "keep":
                continue
            conf = float(verdict_row.get("confidence") or 0.75)
            if conf < min_confidence:
                continue
            file_path = str(h.get("file_path") or "")
            line_no = h.get("line_number")
            line_int = int(line_no) if isinstance(line_no, int) and line_no >= 1 else 1
            side = "OLD" if str(h.get("side", "NEW")).upper() == "OLD" else "NEW"
            desc = str(verdict_row.get("refined_description") or h.get("claim") or "").strip()
            fix = str(verdict_row.get("refined_fix") or h.get("evidence") or "Review and fix this change.").strip()
            issue_obj = ReviewIssue(
                file_path=file_path or "unknown.py",
                line_number=line_int,
                side=side,
                category=_normalize_category(h.get("category")),
                severity=_normalize_severity(h.get("severity")),
                confidence=min(max(conf, 0.0), 1.0),
                description=desc,
                suggested_fix=fix,
                citations=[],
            )
            # Soft-anchor to diff when possible (preserve issue even for cross-file/missing-test findings)
            anchored, _ = anchor_finding(issue_obj, diff_text, file_path) if file_path else (None, None)
            kept_issues.append((anchored or issue_obj).model_dump())
    else:
        # Fallback if critic JSON fails: keep high-severity hypotheses only
        for h in hypotheses:
            if _normalize_severity(h.get("severity")) in {"critical", "major"}:
                kept_issues.append({
                    "file_path": str(h.get("file_path") or "unknown.py"),
                    "line_number": h.get("line_number") if isinstance(h.get("line_number"), int) else 1,
                    "side": "OLD" if str(h.get("side", "NEW")).upper() == "OLD" else "NEW",
                    "category": _normalize_category(h.get("category")),
                    "severity": _normalize_severity(h.get("severity")),
                    "confidence": 0.75,
                    "description": str(h.get("claim") or ""),
                    "suggested_fix": str(h.get("evidence") or "Review and fix this change."),
                    "citations": [],
                })

    change_needed = len(kept_issues) > 0
    return {
        "status": "completed",
        "error": None,
        "symbolic_signals": symbolic["signals"],
        "hypotheses_count": len(hypotheses),
        "issues": kept_issues,
        "verdict": "changes_requested" if change_needed else "approved",
        "change_needed": change_needed,
        "summary": str(triage.get("thought") or ""),
        "token_usage": total_usage.model_dump(),
        "model_calls": calls,
    }
