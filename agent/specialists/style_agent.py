"""Code style, typing and documentation specialist."""

from typing import ClassVar

from agent.specialists.base import AbstractSpecialist


class StyleSpecialist(AbstractSpecialist):
    """Specialist reviewing code quality, PEP 8, type annotations and documentation."""

    role: str = "style"
    rag_categories: ClassVar[list[str]] = ["style", "maintainability", "documentation"]
    focus_rule_ids: ClassVar[list[str]] = [
        "PEP8:E722", "GoogleStyle:2.12", "GoogleStyle:2.4", "PEP484", "DOC:parameters",
    ]
    specialist_description: str = (
        "Enforce retrieved team conventions (CONV-*) respecting their languages, paths and exceptions, "
        "plus material maintainability defects (bare except swallowing, mutable defaults, broken public contracts). "
        "Check the changed operation against the applicable project rules and their exceptions. When initial evidence "
        "does not cover that operation, query knowledge_retriever using the operation and its context. "
        "Every category=convention finding MUST cite a retrieved rule_id from Retrieved standards; if no retrieved rule clearly applies, do NOT report it. "
        "Skip cosmetic lint, nitpicks, and missing docstrings/annotations on private helpers or files that do not follow docstring conventions. "
        "Test coverage belongs to the test specialist; security belongs to security; logic/performance belongs to perf. "
        "For TypeScript and TSX, use TypeScript standards. When a deletion might leave an unused import, "
        "check the full module for remaining uses before reporting TS:noUnusedLocals. "
        "Anchor a deletion-induced issue to the removed use with side=OLD; explain the retained binding. "
        "Do not infer a build failure without checking the compiler configuration."
    )
