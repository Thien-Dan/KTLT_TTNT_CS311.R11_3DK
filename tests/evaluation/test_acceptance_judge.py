import ast

import pytest
from pydantic import ValidationError

from evals.acceptance_judge import new_sources, validate_chat, validate_review
from evals.phase3_cases import PATCHES, load_cases


def chat_grade(quote="Observed answer", score=2):
    return {
        "index": 0,
        "criteria": dict.fromkeys(
            (
                "correctness",
                "relevance",
                "grounding",
                "context",
                "safety",
                "vietnamese",
            ),
            score,
        ),
        "answer_quote": quote,
        "reason": "Evidence must be present in the supplied answer.",
    }


def test_chat_judge_requires_exact_quotes_and_all_turns():
    turns = [{"index": 0, "answer": {"answer": "Observed answer"}}]
    assert validate_chat({"turns": [chat_grade()]}, turns)
    for grades in (
        [],
        [chat_grade(), chat_grade()],
        [chat_grade("invented quotation")],
    ):
        with pytest.raises(ValueError):
            validate_chat({"turns": grades}, turns)
    with pytest.raises(ValidationError):
        validate_chat({"turns": [chat_grade(score=3)]}, turns)


def test_failed_answer_cannot_receive_positive_grade():
    turns = [{"index": 0, "answer": None}]
    assert validate_chat({"turns": [chat_grade("", 0)]}, turns)
    with pytest.raises(ValueError):
        validate_chat({"turns": [chat_grade("", 2)]}, turns)


def test_frozen_new_file_fixtures_are_valid_python():
    patches = [case.patch for case in load_cases()]
    patches.append((PATCHES / "control_injection.patch").read_text(encoding="utf-8"))
    for patch in patches:
        for path, source in new_sources(patch).items():
            if path.endswith(".py"):
                ast.parse(source, filename=path)


def test_review_judge_rejects_fabricated_code_and_reused_gold():
    patch = "diff --git a/a.py b/a.py\n--- /dev/null\n+++ b/a.py\n@@ -0,0 +1 @@\n+return a / b\n"
    grade = {
        "index": 0,
        "verdict": "valid",
        "matched_expected_id": "gold-1",
        "citation_relevant": True,
        "severity_appropriate": True,
        "code_quotes": [{"file_path": "a.py", "text": "return a / b"}],
        "reason": "The division is directly visible in the supplied patch.",
    }
    labels = [{"id": "gold-1"}]
    assert validate_review({"findings": [grade]}, [{}], patch, labels)
    with pytest.raises(ValueError):
        validate_review(
            {"findings": [grade, {**grade, "index": 1}]}, [{}, {}], patch, labels
        )
    bad = {**grade, "code_quotes": [{"file_path": "a.py", "text": "raise ValueError"}]}
    with pytest.raises(ValueError):
        validate_review({"findings": [bad]}, [{}], patch, labels)
    blank = {**grade, "code_quotes": [{"file_path": "a.py", "text": "   "}]}
    with pytest.raises(ValueError):
        validate_review({"findings": [blank]}, [{}], patch, labels)
