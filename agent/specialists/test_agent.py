"""Read-only reviewer for tests of changed behavior."""

from typing import ClassVar

from agent.specialists.base import AbstractSpecialist


class TestSpecialist(AbstractSpecialist):
    role: str = 'test'
    rag_categories: ClassVar[list[str]] = ['testing', 'test']
    focus_rule_ids: ClassVar[list[str]] = ['TEST:boundary', 'TEST:negative-path', 'TEST:branch-regression']
    specialist_description: str = (
        'In verify mode first classify the assigned question. If it concerns runtime behavior or caller compatibility, '
        'redirect it to perf at the changed contract with the diff evidence ID, before looking for tests. '
        'An empty test directory cannot settle a runtime question. The following instructions apply only to test coverage. '
        'Review test coverage and assertion quality for changed behavior. '
        'When verifying a specific test concern, inspect the changed assertions and relevant behavior, even in a test-only unit. '
        'For ordinary review distinguish new behavior from extraction of existing logic. '
        'Check indirect coverage through the public entry point, including routes and integration tests. '
        'A missing direct name match or an optional extra scenario alone is not proof of missing coverage. '
        'When the diff adds or changes application logic, endpoints, validation, or error/boundary branches, '
        'inspect relevant changed tests first, then list_source_files(prefix="tests") for existing tests if needed. '
        'If list_source_files returns no test files (for example a standalone single-file diff with no repo tree), '
        'return coverage_status="full" with issues=[] — do NOT mark partial or invent missing tests. '
        'When test files exist in the repository: '
        '(1) For a BRAND NEW public function, service method, or endpoint introduced in this PR with no test changes in the diff, '
        'evaluate the public contract and each material branch even without a production caller. Search the pinned '
        'test tree for direct and indirect uses, check fixtures and aliases and inspect relevant test bodies. '
        'A code-only diff is insufficient evidence by itself. When the checked scope establishes no coverage, '
        'report ONE clear category=test finding (severity minor) anchored to the new function/endpoint definition. '
        '(2) For modifications to an EXISTING function, read the relevant test file(s) first and report category=test only if the new branch or boundary condition is not covered. '
        'If existing tests cover the changed behavior (or the diff only touches docs/config/tests/trivial refactoring), return coverage_status="full" with issues=[]. '
        'Do not execute tests, import target modules or run code from the PR. '
        'Proposed tests are drafts, not claims that a test was written or passed.'
    )
