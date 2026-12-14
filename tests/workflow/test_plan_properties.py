"""Bounded exhaustive properties for coverage and lossless review splitting."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from langgraph.checkpoint.memory import InMemorySaver

from agent.finding_evidence import source_lines
from agent.review_units import plan_review_units
from agent.workflow import AnalysisResult, ReviewWorkflow


def patch(path, count, width=20):
    code = [f'VALUE_{i} = "' + 'x' * width + '"' for i in range(count)]
    return (f'diff --git a/{path} b/{path}\nnew file mode 100644\n'
            f'--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{count} @@\n'
            + ''.join('+' + line + '\n' for line in code))


@pytest.mark.parametrize('path', ['__init__.py', 'pkg/__init__.py'])
@pytest.mark.parametrize('init_first', [True, False])
def test_init_coverage_is_independent_of_file_order(path, init_first):
    seen = []

    def analyze(state):
        seen.append(state['files'][0]['file_path'])
        return AnalysisResult()

    parts = [patch(path, 1), patch('other.py', 1)]
    workflow = ReviewWorkflow(analyzer=analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(''.join(parts if init_first else reversed(parts)), require_human_review=False)
    assert result.status == 'completed'
    assert set(seen) == set(result.completed_files) == {path, 'other.py'}
    assert result.total_files == 2


@pytest.mark.parametrize('count', [1, 20, 100])
@pytest.mark.parametrize('width', [20, 100])
@pytest.mark.parametrize('budget', [2000, 4000])
def test_splitting_preserves_every_source_coordinate_and_text(count, width, budget):
    diff = patch('feature.py', count, width)
    expected = source_lines(diff)
    actual = {}
    for unit in plan_review_units(diff, max_chars=budget):
        for coordinate, text in source_lines(unit).items():
            assert coordinate not in actual or actual[coordinate] == text
            actual[coordinate] = text
    assert actual == expected


@settings(max_examples=50, deadline=None)
@given(count=st.integers(min_value=1, max_value=150),
       width=st.integers(min_value=1, max_value=180),
       budget=st.integers(min_value=2000, max_value=8000))
def test_generated_splitting_preserves_source(count, width, budget):
    test_splitting_preserves_every_source_coordinate_and_text(count, width, budget)
