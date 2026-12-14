"""Reproduce a verified caller reported on an unchanged line."""
import json

import pytest

from agent.config import AgentConfig
from agent.finding_evidence import anchor_registry
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_output import AnalysisFailure
from agent.review_units import unit_id
from agent.review_work import verification_work
from agent.state import TokenUsage
from agent.workflow import ReActAnalyzer

PATCH = 'diff --git a/api.py b/api.py\n--- a/api.py\n+++ b/api.py\n@@ -7,2 +7,3 @@\n-def put(x):\n+def put(x, y):\n+\n     pass\n'
WORK = [{'reviewer': 'perf', 'question': 'Check callers'}]


def state(patch=PATCH):
    return {'thread_id': 'demo', 'diff': patch, 'files': [{'file_path': 'api.py'}],
            'task_description': 'Review', '_review_work': verification_work(WORK, unit_id(patch), ['perf'])}


def output(confirmed=True):
    issue = {'file_path': 'consumer.py', 'line_number': 91, 'side': 'NEW', 'anchor_excerpt': 'put(1)',
             'severity': 'major', 'category': 'logic', 'confidence': 0.9, 'description': 'consumer.py:91 thiếu y.',
             'citations': [], 'suggested_fix': 'Cập nhật caller.', 'suggestion': 'put(1, 2)'}
    return json.dumps({'final_answer': {'coverage_status': 'full', 'checked_scope': ['perf'],
        'issues': [issue] if confirmed else [], 'verification': {'outcome': 'confirmed' if confirmed else 'rejected',
        'reason': 'Đối chiếu caller', 'evidence_ids': ['diff:' + unit_id(PATCH)]}}})


@pytest.mark.parametrize('choice', ['+7', '-7', '+8', '+9', 'unresolved', None])
def test_last_turn_repair_is_bounded_and_unit_scoped(tmp_path, choice):
    calls = []

    def engine(messages):
        calls.append(messages)
        if len(calls) == 1:
            return output(), TokenUsage(prompt_tokens=4)
        data = json.loads(messages[-1]['content'])
        assert data['file'] == 'api.py'
        assert set(data['changed_lines']) == {'+7', '-7'}
        assert 'consumer.py' in data['draft']['issues'][0]['description']
        return json.dumps({'issue_0': choice}), TokenUsage(prompt_tokens=3)

    cfg = AgentConfig(api_key='', max_iterations=1, console_log=False, log_dir=str(tmp_path))
    result = ReActAnalyzer(cfg, llm_engine=engine)(state())
    assert result.model_calls == len(calls) == 2 and result.token_usage.prompt_tokens == 7
    if choice in anchor_registry(PATCH):
        issue, = result.issues
        assert result.complete and issue.file_path == 'api.py' and issue.line_number == 7
        assert issue.side == ('OLD' if choice == '-7' else 'NEW')
        assert issue.suggestion is None and 'consumer.py' in issue.description
    else:
        assert not result.complete and not result.issues and result.work_decisions[0].outcome == 'unresolved'


@pytest.mark.parametrize('choice', ['+20', '+91', 'unresolved'])
def test_ambiguous_excerpt_needs_explicit_changed_line(tmp_path, choice):
    patch = ('diff --git a/api.py b/api.py\n--- a/api.py\n+++ b/api.py\n'
             '@@ -7 +7 @@\n-put(1, 2)\n+put(1)\n@@ -20 +20 @@\n-put(1, 3)\n+put(1)\n')
    draft = json.loads(output())['final_answer']
    draft['issues'][0]['file_path'] = 'api.py'
    draft['verification']['evidence_ids'] = ['diff:' + unit_id(patch)]
    replies = iter([json.dumps({'final_answer': draft}), json.dumps({'issue_0': choice})])
    cfg = AgentConfig(api_key='', max_iterations=1, console_log=False, log_dir=str(tmp_path))
    result = ReActAnalyzer(cfg, llm_engine=lambda _: (next(replies), TokenUsage()))(state(patch))
    assert result.model_calls == 2
    if choice == '+20':
        assert result.complete and [(i.side, i.line_number) for i in result.issues] == [('NEW', 20)]
    else:
        assert not result.complete and not result.issues and result.work_decisions[0].outcome == 'unresolved'


