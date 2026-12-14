"""Validated benchmark annotations, isolated code snapshots and offline transport."""

import hashlib
import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agent.compressor import estimate_tokens
from agent.finding_evidence import numbered_patch
from agent.state import TokenUsage
from agent.workflow import default_compressor
from evals.phase2_cases import file_patches, offline_context, patch_file_name
from tools.rag_tools import KnowledgeRetrieverTool

ROOT = Path(__file__).resolve().parent.parent
DATASET = Path(__file__).with_name("phase2_data") / "dataset.json"
RESPONSES = Path(__file__).with_name("phase2_data") / "offline_responses.json"


class ExpectedFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file: str
    lines: list[int] = Field(min_length=1)
    severity: Literal["critical", "warning", "info"]
    primary_rule: str
    allowed_rules: list[str] = Field(min_length=1)
    concepts: list[list[str]] = Field(min_length=1)


class BenchmarkCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,79}$")
    kind: Literal["quality", "control"]
    patch: str
    expected: list[ExpectedFinding]
    pause_after_files: int | None = Field(default=None, ge=1)
    fault: Literal["missing-citation", "forged-citation", "irrelevant-citation",
                   "provider-timeout", "malformed-output"] | None = None

    def read_patch(self) -> str:
        # Archived datasets store paths relative to the former eval/ directory.
        relative = "evals/" + self.patch[5:] if self.patch.startswith("eval/") else self.patch
        path = (ROOT / relative).resolve()
        if not path.is_relative_to(ROOT) or path.suffix != ".patch":
            raise ValueError("Benchmark patch must be a local .patch inside the repository")
        return path.read_text(encoding="utf-8")


def load_dataset(path: Path = DATASET) -> list[BenchmarkCase]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if raw.get("version") != 1:
        raise ValueError("Unsupported benchmark dataset version")
    cases = [BenchmarkCase.model_validate(row) for row in raw["cases"]]
    if not cases or len({c.id for c in cases}) != len(cases):
        raise ValueError("Dataset must contain unique, nonempty cases")
    engine = KnowledgeRetrieverTool()
    for case in cases:
        if (case.kind == "control") != bool(case.fault):
            raise ValueError("Only control cases may define a fault")
        patch = case.read_patch()
        files = {patch_file_name(block) for block in file_patches(patch)}
        for label in case.expected:
            if (label.file not in files or label.primary_rule not in label.allowed_rules
                    or any(rule not in engine.by_id for rule in label.allowed_rules)
                    or any(not group or any(not term for term in group) for group in label.concepts)
                    or any(line < 1 for line in label.lines)):
                raise ValueError(f"Invalid annotation in {case.id}")
    return cases


def prepare_workspace(case: BenchmarkCase, directory: Path) -> Path:
    """Only fixture source is visible to codebase_search; labels stay outside."""
    root = (directory / "workspace").resolve()
    root.mkdir(parents=True, exist_ok=True)
    for block in file_patches(case.read_patch()):
        path = (root / patch_file_name(block)).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Patch filename escapes the benchmark workspace")
        lines = []
        in_hunk = False
        for line in block.splitlines():
            match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            if match:
                if int(match[1]) != len(lines) + 1:
                    raise ValueError("Benchmark fixtures must provide complete new-file source")
                in_hunk = True
            elif in_hunk and line.startswith(("+", " ")):
                lines.append(line[1:])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


class ScriptedBenchmarkLLM:
    """Separate canned model boundary, never generated from expected annotations."""

    def __init__(self, case: BenchmarkCase, engine: KnowledgeRetrieverTool):
        scripts = json.loads(RESPONSES.read_text(encoding="utf-8"))
        script = scripts[case.id]
        self.fault = case.fault
        self.engine = engine
        self.responses = {hashlib.sha256(numbered_patch(default_compressor(block, [])).strip().encode()).hexdigest():
                          script["responses"][patch_file_name(block)] for block in file_patches(case.read_patch())}

    def __call__(self, messages):
        digest, _ = offline_context(messages)
        if digest not in self.responses:
            raise ValueError("Offline benchmark received an unknown patch")
        if self.fault == "provider-timeout":
            raise TimeoutError("Injected offline provider timeout")
        issues = []
        for raw in self.responses[digest]:
            citations = []
            for rule_id in raw["rule_ids"]:
                rule = self.engine.lookup("CWE-798" if self.fault == "irrelevant-citation" else rule_id)
                citation = {key: rule[key] for key in ("rule_id", "standard", "title", "excerpt", "url")}
                if self.fault == "forged-citation":
                    citation["url"] = "https://cwe.mitre.org/data/definitions/1.html"
                citations.append(citation)
            issues.append({**{key: value for key, value in raw.items() if key != "rule_ids"},
                           'category': raw.get('category', 'other'),
                           "citations": [] if self.fault == "missing-citation" else citations})
        final = "not valid structured output" if self.fault == "malformed-output" else (
            "```json\n" + json.dumps({"complete": True, "issues": issues}) + "\n```")
        response = json.dumps({"thought": "Scripted model boundary; not a quality measurement.", "final_answer": final})
        return response, TokenUsage(prompt_tokens=sum(estimate_tokens(m["content"]) for m in messages),
                                     completion_tokens=estimate_tokens(response))
