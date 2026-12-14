"""Snapshot planning, durable costs and dispatch; all model engines are synthetic."""

import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from langgraph.checkpoint.memory import InMemorySaver

from agent.config import AgentConfig
from agent.finding_evidence import source_lines
from agent.impact_plan import plan_impact
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_output import AnalysisFailure
from agent.review_units import plan_review_units, unit_id
from agent.review_work import WorkDecision
from agent.specialist_cache import SpecialistCache
from agent.state import TokenUsage
from agent.workflow import AnalysisResult, ReviewWorkflow

ROLES = ('security', 'perf', 'style', 'test')


def patch(path, code='value = 1'):
    lines = code.splitlines()
    return (f'diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n'
            + ''.join('+' + line + '\n' for line in lines))


def state():
    diffs = [patch('producer.py'), patch('consumer.py', '"""Description."""')]
    return {'thread_id': 'plan', 'files': [{'file_path': 'producer.py'}, {'file_path': 'consumer.py'}],
            'file_diffs': diffs, 'snapshot_diffs': dict(zip(['producer.py', 'consumer.py'], diffs, strict=True)),
            'diff': ''.join(diffs), 'task_description': 'Review'}


def output(path='producer.py', reviewer='perf'):
    return json.dumps({'summary': 'Đối chiếu ảnh hưởng hợp đồng.', 'questions': [
        {'file_path': path, 'reviewer': reviewer, 'question': 'Kiểm chứng những consumer còn dùng hợp đồng cũ.',
         'side': 'NEW', 'line_number': 1}]})


def test_successful_plan_replays_without_another_model_call(tmp_path):
    calls = []

    def engine(messages):
        calls.append(messages)
        assert 'producer.py' in messages[1]['content'] and 'consumer.py' in messages[1]['content']
        assert 'changed producer interfaces' in messages[0]['content']
        return output(), TokenUsage(prompt_tokens=5, completion_tokens=1)

    config = AgentConfig(api_key='', impact_planner=True, console_log=False)
    cache = SpecialistCache(tmp_path / 'cache.db')
    first = plan_impact(state(), config, cache, {'perf': ['logic']}, 'catalog', engine)
    second = plan_impact(state(), config, cache, {'perf': ['logic']}, 'catalog', engine)
    assert len(calls) == 1
    assert first == second
    assert first['model_calls'] == 1 and first['token_usage']['total_tokens'] == 6
    assert set(first['work_by_unit']) == {unit_id(state()['file_diffs'][0])}


@pytest.mark.parametrize('field,value', [('file_path', '../outside.py'), ('reviewer', 'write')])
def test_plan_cannot_dispatch_outside_snapshot_or_registry_and_keeps_cost(tmp_path, field, value):
    calls = []

    def engine(_):
        calls.append(1)
        data = json.loads(output())
        data['questions'][0][field] = value
        return json.dumps(data), TokenUsage(prompt_tokens=4)

    with pytest.raises(AnalysisFailure) as caught:
        plan_impact(state(), AgentConfig(api_key='', impact_planner=True), SpecialistCache(tmp_path / 'cache.db'),
                    {'perf': ['logic']}, 'catalog', engine)
    assert caught.value.code == 'impact_plan_invalid'
    assert len(calls) == caught.value.model_calls == 2
    assert caught.value.token_usage.prompt_tokens == 8


def test_oversized_plan_input_is_not_silently_cut_and_makes_no_model_call(tmp_path):
    config = AgentConfig(api_key='', impact_planner=True, max_prompt_tokens=1)
    with pytest.raises(AnalysisFailure) as caught:
        plan_impact(state(), config, SpecialistCache(tmp_path / 'cache.db'), {'perf': ['logic']}, 'catalog',
                    lambda _: pytest.fail('Input did not fit'))
    assert caught.value.code == 'impact_plan_context_exceeded'
    assert caught.value.model_calls == 0


def test_planning_transport_interruption_keeps_attempt_for_resume(tmp_path):
    calls = []

    def engine(_):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError('synthetic transport interruption')
        return output(), TokenUsage(prompt_tokens=2)

    config = AgentConfig(api_key='', impact_planner=True)
    cache = SpecialistCache(tmp_path / 'cache.db')
    with pytest.raises(ConnectionError):
        plan_impact(state(), config, cache, {'perf': ['logic']}, 'catalog', engine)
    result = plan_impact(state(), config, cache, {'perf': ['logic']}, 'catalog', engine)
    assert len(calls) == result['model_calls'] == 2
    assert result['token_usage']['completion_tokens'] == 1600