def test_repair_respects_shared_budget(tmp_path):
    cfg = AgentConfig(api_key='', max_iterations=1, max_review_model_calls=1, console_log=False, log_dir=str(tmp_path))
    with pytest.raises(AnalysisFailure, match='review_budget_exceeded') as caught:
        ReActAnalyzer(cfg, llm_engine=lambda _: (output(), TokenUsage(prompt_tokens=7)))(state())
    assert caught.value.model_calls == 1 and caught.value.token_usage.prompt_tokens == 7


@pytest.mark.parametrize('limit', [2, 3])
def test_schema_then_anchor_repair_share_only_global_budget(tmp_path, limit):
    invalid = json.loads(output())
    invalid['final_answer']['issues'] = []
    replies = iter([json.dumps(invalid), output(), '{"issue_0":"+7"}'])
    cfg = AgentConfig(api_key='', max_iterations=1, max_review_model_calls=limit, log_dir=str(tmp_path))
    analyzer = ReActAnalyzer(cfg, llm_engine=lambda _: (next(replies), TokenUsage(prompt_tokens=2)))
    if limit == 2:
        with pytest.raises(AnalysisFailure, match='review_budget_exceeded') as caught:
            analyzer(state())
        assert caught.value.model_calls == 2 and caught.value.token_usage.total_tokens == 4
    else:
        result = analyzer(state())
        assert result.complete and result.model_calls == 3 and result.token_usage.total_tokens == 6
        assert [(i.file_path, i.line_number) for i in result.issues] == [('api.py', 7)]


def test_anchor_repair_can_reference_a_prior_producer_without_duplicate(tmp_path):
    producer = PATCH.replace('api.py', 'producer.py')
    owner = unit_id(producer)
    cfg = AgentConfig(api_key='', max_iterations=1, log_dir=str(tmp_path))
    calls = []

    def perf(messages):
        calls.append(messages)
        if len(calls) == 1:
            return output(), TokenUsage()
        data = json.loads(messages[-1]['content'])
        assert data['prior_findings']['existing']['evidence_id'] == f'diff:{owner}:+7'
        return '{"issue_0":"existing"}', TokenUsage()

    engines = {'perf': perf, 'security': lambda _: ('{"final_answer":{"coverage_status":"full","issues":[]}}', TokenUsage())}
    orch = MultiAgentOrchestrator(cfg, db_path=str(tmp_path / 'cache.db'), llm_engines=engines)
    current = state()
    current.pop('_review_work')
    current.update(review_pass='deep', file_diffs=[producer, PATCH], _planned_questions=WORK,
                   anchor_owners={'producer.py': {'+7': owner}},
                   issues=[{'file_path': 'producer.py', 'line_number': 7, 'category': 'logic', 'side': 'NEW',
                            'finding_id': 'existing', 'origin_unit_id': owner, 'description': 'Missing argument'}],
                   _previous_unit_cost={'roles': {'scan': {'checked_scope': ['perf', 'style', 'security', 'test']}}})
    result = orch.analyze(current)
    assert result.complete and not result.issues and len(calls) == 2
    decision = result.role_coverage['perf']['work'][0]['decision']
    assert decision['outcome'] == 'already_reported' and decision['finding_id'] == 'existing'


def test_repaired_finding_survives_unrelated_empty_result(tmp_path):
    replies = iter([output(), '{"issue_0":"+7"}', output(False)])
    engines = {'perf': lambda _: (next(replies), TokenUsage(prompt_tokens=3)),
               'security': lambda _: ('{"final_answer":{"coverage_status":"full","issues":[]}}', TokenUsage())}
    cfg = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path))
    orch = MultiAgentOrchestrator(cfg, db_path=str(tmp_path / 'cache.db'), llm_engines=engines)
    current = dict(state(), review_pass='deep', _planned_questions=[*WORK, {'reviewer': 'perf', 'question': 'Check cost'}],
                   _previous_unit_cost={'roles': {'scan': {'checked_scope': ['perf', 'style', 'security', 'test']}}})
    current.pop('_review_work')
    result = orch.analyze(current)
    assert result.complete and result.token_usage.prompt_tokens == 9
    assert [(i.file_path, i.line_number) for i in result.issues] == [('api.py', 7)]
