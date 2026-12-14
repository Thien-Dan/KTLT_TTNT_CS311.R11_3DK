"""Diagnose rejected plans without leaking drafts or executing target sources."""

import json
from pathlib import Path

import pytest

from agent.compressor import compress_prompt_context
from agent.config import AgentConfig
from agent.diff import split_diff
from agent.finding_evidence import numbered_patch, source_lines
from agent.impact_plan import plan_impact
from agent.review_output import AnalysisFailure
from agent.specialist_cache import SpecialistCache
from agent.state import TokenUsage
from evals.prs.make_pr import BuiltPR
from evals.run import review_pr

PATCH = 'diff --git a/producer.py b/producer.py\n--- /dev/null\n+++ b/producer.py\n@@ -0,0 +1 @@\n+value = 1\n'


def state():
    return {'thread_id': 'diagnostic', 'diff': PATCH, 'snapshot_diffs': {'producer.py': PATCH},
            'files': [{'file_path': 'producer.py'}], 'file_diffs': [PATCH], 'task_description': 'Review'}


def plan(**changes):
    return json.dumps({'summary': 'Kiểm chứng ảnh hưởng.', 'questions': [
        {'file_path': 'producer.py', 'reviewer': 'perf', 'question': 'Kiểm chứng consumer.',
         'side': 'NEW', 'line_number': 1} | changes]})


@pytest.mark.parametrize('change,field,code', [
    ({'reviewer': 'unregistered'}, 'reviewer', 'unknown_reviewer'),
    ({'file_path': 'outside.py'}, 'file_path', 'unknown_file'),
    ({'line_number': 999}, 'line_number', 'not_changed_line'),
    ({'line_number': '1'}, 'line_number', 'int_type'),
])
def test_repair_receives_rejected_draft_and_precise_diagnostic(tmp_path, change, field, code):
    calls = []
    first = plan(**change)

    def engine(messages):
        calls.append(1)
        if len(calls) == 1:
            return first, TokenUsage(prompt_tokens=3)
        assert messages[-2] == {'role': 'assistant', 'content': first}
        assert field in messages[-1]['content'] and code in messages[-1]['content']
        return plan(), TokenUsage(prompt_tokens=2)

    cfg = AgentConfig(api_key='', impact_planner=True, log_dir=str(tmp_path / 'logs'))
    result = plan_impact(state(), cfg, SpecialistCache(tmp_path / 'cache.db'), {'perf': ['logic']}, 'catalog', engine)
    assert result['model_calls'] == 2 and result['token_usage']['prompt_tokens'] == 5
    assert any(item['field'][-1] == field and item['code'] == code for item in result['diagnostics'][0]['errors'])
    logs = list((tmp_path / 'logs').glob('*.jsonl'))
    assert logs and code in logs[0].read_text(encoding='utf-8')


def test_diagnostics_do_not_store_secret_values_and_repair_draft_is_redacted(tmp_path):
    fake_secret = 'ghp_' + 'x' * 36
    calls = []

    def engine(messages):
        calls.append(1)
        if len(calls) == 1:
            return plan(file_path=fake_secret), TokenUsage(prompt_tokens=1)
        assert fake_secret not in json.dumps(messages)
        return plan(), TokenUsage(prompt_tokens=1)

    cfg = AgentConfig(api_key='', impact_planner=True, log_dir=str(tmp_path / 'logs'))
    result = plan_impact(state(), cfg, SpecialistCache(tmp_path / 'cache.db'), {'perf': ['logic']}, 'catalog', engine)
    assert fake_secret not in json.dumps(result)
    assert all(fake_secret not in path.read_text(encoding='utf-8') for path in (tmp_path / 'logs').glob('*.jsonl'))


def test_terminal_failure_exposes_both_attempts_without_raw_response(tmp_path):
    cfg = AgentConfig(api_key='', impact_planner=True, log_dir=str(tmp_path / 'logs'))
    with pytest.raises(AnalysisFailure) as caught:
        plan_impact(state(), cfg, SpecialistCache(tmp_path / 'cache.db'), {'perf': ['logic']}, 'catalog',
                    lambda _: (plan(line_number=999), TokenUsage(prompt_tokens=4)))
    assert caught.value.code == 'impact_plan_invalid'
    assert caught.value.model_calls == 2 and caught.value.token_usage.prompt_tokens == 8
    assert len(caught.value.diagnostics) == 2
    assert all(item['errors'][0]['code'] == 'not_changed_line' for item in caught.value.diagnostics)


def test_real_large01_prompt_coordinates_match_original_patch():
    raw = Path('evals/prs/LARGE01/change.patch').read_text(encoding='utf-8')
    blocks = split_diff(raw)
    assert len(blocks) == 40
    for block in blocks:
        shown = set(numbered_patch(compress_prompt_context(block, max_context_lines=2)).splitlines())
        for (side, line), text in source_lines(block, changed_only=True).items():
            assert ('+' if side == 'NEW' else '-') + str(line) + '|' + text in shown


@pytest.mark.parametrize('valid', [True, False])
def test_plan_only_pauses_before_any_unit_or_provider_fallback(tmp_path, valid):
    calls = []

    def planner(_):
        calls.append('planner')
        return plan(line_number=1 if valid else 999), TokenUsage(prompt_tokens=3)

    def forbidden(_):
        pytest.fail('Unit review must not run in plan-only probe')

    engines = dict.fromkeys(['scan', 'single', 'security', 'perf', 'style', 'test'], forbidden) | {'planner': planner}
    cfg = AgentConfig(api_key='', impact_planner=True, log_dir=str(tmp_path / 'logs'))
    pr = BuiltPR('synthetic', tmp_path, 'a' * 40, PATCH)
    result = review_pr(pr, tmp_path / 'run', cfg, engines, plan_only=True)
    assert calls == ['planner'] * (1 if valid else 2)
    assert result['status'] == ('paused' if valid else 'failed') and result['completed_files'] == []
    assert result['impact_plan']['status'] == ('planned' if valid else 'failed')
    assert result['model_call_count'] == (1 if valid else 2)
    if not valid:
        assert len(result['impact_plan']['diagnostics']) == 2
        assert result['impact_plan']['diagnostics'][0]['errors'][0]['code'] == 'not_changed_line'
