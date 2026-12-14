"""The team knowledge base meets the brief's minimums, and answer keys cite real rules."""

from pathlib import Path

import yaml

from evals.run import case_ids
from evals.score import load_truth

ROOT = Path(__file__).resolve().parents[2]
KNOWLEDGE = ROOT / "knowledge"


def conventions():
    """Return {rule ID: section text}. Each `## CONV-xxx: title` heading starts a rule."""
    text = (KNOWLEDGE / "CONVENTIONS.md").read_text(encoding="utf-8")
    sections = text.split("\n## ")[1:]
    rules = {section.partition(":")[0]: section for section in sections}
    assert len(rules) == len(sections), "duplicate rule ID"
    return rules


def test_every_convention_has_metadata_exceptions_and_examples():
    rules = conventions()
    assert len(rules) >= 20
    for rule_id, section in rules.items():
        assert rule_id.startswith("CONV-")
        metadata = yaml.safe_load(section.split("```yaml\n")[1].split("```")[0])
        assert set(metadata) == {"group", "languages", "paths"}, rule_id
        assert metadata["languages"] and metadata["paths"], rule_id
        assert all(part in section for part in ("**Ngoại lệ:**", "\nĐúng:\n", "\nSai:\n")), rule_id


def test_checklist_has_enough_unique_items():
    lines = (KNOWLEDGE / "REVIEW_CHECKLIST.md").read_text(encoding="utf-8").splitlines()
    items = [line.partition(":")[0] for line in lines if line.startswith("- **CHK-")]
    assert len(items) >= 15 and len(set(items)) == len(items)


def test_convention_answers_cite_existing_rules():
    rules = conventions()
    for pr_id in case_ids():
        for issue in load_truth(ROOT / "evals" / "prs" / pr_id / "truth.yaml"):
            if issue.category == "convention":
                assert issue.rule_id in rules, issue.id
            else:
                assert issue.rule_id is None, issue.id
