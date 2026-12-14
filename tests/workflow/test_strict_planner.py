"""Strict request shape and registry invariants; no live provider calls."""

import json
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agent.config import AgentConfig
from agent.impact_plan import (
    ImpactPlan,
    ImpactQuestion,
    impact_output_schema,
    plan_impact,
)
from agent.loop import call_provider
from agent.review_output import AnalysisFailure
from agent.runtime_budget import RuntimeBudget
from agent.specialist_cache import SpecialistCache
from evals.cost import Meter

PATCH = 'diff --git a/a.py b/a.py\n--- /dev/null\n+++ b/a.py\n@@ -0,0 +1 @@\n+value = 1\n'


def response(arguments='{}', name='emit_structured_output', native=True):
    calls = [SimpleNamespace(function=SimpleNamespace(name=name, arguments=arguments))] if native else []
    return SimpleNamespace(model='mock', choices=[SimpleNamespace(finish_reason='tool_calls',
        message=SimpleNamespace(content='{}', tool_calls=calls))],
        usage=SimpleNamespace(prompt_tokens=7, completion_tokens=2))


@given(names=st.sets(st.text(alphabet='abcxyz', min_size=1, max_size=10), min_size=1, max_size=6))
def test_schema_locks_to_actual_registry_and_snapshot(names):
    schema = impact_output_schema(['a.py', 'b.py'], {name: ['logic'] for name in names})
    question = schema['properties']['questions']['items']
    assert set(question['properties']['reviewer']['enum']) == names
    assert question['properties']['file_path']['enum'] == ['a.py', 'b.py']
    assert question['properties']['side']['enum'] == ['NEW', 'OLD']
    assert question['properties']['line_number'] == {'type': 'integer', 'minimum': 1}
    assert set(schema['required']) == set(ImpactPlan.model_fields)
    assert set(question['required']) == set(ImpactQuestion.model_fields)
    assert schema['additionalProperties'] is question['additionalProperties'] is False
    serialized = json.dumps(schema)
    assert all(keyword not in serialized for keyword in ('minLength', 'maxLength', 'minItems', 'maxItems', '$ref', 'default'))


def test_strict_transport_forces_beta_function_and_preserves_usage(monkeypatch):
    sent = {}
    schema = impact_output_schema(['a.py'], {'perf': ['logic']})
    monkeypatch.setattr('agent.loop.litellm.completion', lambda **kwargs: sent.update(kwargs) or response('{"summary":"ok","questions":[]}'))
    text, usage = call_provider(AgentConfig(api_key='synthetic', base_url='https://api.deepseek.com'),
                                [{'role': 'user', 'content': 'json'}], output_schema=schema)
    assert json.loads(text)['questions'] == []
    assert usage.total_tokens == 9
    assert sent['api_base'] == 'https://api.deepseek.com/beta'
    assert sent['tools'][0]['function']['strict'] is True
    assert sent['tools'][0]['function']['parameters'] == schema
    assert sent['tool_choice']['function']['name'] == 'emit_structured_output'
    assert 'response_format' not in sent
    assert len(sent['tools']) == 1


@pytest.mark.parametrize('native,name', [(False, 'emit_structured_output'), (True, 'wrong_function')])
def test_content_json_cannot_silently_replace_strict_envelope(monkeypatch, native, name):
    calls = []

    def fake(**_):
        calls.append(1)
        return response(native=native, name=name)

    monkeypatch.setattr('agent.loop.litellm.completion', fake)
    with pytest.raises(AnalysisFailure) as caught:
        call_provider(AgentConfig(api_key='synthetic', base_url='https://api.deepseek.com'), [],
                      output_schema=impact_output_schema(['a.py'], {'perf': ['logic']}))
    assert caught.value.code == 'strict_output_missing'
    assert caught.value.token_usage.total_tokens == 9
    assert len(calls) == 1


def test_custom_endpoint_is_not_silently_rerouted(monkeypatch):
    monkeypatch.setattr('agent.loop.litellm.completion', lambda **_: pytest.fail('Unsupported endpoint'))
    with pytest.raises(AnalysisFailure) as caught:
        call_provider(AgentConfig(api_key='synthetic', base_url='https://proxy.invalid/v1'), [],
                      output_schema=impact_output_schema(['a.py'], {'perf': ['logic']}))
    assert caught.value.code == 'strict_schema_endpoint'


def test_real_planner_path_sends_registry_enum_to_provider(monkeypatch, tmp_path):
    captured = []
    value = {'summary': 'Kiểm chứng.', 'questions': [
        {'file_path': 'a.py', 'reviewer': 'perf', 'question': 'Kiểm tra consumer.', 'line_number': 1, 'side': 'NEW'}]}

    def fake(**kwargs):
        captured.append(kwargs)
        assert kwargs['tools'][0]['function']['parameters']['properties']['questions']['items']['properties']['reviewer']['enum'] == ['perf']
        return response(json.dumps(value))

    monkeypatch.setattr('agent.loop.litellm.completion', fake)
    cfg = AgentConfig(api_key='synthetic', impact_planner=True, base_url='https://api.deepseek.com', log_dir=str(tmp_path / 'logs'))
    state = {'thread_id': 'wire', 'diff': PATCH, 'snapshot_diffs': {'a.py': PATCH},
             'files': [{'file_path': 'a.py'}], 'file_diffs': [PATCH]}
    result = plan_impact(state, cfg, SpecialistCache(tmp_path / 'cache.db'), {'perf': ['logic']}, 'catalog')
    assert len(captured) == 1 and result['model_calls'] == 1
    assert result['transport'] == 'deepseek_strict_function_beta'
    assert result['questions'][0]['reviewer'] == 'perf'


def test_schema_overhead_can_stop_before_provider():
    budget = RuntimeBudget(AgentConfig(api_key='', max_review_tokens=20, max_completion_tokens=1))
    with pytest.raises(AnalysisFailure):
        budget.invoke(lambda _: pytest.fail('Over budget'), [], overhead_tokens=100)
    assert budget.calls == 0


def test_meter_reserves_tool_schema_for_unknown_usage():
    meter = Meter(lambda **_: (_ for _ in ()).throw(TimeoutError('synthetic')), {'input': 1.0, 'output': 1.0})
    with pytest.raises(TimeoutError):
        meter(messages=[], max_tokens=10, tools=[{'schema': 'x' * 700}])
    assert meter.calls[0]['prompt_tokens'] >= 200