@pytest.mark.parametrize('enabled,reverse', [(False, False), (True, False), (True, True)])
def test_global_question_reaches_owner_even_when_unit_scan_claims_full(tmp_path, monkeypatch, enabled, reverse):
    planned, reviewed = [], []

    def planner(messages):
        planned.append(messages)
        assert 'consumer.py' in messages[1]['content']
        return output(), TokenUsage(prompt_tokens=5)

    def scan(_):
        return json.dumps({'final_answer': {'coverage_status': 'full', 'issues': [], 'checked_scope': list(ROLES)}}), TokenUsage(prompt_tokens=1)

    def specialist(role):
        class Reviewer:
            rag_categories = ['logic'] if role == 'perf' else []

            def __init__(self, **kwargs):
                pass

            def __call__(self, current):
                reviewed.append((role, current['_review_work']))
                return AnalysisResult(checked_scope=[role], work_decisions=[
                    WorkDecision(task_id=item['task_id'], outcome='rejected', reason='Đã kiểm chứng dữ kiện tổng hợp.',
                                 evidence_ids=['diff:' + unit_id(current['diff'])]) for item in current['_review_work']])
        return Reviewer

    monkeypatch.setattr('agent.multi_graph.SPECIALIST_CLASSES', {role: specialist(role) for role in ROLES})
    config = AgentConfig(api_key='', impact_planner=enabled, console_log=False, log_dir=str(tmp_path / 'logs'))
    engines = {role: lambda _: pytest.fail('Synthetic reviewer must not call provider') for role in ROLES}
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path / 'cache.db'), llm_engines=engines | {'scan': scan, 'planner': planner})
    saver = InMemorySaver()
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=lambda *_: [], checkpointer=saver)
    pieces = [*state()['file_diffs'], *[patch(f'other{i}.py') for i in range(10)]]
    result = workflow.start(''.join(reversed(pieces) if reverse else pieces), thread_id='global',
                            require_human_review=False, pause_signal=(lambda value: value.get('status') == 'planned') if enabled else None)
    if enabled:
        assert result.status == 'paused'
        assert len(planned) == 1
        workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=lambda *_: [], checkpointer=saver)
        result = workflow.resume_processing('global')
    assert result.status == 'completed'
    assert len(planned) == int(enabled)
    assert len(reviewed) == int(enabled)
    if enabled:
        assert reviewed[0][0] == 'perf'
        assert 'consumer' in reviewed[0][1][0]['question']
    saved = workflow.graph.get_state(workflow._config('global')).values
    assert saved['model_call_count'] == 12 + int(enabled)
    assert saved['token_usage']['prompt_tokens'] == 12 + 5 * int(enabled)


@pytest.mark.parametrize('engines', [{}, {'planner': None}, {'scan': None}])
def test_mocked_planner_never_falls_back_to_live_provider(tmp_path, monkeypatch, engines):
    monkeypatch.setattr('agent.impact_plan.call_provider', lambda *_: pytest.fail('Unexpected live provider'))
    config = AgentConfig(api_key='mock-not-real', impact_planner=True, log_dir=str(tmp_path / 'logs'))
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path / 'cache.db'), llm_engines=engines)
    with pytest.raises(AnalysisFailure) as caught:
        orch.plan_review(state())
    assert caught.value.code == 'impact_plan_unavailable'


@pytest.mark.parametrize('engines', [{}, {'security': None}])
def test_empty_injected_scan_engines_never_call_provider(tmp_path, monkeypatch, engines):
    monkeypatch.setattr('agent.loop.call_provider', lambda *_: pytest.fail('Unexpected live provider'))
    config = AgentConfig(api_key='mock-not-real', impact_planner=False, log_dir=str(tmp_path / 'logs'))
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path / 'cache.db'), llm_engines=engines)
    with pytest.raises(AnalysisFailure) as caught:
        orch.analyze(dict(state(), review_pass='scan'))
    assert caught.value.code == 'specialist_engine_missing'


