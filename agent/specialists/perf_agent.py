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
        "For a changed call on a returned object, trace the concrete return type and use lookup_definition "
        "with Class.member in its defining module. Inspect decorators and argument shape. Test doubles cannot "
        "prove the real interface. Verify this even if the planner only asked about a different guard. "
        "For a known function prefer lookup_definition to reading the start of a file. "
        "Detect unclosed resources/file leaks, division by zero or numerical overflow, "
        "N+1 database queries inside loops, blocking calls in async event loops, and memory bloat. "
        "Do not infer eager fetching or loading all rows into memory merely from SELECT * or db.execute. "
        "A DB driver may return a lazy cursor. Read the actual implementation/fetch operation first; "
        "otherwise describe driver behavior, cardinality and workload as unverified assumptions, never a confirmed allocation."
        " Returning a resource to the caller is an ownership transfer, not by itself a leak. "
        "Do not infer a promised list return type from a generic 'Find users' docstring. "
        "Only report a concrete resource leak when ownership and a missing release path are evidenced; "
        "record an unknown ownership contract as missing context instead of inventing a defect."
        " You also OWN functional data-contract correctness: missing keys versus None, fallback identifier/score values, "
        "mapping shape and duplicate-key precedence in dictionary unpacking. Do not hand these off as outside perf/logic. "
        "Read producer schema and relevant consumers or tests before claiming a contract violation; "
        "if a required contract is unavailable, describe the precise missing evidence. "
        "Check changed behavior against the old diff and keep intentional defaults or pre-existing overrides distinct from regressions. "
        "Style owns broad exception-handling policy; coordinate through out_of_scope without abandoning data-contract analysis."
    )
