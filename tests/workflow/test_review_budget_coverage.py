"""Synthetic regressions for mixed commits and budget/coverage failure paths."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.config import AgentConfig
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_output import AnalysisFailure, parse_review_output
from agent.review_policy import display_scope, unit_iteration_allowance
from agent.runtime_budget import RuntimeBudget
from agent.state import ReviewIssue, TokenUsage
from agent.workflow import AnalysisResult, ReviewWorkflow


def patch(path):
    return f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old = 1\n+new = 2\n'


def workflow(analyzer):
    return ReviewWorkflow(analyzer=analyzer, retriever=lambda *_: [], checkpointer=InMemorySaver())


@pytest.mark.parametrize('path', ['logo.PNG', 'icon.svg'])
def test_ignored_files_never_reach_analysis_or_missing_coverage(path):
    seen = []
    def analyze(state):
        seen.append(state['files'][0]['file_path'])
        return AnalysisResult()
    w = workflow(analyze)
    result = w.start(patch(path) + patch('app.py'), thread_id='ignored', require_human_review=False)
    state = w.graph.get_state(w._config('ignored')).values
    assert result.status == 'completed' and result.total_files == 1
    assert seen == ['app.py'] and state['skipped_files'] == []
    assert path not in result.report


def test_excluded_only_commit_makes_no_model_calls():
    result = workflow(lambda _: pytest.fail('Excluded file reached analyzer')).start(
        patch('logo.png'), require_human_review=False, continue_on_file_error=True)
    assert result.status == 'completed' and result.total_files == 0


def test_mode_only_source_change_is_not_silently_ignored():
    metadata = 'diff --git a/app.py b/app.py\nold mode 100644\nnew mode 100755\n'
    w = workflow(lambda _: AnalysisResult())
    result = w.start(metadata+patch('other.py'), thread_id='metadata', require_human_review=False)
    state = w.graph.get_state(w._config('metadata')).values
    assert result.status == 'incomplete' and result.total_files == 2
    assert state['skipped_files'][0]['file_path'] == 'app.py'


def test_old_checkpoint_display_excludes_init_and_images_without_mutating_it():
    state = {'files': [{'file_path': 'app.py'}], 'skipped_files': [
        {'file_path': 'logo.png', 'reason': 'Binary'},
        {'file_path': 'pkg/__init__.py', 'reason': 'Metadata'},
        {'file_path': 'broken.py', 'reason': 'Failure'}], 'analysis_complete': False}
    shown = display_scope(state)
    assert [item['file_path'] for item in shown['skipped_files']] == ['pkg/__init__.py', 'broken.py']
    assert len(state['skipped_files']) == 3 and shown['analysis_complete'] is False


def test_budget_stop_preserves_cause_and_does_not_attempt_remaining_files():
    seen = []
    def analyze(state):
        path = state['files'][0]['file_path']
        seen.append(path)
        if path == 'b.py':
            error = AnalysisFailure('review_budget_exceeded', 'Đã hết ngân sách token.')
            error.model_calls = 0
            raise error
        return AnalysisResult()
    w = workflow(analyze)
    result = w.start(patch('README.md') + patch('.gitignore') + patch('a.py') + patch('b.py') + patch('c.py'),
                     thread_id='budget', require_human_review=False, continue_on_file_error=True)
    state = w.graph.get_state(w._config('budget')).values
    assert seen == ['a.py', 'b.py']
    assert result.status == 'incomplete' and result.total_files == 5
    assert result.attempted_files == ['a.py', 'b.py']
    assert 'review_budget_exceeded' in result.error
    assert state['file_coverage']['c.py']['units'][0]['execution_status'] == 'deferred'
    assert '0/1 phần' in result.report and 'ngân sách' in result.report


def test_partial_specialists_keep_results_when_another_role_hits_budget(tmp_path, monkeypatch):
    class Specialist:
        def __init__(self, **kwargs):
            pass
        def __call__(self, state):
            if state['thread_id'].endswith('_style'):
                raise AnalysisFailure('review_budget_exceeded', 'Đã hết ngân sách token.')
            return AnalysisResult(summary='Đã kiểm tra', checked_scope=['assigned'])
    monkeypatch.setattr('agent.multi_graph.SPECIALIST_CLASSES', dict.fromkeys(('security', 'perf', 'style', 'test'), Specialist))
    orchestrator = MultiAgentOrchestrator(config=AgentConfig(console_log=False), db_path=str(tmp_path/'roles.db'))
    w = workflow(orchestrator.analyze)
    result = w.start(patch('a.py')+patch('b.py'), thread_id='partial', require_human_review=False)
    assert result.status == 'incomplete'
    unit = result.file_coverage['a.py']['units'][0]
    assert unit['roles']['security']['coverage_status'] == 'full'
    assert unit['roles']['style']['error_code'] == 'review_budget_exceeded'
    assert result.attempted_files == ['a.py']


def test_all_specialists_budget_failure_is_not_masked(tmp_path):
    config = replace(AgentConfig(console_log=False), max_review_model_calls=0)
    engines = dict.fromkeys(('security', 'perf', 'style', 'test'), lambda _: pytest.fail('Budget exhausted before API'))
    orch = MultiAgentOrchestrator(config=config, db_path=str(tmp_path/'roles.db'), llm_engines=engines)
    w = workflow(orch.analyze)
    result = w.start(patch('a.py')+patch('b.py'), require_human_review=False, continue_on_file_error=True)
    assert 'review_budget_exceeded' in result.error and 'specialist_failed' not in result.error
    assert result.attempted_files == ['a.py']


def test_turns_are_shared_across_remaining_units():
    config = replace(AgentConfig(), max_review_model_calls=90, max_iterations=6)
    state = {'diff': patch('a.py'), 'file_diffs': [patch(f'{i}.py') for i in range(15)]}
    assert unit_iteration_allowance(state, config, used_calls=0) == 1
    state['file_index'] = 14
    assert unit_iteration_allowance(state, config, used_calls=60) == 6
    assert unit_iteration_allowance(state, config, used_calls=89) == 1


def test_configuration_change_cannot_erase_previous_unit_costs(tmp_path, monkeypatch):
    class Specialist:
        def __init__(self, **kwargs):
            pass
        def __call__(self, state):
            state['_budget'].invoke(lambda _: ('', TokenUsage(prompt_tokens=5)), [])
            return AnalysisResult(complete=False, model_calls=1, token_usage=TokenUsage(prompt_tokens=5))
    monkeypatch.setattr('agent.multi_graph.SPECIALIST_CLASSES', dict.fromkeys(('security', 'perf', 'style', 'test'), Specialist))
    orch = MultiAgentOrchestrator(config=replace(AgentConfig(console_log=False), max_review_model_calls=3),
                                  db_path=str(tmp_path/'roles.db'))
    w = workflow(orch.analyze)
    w.start(patch('a.py'), thread_id='config-change', require_human_review=False)
    # A new output limit creates a new cache key; historical billing still counts.
    orch.config = replace(orch.config, max_completion_tokens=2048)
    result = w.retry_incomplete('config-change')
    state = w.graph.get_state(w._config('config-change')).values
    assert 'review_budget_exceeded' in result.error
    assert state['model_call_count'] == 3 and state['token_usage']['total_tokens'] == 15


def test_cache_history_survives_interruption_before_parent_checkpoint(tmp_path):
    from agent.specialist_cache import SpecialistCache
    cache = SpecialistCache(tmp_path/'history.db')
    previous = {'model_calls': 3, 'token_usage': {'prompt_tokens': 15}, 'processing_ms': 100}
    cache.ensure_cost_floor('new-config', previous)
    cache.attempt('new-config', 'style', TokenUsage(prompt_tokens=5), 1, 20)
    # Simulate resume with the old parent checkpoint after a transient failure.
    cache = SpecialistCache(tmp_path/'history.db')
    cache.ensure_cost_floor('new-config', previous)
    assert cache.costs('new-config') == (20, 0, 4)
    assert cache.duration('new-config') == 120


def test_schema_root_cause_survives_specialist_and_workflow_wrappers(tmp_path):
    def invalid(_):
        return json.dumps({'final_answer': {'coverage_status': 'done', 'issues': []}}), TokenUsage(prompt_tokens=5)
    config = AgentConfig(console_log=False, log_dir=str(tmp_path/'logs'))
    orch = MultiAgentOrchestrator(config=config, db_path=str(tmp_path/'roles.db'),
                                  llm_engines=dict.fromkeys(('security', 'perf', 'style', 'test'), invalid))
    result = workflow(orch.analyze).start(patch('app.py'), require_human_review=False)
    assert result.status == 'failed'
    assert 'invalid_review_schema' in result.error and 'coverage_status' in result.error
    assert 'severity' not in result.error


def test_parallel_calls_reserve_completion_allowance():
    config = replace(AgentConfig(), max_review_tokens=150, max_completion_tokens=100)
    budget = RuntimeBudget(config)
    entered, release = threading.Event(), threading.Event()
    def slow(_):
        entered.set()
        assert release.wait(5)
        return '', TokenUsage(completion_tokens=100)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(budget.invoke, slow, [])
        assert entered.wait(5)
        try:
            with pytest.raises(AnalysisFailure, match='review_budget_exceeded'):
                budget.invoke(lambda _: pytest.fail('Concurrent overcommit'), [])
        finally:
            release.set()
        first.result()
    assert budget.reserved == 0 and budget.tokens == 100


def test_retry_keeps_costs_of_other_pending_units_and_never_resets_budget(tmp_path, monkeypatch):
    calls = []
    class Specialist:
        def __init__(self, **kwargs):
            pass
        def __call__(self, state):
            def engine(_):
                calls.append(state['thread_id'])
                return '', TokenUsage(prompt_tokens=5)
            try:
                state['_budget'].invoke(engine, [])
            except AnalysisFailure as error:
                error.model_calls = 0
                raise
            return AnalysisResult(complete=False, model_calls=1, token_usage=TokenUsage(prompt_tokens=5))
    monkeypatch.setattr('agent.multi_graph.SPECIALIST_CLASSES', dict.fromkeys(('security', 'perf', 'style', 'test'), Specialist))
    config = replace(AgentConfig(console_log=False), max_review_model_calls=7)
    orch = MultiAgentOrchestrator(config=config, db_path=str(tmp_path/'roles.db'))
    w = workflow(orch.analyze)
    w.start(patch('a.py')+patch('b.py'), thread_id='retry-budget', require_human_review=False)
    assert len(calls) == config.max_review_model_calls
    w.retry_incomplete('retry-budget')
    state = w.graph.get_state(w._config('retry-budget')).values
    assert len(calls) == 7 and state['model_call_count'] == 7
    assert state['token_usage']['total_tokens'] == 35
    assert state['file_coverage']['b.py']['units'][0]['model_calls'] == 3
    w.retry_incomplete('retry-budget')
    state = w.graph.get_state(w._config('retry-budget')).values
    assert len(calls) == 7 and state['token_usage']['total_tokens'] == 35


def test_budget_stop_during_retry_keeps_findings_of_units_not_retried():
    from tools.rag_tools import KnowledgeRetrieverTool
    rule = KnowledgeRetrieverTool().lookup('CWE-89')
    counts = {}
    def analyze(state):
        path = state['files'][0]['file_path']
        counts[path] = counts.get(path, 0) + 1
        if counts[path] > 1:
            raise AnalysisFailure('review_budget_exceeded', 'Đã hết ngân sách token.')
        return AnalysisResult(complete=False, knowledge=[rule], issues=[ReviewIssue(confidence=0.8, 
            file_path=path, line_number=1, description='Phát hiện đã lưu', citations=[rule])])
    w = workflow(analyze)
    original = w.start(patch('a.py')+patch('b.py'), thread_id='keep-findings', require_human_review=False)
    retried = w.retry_incomplete('keep-findings')
    assert len(original.issues) == 2
    assert retried.issues == original.issues
    assert counts == {'a.py': 2, 'b.py': 1}


@pytest.mark.parametrize(('payload', 'expected'), [
    ({'issues': []}, 'Thiếu coverage_status'),
    ({'complete': True, 'issues': [], 'coverage_status': 'not_applicable'}, 'checked_scope không rỗng'),
])
def test_coverage_validation_feedback_names_actual_invariant(payload, expected):
    with pytest.raises(AnalysisFailure) as error:
        parse_review_output(json.dumps(payload))
    assert expected in str(error.value)
    assert 'severity' not in str(error.value)