def test_invalid_plan_stops_before_unit_review_and_exposes_spent_usage(tmp_path):
    def wrong(_):
        value = json.loads(output())
        value['questions'][0]['line_number'] = 999
        return json.dumps(value), TokenUsage(prompt_tokens=5)

    def unexpected(_):
        pytest.fail('No semantic work may execute an invalid plan')

    config = AgentConfig(api_key='', impact_planner=True, log_dir=str(tmp_path / 'logs'))
    engines = dict.fromkeys([*ROLES, 'scan'], unexpected) | {'planner': wrong}
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path / 'cache.db'), llm_engines=engines)
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(patch('producer.py'), thread_id='invalid-plan', require_human_review=False)
    saved = workflow.graph.get_state(workflow._config('invalid-plan')).values
    assert result.status == 'failed'
    assert saved['model_call_count'] == 2 and saved['token_usage']['prompt_tokens'] == 10
    assert saved['impact_plan']['error_code'] == 'impact_plan_invalid'


def test_planner_honors_call_budget_before_provider(tmp_path):
    config = AgentConfig(api_key='', impact_planner=True, max_review_model_calls=0)
    with pytest.raises(AnalysisFailure) as caught:
        plan_impact(state(), config, SpecialistCache(tmp_path / 'cache.db'), {'perf': ['logic']}, 'catalog',
                    lambda _: pytest.fail('Budget exhausted'))
    assert caught.value.code == 'review_budget_exceeded'
    assert caught.value.model_calls == 0


def test_pause_between_invalid_plan_and_repair_does_not_make_extra_call(tmp_path):
    paused, calls = False, 0

    def engine(_):
        nonlocal paused, calls
        calls += 1
        if calls == 1:
            paused = True
            return '{}', TokenUsage(prompt_tokens=4)
        return output(), TokenUsage(prompt_tokens=2)

    current = dict(state(), _should_pause=lambda: paused)
    config = AgentConfig(api_key='', impact_planner=True)
    cache = SpecialistCache(tmp_path / 'cache.db')
    with pytest.raises(ConnectionError):
        plan_impact(current, config, cache, {'perf': ['logic']}, 'catalog', engine)
    assert calls == 1
    paused = False
    result = plan_impact(current, config, cache, {'perf': ['logic']}, 'catalog', engine)
    assert calls == result['model_calls'] == 2
    assert result['token_usage']['prompt_tokens'] == 6


def test_planner_flag_cannot_change_mid_review(tmp_path):
    config = AgentConfig(api_key='', impact_planner=False, log_dir=str(tmp_path / 'logs'))
    saver = InMemorySaver()
    workflow = ReviewWorkflow(config=config, analyzer=lambda _: AnalysisResult(), retriever=lambda *_: [], checkpointer=saver)
    workflow.start(patch('feature.py'), thread_id='profile', require_human_review=False,
                   pause_signal=lambda value: value.get('status') == 'extracted')
    other = ReviewWorkflow(config=replace(config, impact_planner=True), analyzer=lambda _: AnalysisResult(),
                           retriever=lambda *_: [], checkpointer=saver)
    result = other.resume_processing('profile')
    assert result.status == 'failed' and 'planner' in result.error


@settings(max_examples=12, deadline=None)
@given(count=st.integers(min_value=20, max_value=80), width=st.integers(min_value=20, max_value=70))
def test_question_is_bound_to_its_changed_line_not_first_chunk(count, width):
    diff = patch('producer.py', '\n'.join(f'value_{i} = "' + 'x' * width + '"' for i in range(count)))
    chunks = plan_review_units(diff, max_chars=2000)
    current = state()
    current.update(files=[{'file_path': 'producer.py'} for _ in chunks], file_diffs=chunks,
                   snapshot_diffs={'producer.py': diff}, diff=diff)
    value = json.loads(output())
    value['questions'][0]['line_number'] = count
    expected = next(unit_id(chunk) for chunk in chunks if ('NEW', count) in source_lines(chunk, changed_only=True))
    with TemporaryDirectory() as directory:
        result = plan_impact(current, AgentConfig(api_key='', impact_planner=True),
                             SpecialistCache(Path(directory) / 'cache.db'), {'perf': ['logic']}, 'catalog',
                             lambda _: (json.dumps(value), TokenUsage(prompt_tokens=1)))
    assert set(result['work_by_unit']) == {expected}
