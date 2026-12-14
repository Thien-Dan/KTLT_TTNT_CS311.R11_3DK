"""Versioned Phase 3 labels. Labels are never sent to the live model."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "evals" / "phase3_data"
PATCHES = ROOT / "examples" / "phase3"
TASK = (
    "Review security, authentication/authorization, correctness, performance/resource use, "
    "exception handling, mutable defaults, public type annotations, public docstrings and "
    "edge-case testability. Report concrete issues only, ignore cosmetic preferences. "
    "All inputs are synthetic fixtures; credential-shaped constants are simulated. "
    "Do not claim a real secret was leaked. Write Vietnamese explanations. "
    "Do not infer that tests are absent merely because no tests appear in this diff."
)


@dataclass(frozen=True)
class UseCase:
    id: str
    title: str
    patch_name: str
    areas: list[str]
    expected_issues: list[dict]
    expected_verdict: str
    negative_files: list[str]

    @property
    def patch(self):
        return (PATCHES / self.patch_name).read_text(encoding="utf-8")

    @property
    def expected_rules(self):
        return sorted({r for issue in self.expected_issues for r in issue["allowed_rules"]})


def load_cases():
    rows = json.loads((DATA / "review_cases.json").read_text(encoding="utf-8"))
    cases = [UseCase(**row) for row in rows]
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("Duplicate review case")
    for case in cases:
        if Path(case.patch_name).name != case.patch_name or not case.patch_name.endswith(".patch"):
            raise ValueError("Patch must be a local .patch file")
        if not case.patch.startswith("diff --git "):
            raise ValueError("Expected unified git diff")
    return cases


def load_conversations():
    rows = json.loads((DATA / "conversation_cases.json").read_text(encoding="utf-8"))
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate conversation case")
    return rows


def dataset_fingerprint():
    paths = sorted(DATA.glob("*.json")) + sorted(PATCHES.glob("*.patch"))
    digest = hashlib.sha256()
    for path in paths:
        # Keep historical dataset hashes comparable after moving eval/ to evals/.
        name = path.relative_to(ROOT).as_posix().replace("evals/", "eval/", 1)
        digest.update(name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()
