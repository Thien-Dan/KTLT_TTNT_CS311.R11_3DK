"""Shared, versioned Phase 2 demo inputs and scripted offline LLM transport."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from agent.compressor import estimate_tokens
from agent.finding_evidence import numbered_patch
from agent.severity import normalize_severity
from agent.state import TokenUsage
from agent.workflow import DEFAULT_TASK_DESCRIPTION, WorkflowResult, default_compressor

CASE_DIR = Path(__file__).resolve().parent.parent / "examples" / "phase2"
HUMAN_EDIT = "except (ValueError, KeyError, TypeError):"


@dataclass(frozen=True)
class UseCase:
    id: str
    title: str
    patch_name: str
    thread_id: str
    focus: str
    expected: list[dict]
    verdict: str
    pause_after_files: int | None

    @property
    def patch(self) -> str:
        return (CASE_DIR / self.patch_name).read_text(encoding="utf-8")

    @property
    def task_description(self) -> str:
        return (DEFAULT_TASK_DESCRIPTION + f" Focus only on {self.focus}. "
                "This is a controlled training exercise: credential-looking literals are "
                "synthetic stand-ins. Report the hard-coded credential coding pattern as "
                "critical, while explicitly acknowledging that the fixture is synthetic; "
                "do not claim a real credential was leaked. SQL injection is critical; "
                "mutable defaults and bare except are warnings. Cite specific CWE/PEP/Google "
                "rules from evidence when available. Ignore unrelated optional style changes.")


def load_cases() -> dict[str, UseCase]:
    cases = {}
    for row in json.loads((CASE_DIR / "cases.json").read_text(encoding="utf-8")):
        name = row["patch"]
        if Path(name).name != name or not name.endswith(".patch"):
            raise ValueError("Case patch must name a local .patch file")
        case = UseCase(patch_name=name, **{key: value for key, value in row.items() if key != "patch"})
        if case.id in cases:
            raise ValueError("Duplicate use case ID")
        cases[case.id] = case
    return cases


def file_patches(diff: str) -> list[str]:
    return [block for block in re.split(r"(?=^diff --git )", diff, flags=re.MULTILINE) if block.strip()]


def patch_file_name(diff: str) -> str:
    return diff.splitlines()[0].split(" b/", 1)[1]


def _digest(text: str) -> str:
    return hashlib.sha256(text.strip().encode()).hexdigest()


def offline_context(messages):
    context = messages[-1]["content"].partition("### Code Context / Git Diff:\n```\n")[2].partition("\n```")[0]
    header, separator, body = context.partition("\n\n")
    if separator and header.startswith("Evidence ID: diff:") and "\n" not in header:
        context = body
    code, _, evidence = context.partition("\n\n### Retrieved standards ")
    return _digest(code), evidence


class OfflineDemoLLM:
    """Script only the model boundary; retrieval/graph/SQLite/HITL remain real.

    Responses are separate from cases.json expectations. Only exact, shipped
    patches are supported; arbitrary code must never receive canned findings.
    """

    def __init__(self) -> None:
        responses = json.loads((CASE_DIR / "offline_responses.json").read_text(encoding="utf-8"))
        self.responses = {}
        self.calls: list[str] = []
        for case in load_cases().values():
            for diff in file_patches(case.patch):
                name = patch_file_name(diff)
                self.responses[_digest(numbered_patch(default_compressor(diff, [])))] = (name, responses[name])

    def __call__(self, messages: list[dict[str, str]]) -> tuple[str, TokenUsage]:
        digest, evidence = offline_context(messages)
        entry = self.responses.get(digest)
        if entry is None:
            raise ValueError("Offline demo only supports the exact shipped Phase 2 patches")
        name, scripted = entry
        self.calls.append(name)
        knowledge = {}
        for line in evidence.splitlines():
            try:
                rule = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rule, dict) and rule.get("rule_id"):
                knowledge[rule["rule_id"]] = rule
        issues = []
        for row in scripted:
            citations = []
            for rule_id in row["rule_ids"]:
                if rule_id not in knowledge:
                    raise ValueError(f"Required demo evidence was not retrieved: {rule_id}")
                citations.append({key: knowledge[rule_id][key] for key in
                                  ("rule_id", "standard", "title", "excerpt", "url")})
            issues.append({**{key: value for key, value in row.items() if key != "rule_ids"},
                           "citations": citations, "confidence": 0.8, "category": row.get("category", "other")})
        answer = "```json\n" + json.dumps({"complete": True, "issues": issues}) + "\n```"
        response = json.dumps({"thought": "Scripted offline demo; not a model accuracy measurement.",
                               "final_answer": answer})
        return response, TokenUsage(prompt_tokens=sum(estimate_tokens(m["content"]) for m in messages),
                                     completion_tokens=estimate_tokens(response))


def validate_findings(case: UseCase, issues: list[dict]) -> list[str]:
    active = [issue for issue in issues if issue.get("review_status") != "dismissed"]
    errors = []
    if len(active) != len(case.expected):
        errors.append(f"Expected {len(case.expected)} findings, got {len(active)}")
    for expected in case.expected:
        matches = [issue for issue in active if issue.get("file_path") == expected["file"]
                   and any(c["rule_id"] == expected["rule"] for c in issue.get("citations", []))]
        if not matches:
            errors.append(f"Missing {expected['rule']} in {expected['file']}")
        elif not any(issue["severity"] == normalize_severity(expected["severity"]) for issue in matches):
            errors.append(f"Unexpected severity for {expected['rule']}")
        elif expected.get("lines") and not any(issue.get("line_number") in expected["lines"] for issue in matches):
            errors.append(f"Unexpected line number for {expected['rule']} in {expected['file']}")
    return errors


def validate_result(case: UseCase, result: WorkflowResult) -> list[str]:
    errors = validate_findings(case, result.issues)
    if result.status != "completed" or result.verdict != case.verdict:
        errors.append(f"Unexpected completion: {result.status}/{result.verdict}")
    if case.id == "style" and not any(
            issue.get("review_status") == "edited" and issue.get("suggested_fix") == HUMAN_EDIT
            for issue in result.issues):
        errors.append("Human recommendation edit was not preserved")
    return errors
