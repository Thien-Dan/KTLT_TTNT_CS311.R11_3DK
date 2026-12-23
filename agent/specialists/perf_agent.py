"""Performance, Concurrency & Resource Leak Specialist Agent (Domains 3 & 4)."""

from typing import ClassVar

from agent.specialists.base import AbstractSpecialist


class PerfSpecialist(AbstractSpecialist):
    """Specialist reviewing performance bottlenecks, resource leaks, N+1 queries, and concurrency."""

    role: str = "perf"
    rag_categories: ClassVar[list[str]] = ["performance", "logic"]
    focus_rule_ids: ClassVar[list[str]] = [
        "CWE-775", "CWE-400", "CWE-369", "PERF:N+1", "PY:async-blocking",
    ]
    specialist_description: str = (
        "You OWN general correctness, behavioral logic bugs, functional data contracts, and performance/resource defects. "
        "Carefully trace every changed hunk against the PR's stated goal and existing behavior to detect: "
        "(1) Logic & correctness bugs (category=\"logic\", citations=[] is valid and expected when grounded in changed code): "
        "wrong boolean/comparison conditions, off-by-one or boundary errors, incorrect control flow or fallback logic, "
        "wrong return values, unintended shared-state mutation, unhandled None/empty/type edge cases, wrong exception handling/propagation, "
        "or regressions that break existing callers or documented behavior. "
        "(2) Functional data-contract correctness: missing keys versus None, fallback identifier/score values, "
        "mapping shape and duplicate-key precedence in dictionary unpacking. "
        "(3) Performance & resource defects (category=\"performance\"): unclosed resources/file leaks, division by zero or numerical overflow, "
        "N+1 database queries inside loops, blocking calls in async event loops, and memory bloat. "
        "For a changed call on a returned object, trace the concrete return type and use lookup_definition "
        "with Class.member in its defining module when repository source is available. Inspect decorators and argument shape. "
        "For a known function prefer lookup_definition to reading the start of a file. "
        "Do not infer eager fetching or loading all rows into memory merely from SELECT * or db.execute. "
        "A DB driver may return a lazy cursor. Returning a resource to the caller is an ownership transfer, not by itself a leak. "
        "Only report a concrete resource leak when ownership and a missing release path are evidenced. "
        "Check changed behavior against the old diff and keep intentional defaults or pre-existing overrides distinct from regressions. "
        "Style owns broad exception-handling policy; coordinate through out_of_scope without abandoning logic/data-contract analysis."
    )
