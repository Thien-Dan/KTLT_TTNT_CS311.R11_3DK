"""UC-05 size handling and durable five-part working memory, without a model."""

import json
from contextlib import closing

from langgraph.checkpoint.memory import InMemorySaver

from agent.checkpointer import get_sqlite_checkpointer
from agent.review_units import compact_review_memory
from agent.state import ReviewIssue
from agent.workflow import AnalysisResult, ReviewWorkflow

KEYS = {'goal', 'constraints', 'completed_chunks', 'cross_chunk_findings', 'open_risks_and_next'}


def patch(path, code):
    return (f'diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n'
            f'@@ -0,0 +1,{len(code.splitlines())} @@\n' + ''.join('+' + line + '\n' for line in code.splitlines()))


def test_large_lockfile_is_ignored_before_the_diff_size_limit():
    called = []

    def analyze(state):
        called.append(state['files'][0]['file_path'])
        return AnalysisResult()

    lock = patch('package-lock.json', '\n'.join('generated = ' + 'x'*100 for _ in range(5000)))
    assert len(lock) > 400_000
    workflow = ReviewWorkflow(analyzer=analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(lock + patch('feature.py', 'VALUE = 1'), require_human_review=False)
    assert result.status == 'completed' and called == ['feature.py']
    state = workflow.graph.get_state(workflow._config(result.thread_id)).values
    assert state['ignored_files'][0]['file_path'] == 'package-lock.json'
    assert 'package-lock.json' in result.report and 'Tệp ngoài phạm vi' in result.report
    assert result.total_files == len(result.completed_files) == 1


def test_source_larger_than_the_tool_limit_is_split_without_losing_lines():
    seen = []

    def analyze(state):
        seen.append(state['diff'])
        return AnalysisResult()

    code = '\n'.join(f'VALUE_{i} = "' + 'x'*240 + '"' for i in range(1000))
    diff = patch('large.py', code)
    assert len(diff) > 200_000
    workflow = ReviewWorkflow(analyzer=analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(diff, require_human_review=False)
    assert result.status == 'completed' and result.completed_files == ['large.py']
    assert len(seen) > 1 and sum(sum(line.startswith('+') and not line.startswith('+++')
        for line in part.splitlines()) for part in seen) == 1000


def test_prior_findings_and_all_five_sections_reach_the_next_unit():
    seen = []

    def analyze(state):
        memory = state['working_memory']
        assert set(memory) == KEYS
        seen.append(memory)
        if state['files'][0]['file_path'] == 'a.py':
            return AnalysisResult(issues=[ReviewIssue(confidence=0.8, file_path='a.py', line_number=1, category='logic',
                description='Hợp đồng được đổi ở chunk này.', suggested_fix='Đối chiếu nơi gọi.')])
        assert memory['completed_chunks']['count'] == 1
        assert memory['cross_chunk_findings'][0]['file_path'] == 'a.py'
        return AnalysisResult()

    workflow = ReviewWorkflow(analyzer=analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(patch('a.py', 'VALUE = 1') + patch('b.py', 'VALUE = 2'), require_human_review=False)
    assert result.status == 'completed' and len(seen) == 2
    state = workflow.graph.get_state(workflow._config(result.thread_id)).values
    assert set(state['working_memory']) == KEYS and state['working_memory']['completed_chunks']['count'] == 2


def test_working_memory_survives_process_recreation_without_repeating_units(tmp_path):
    called = []

    def analyze(state):
        called.append(state['files'][0]['file_path'])
        assert state['working_memory']['completed_chunks']['count'] == len(called)-1
        return AnalysisResult()

    db = str(tmp_path/'checkpoints.db')
    first = get_sqlite_checkpointer(db)
    with closing(first.conn):
        workflow = ReviewWorkflow(analyzer=analyze, retriever=lambda *_: [], checkpointer=first)
        result = workflow.start(''.join(patch(f'{letter}.py', 'VALUE = 1') for letter in 'abc'),
            thread_id='memory-resume', require_human_review=False, pause_signal=lambda s: s.get('file_index', 0) == 2)
        assert result.status == 'paused' and called == ['a.py', 'b.py']
    restored = get_sqlite_checkpointer(db)
    with closing(restored.conn):
        workflow = ReviewWorkflow(analyzer=analyze, retriever=lambda *_: [], checkpointer=restored)
        assert workflow.resume_processing('memory-resume').status == 'completed'
        assert called == ['a.py', 'b.py', 'c.py']


def test_compaction_keeps_counts_and_bounds_prompt_details():
    state = {'file_coverage': {'feature.py': {'units': [
        {'unit_id': str(i), 'coverage_status': 'full'} for i in range(100)], 'missing_context': []}},
        'issues': [{'file_path': 'feature.py', 'description': 'x'*5000} for _ in range(100)]}
    memory = compact_review_memory(state)
    assert set(memory) == KEYS and memory['completed_chunks']['count'] == 100
    assert len(memory['completed_chunks']['recent']) == 6 and len(memory['cross_chunk_findings']) == 8
    assert len(json.dumps(memory)) < 4000
