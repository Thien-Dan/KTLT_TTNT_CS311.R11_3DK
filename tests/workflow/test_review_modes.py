"""Real parser/loop regressions for mode confusion observed in the live trace."""

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st
from langgraph.checkpoint.memory import InMemorySaver

from agent.config import AgentConfig
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_output import AnalysisFailure, final_schema, parse_review_output
from agent.review_units import unit_id
from agent.review_work import VerificationResult, check_reference, verification_work
from agent.runtime_budget import RuntimeBudget
from agent.state import TokenUsage
from agent.workflow import ReActAnalyzer, ReviewWorkflow

ROLES = ('security', 'perf', 'style', 'test')


@given(jobs=st.integers(1, 20), pending=st.integers(0, 100))
def test_scheduling_does_not_grow_when_work_increases(jobs, pending):
    budget = RuntimeBudget(AgentConfig(max_iterations=6, max_review_model_calls=50), used_calls=5, used_tokens=5000)
    assert 1 <= budget.turns(jobs + 1, pending + 1) <= budget.turns(jobs, pending) <= 6


@pytest.mark.parametrize('mode', ['scan', 'review', 'verify'])
def test_strict_synthesis_contract(mode):
    schema = final_schema(mode)
    body = schema['properties']['final_answer']
    assert ('verification' in body['required']) == (mode == 'verify')
    assert set(body['required']) == set(body['properties'])
    assert 'action' not in body['properties'] and not body['additionalProperties']
    assert '$ref' not in json.dumps(schema)


def test_transfer_uses_registered_roles_only():
    body = final_schema('verify', ['perf', 'test'])['properties']['final_answer']
    assert body['properties']['verification']['properties']['target_reviewer']['enum'] == ['', 'perf', 'test']
    decision = VerificationResult(outcome='redirected', reason='Runtime contract', target_path='api.py',
                                  target_anchor='+7', evidence_ids=['diff:current'], target_reviewer='perf')
    owners = {'api.py': {'+7': 'current', '+8': 'other'}}
    check_reference(decision, {}, owners, 'current', 'test', {}, ['perf', 'test'])
    for change in [{'target_reviewer': 'test'}, {'target_reviewer': 'unknown'}, {'target_reviewer': 'style'},
                   {'outcome': 'rejected'}, {'target_anchor': '+8'}, {'evidence_ids': []}]:
        with pytest.raises(ValueError):
            check_reference(decision.model_copy(update=change), {}, owners, 'current', 'test', {}, ['perf', 'test'])


def test_misassigned_confirmation_repairs_to_transfer_and_cannot_bounce(tmp_path):
    uid = unit_id(PATCH)
    work = verification_work([{'reviewer': 'test', 'question': 'Check runtime'}], uid, ROLES)
    request = {'thread_id': 'redirect', 'diff': PATCH, 'files': [{'file_path': 'feature.py'}],
               'task_description': 'Review', '_review_work': work, 'anchor_owners': {'feature.py': {'+1': uid}}}
    result = json.loads(response('verify'))
    result['final_answer']['verification'].update(outcome='redirected', target_reviewer='perf',
                                                  target_path='feature.py', target_anchor='+1')
    bad = json.loads(response('verify'))
    bad['final_answer']['verification']['outcome'] = 'confirmed'
    replies = iter([json.dumps(bad), json.dumps(result)])
    cfg = AgentConfig(api_key='', max_iterations=2, log_dir=str(tmp_path))
    fixed = ReActAnalyzer(cfg, llm_engine=lambda _: (next(replies), TokenUsage()))(request)
    assert fixed.work_decisions[0].target_reviewer == 'perf' and not fixed.issues
    with pytest.raises(AnalysisFailure, match='invalid_review_output'):
        ReActAnalyzer(cfg, llm_engine=lambda _: (json.dumps(result), TokenUsage()))(
            dict(request, thread_id='bounce', reconciling=True))


@pytest.mark.parametrize('turns', [1, 5])
def test_confirmed_without_issue_at_last_step_repairs_once(tmp_path, monkeypatch, turns):
    calls = []

    def provider(config, messages, *, output_schema=None):
        calls.append(output_schema)
        data = json.loads(response('verify'))
        if len(calls) == 1:
            data['final_answer']['verification']['outcome'] = 'confirmed'
        else:
            assert 'invalid_review_work' in messages[-1]['content']
        return json.dumps(data), TokenUsage(prompt_tokens=5)

    monkeypatch.setattr('agent.loop.call_provider', provider)
    cfg = AgentConfig(api_key='synthetic', impact_planner=True, max_iterations=turns, log_dir=str(tmp_path))
    work = verification_work([{'reviewer': 'perf', 'question': 'Check consumer'}], unit_id(PATCH), ROLES)
    result = ReActAnalyzer(cfg)({'thread_id': 'fix', 'diff': PATCH, 'files': [{'file_path': 'feature.py'}],
                                 'task_description': 'Review', '_review_work': work})
    assert calls == [final_schema('verify') if turns == 1 else None, final_schema('verify')]
    assert result.token_usage.total_tokens == 10
    assert result.complete and not result.issues and result.work_decisions[0].outcome == 'rejected'


def test_transfer_options_only_include_supported_foreign_lines(tmp_path):
    work = verification_work([{'reviewer': 'perf', 'question': 'Check consumer'}], unit_id(PATCH), ROLES)
    pages = {'page': {'kind': 'source', 'file_path': 'lib.py', 'lines': [{'line': 7}, {'line': 9}]},
             'cut': {'kind': 'source', 'file_path': 'lib.py', 'lines': [{'line': 11}], 'truncated': True}}

    def model(messages):
        options = json.loads(messages[-1]['content'].splitlines()[-1])
        assert options == [{'target_path': 'lib.py', 'target_anchor': '+7', 'evidence_id': 'page'}]
        value = json.loads(response('verify', ['page']))
        value['final_answer']['verification'].update(outcome='redirected', target_path='lib.py', target_anchor='+7')
        return json.dumps(value), TokenUsage()

    cfg = AgentConfig(api_key='', max_iterations=1, log_dir=str(tmp_path))
    result = ReActAnalyzer(cfg, llm_engine=model)({
        'thread_id': 'transfer', 'diff': PATCH, 'files': [{'file_path': 'feature.py'}],
        'task_description': 'Review', '_review_work': work, '_review_evidence': pages,
        'anchor_owners': {'lib.py': {'+7': 'owner', '+9': unit_id(PATCH), '+11': 'other', '+12': 'other'}}})
    assert result.work_decisions[0].outcome == 'redirected' and not result.issues


@pytest.mark.parametrize('outcome', ['already_reported', 'contested', 'redirected'])
def test_reference_requires_owner_line_and_evidence(outcome):
    d = VerificationResult(outcome=outcome, reason='Checked caller', target_path='api.py', target_anchor='+7',
                           finding_id='' if outcome == 'redirected' else 'known', evidence_ids=['source'])
    known = {'known': {'file_path': 'api.py', 'category': 'logic', 'anchor': '+7', 'origin_unit_id': 'target'}}
    pages = {'source': {'file_path': 'api.py', 'kind': 'source', 'lines': [{'line': 7}]}}
    owners = {'api.py': {'+7': 'target'}}
    check_reference(d, known, owners, 'current', 'perf', pages)
    if outcome == 'contested':
        with pytest.raises(ValueError):
            check_reference(d, {'known': dict(known['known'], evidence_id='source')}, owners, 'current', 'perf', pages)
    for change in [{'target_anchor': '-7'}, {'finding_id': 'invented'}, {'evidence_ids': ['foreign']}]:
        with pytest.raises(ValueError):
            check_reference(d.model_copy(update=change), known, owners, 'current', 'perf', pages)
    with pytest.raises(ValueError):
        check_reference(d, known, owners, 'current', 'perf', {})


PATCH = 'diff --git a/feature.py b/feature.py\n--- /dev/null\n+++ b/feature.py\n@@ -0,0 +1 @@\n+value = 1\n'


def response(mode, evidence=None):
    output = {'coverage_status': 'full', 'issues': [], 'checked_scope': list(ROLES), 'followups': []}
    if mode == 'verify':
        output['verification'] = {'outcome': 'rejected', 'reason': 'Không có lỗi trong bằng chứng đã xem.',
                                  'evidence_ids': evidence if evidence is not None else ['diff:' + unit_id(PATCH)]}
    return json.dumps({'final_answer': output})


@given(mode=st.sampled_from(['scan', 'review']), identity=st.text(alphabet='abc012', min_size=1, max_size=40))
def test_no_task_mode_never_accepts_model_owned_decisions(mode, identity):
    output = json.loads(response(mode))
    output['final_answer']['work_decisions'] = [
        {'task_id': identity, 'outcome': 'rejected', 'reason': 'Claim', 'evidence_ids': []}]
    with pytest.raises(AnalysisFailure) as caught:
        parse_review_output(json.dumps(output['final_answer']), mode=mode)
    assert caught.value.code == 'invalid_review_mode'
    assert 'MODE=' + mode in str(caught.value)


@pytest.mark.parametrize('mode', ['scan', 'review'])
def test_verification_result_requires_an_assigned_concern(mode):
    with pytest.raises(AnalysisFailure):
        parse_review_output(json.dumps(json.loads(response('verify'))['final_answer']), mode=mode)


@pytest.mark.parametrize('mode', ['scan', 'review', 'verify'])
def test_loop_repairs_wrong_mode_and_backend_binds_identity(tmp_path, mode):
    work = verification_work([{'reviewer': 'perf', 'question': 'Verify current concern'}], unit_id(PATCH), ROLES)
    calls = []

    def engine(messages):
        calls.append(messages)
        assert 'MODE=' + mode in messages[0]['content']
        assert work[0]['task_id'] not in messages[1]['content']
        if len(calls) == 1:
            invalid = json.loads(response('review'))
            invalid['final_answer']['work_decisions'] = [
                {'task_id': 'foreign-id', 'outcome': 'rejected', 'reason': 'Claim', 'evidence_ids': []}]
            return json.dumps(invalid), TokenUsage(prompt_tokens=3)
        assert 'invalid_review_mode' in messages[1]['content']
        return response(mode), TokenUsage(prompt_tokens=3)

    analyzer = ReActAnalyzer(AgentConfig(api_key='', console_log=False, max_iterations=2,
                                        log_dir=str(tmp_path / 'logs')), llm_engine=engine)
    state = {'thread_id': mode, 'diff': PATCH, 'files': [{'file_path': 'feature.py'}],
             'task_description': 'Review', 'review_pass': 'scan' if mode == 'scan' else 'direct',
             '_review_work': work if mode == 'verify' else []}
    result = analyzer(state)
    assert result.complete and result.model_calls == 2
    assert result.token_usage.prompt_tokens == 6
    if mode == 'verify':
        assert result.work_decisions[0].task_id == work[0]['task_id']
        assert result.work_decisions[0].outcome == 'rejected'
    else:
        assert result.work_decisions == []


@pytest.mark.parametrize('evidence', [[], ['source:invented']])
def test_single_concern_still_rejects_missing_or_invented_proof(tmp_path, evidence):
    work = verification_work([{'reviewer': 'perf', 'question': 'Verify'}], unit_id(PATCH), ROLES)
    analyzer = ReActAnalyzer(AgentConfig(api_key='', console_log=False, max_iterations=2,
                                        log_dir=str(tmp_path / 'logs')),
                            llm_engine=lambda _: (response('verify', evidence), TokenUsage()))
    with pytest.raises(AnalysisFailure):
        analyzer({'thread_id': 'proof', 'diff': PATCH, 'files': [{'file_path': 'feature.py'}],
                  'task_description': 'Review', '_review_work': work})


@pytest.mark.parametrize('repaired', [True, False])
def test_scan_protocol_recovery_never_opens_all_specialists(tmp_path, repaired):
    calls = 0

    def scan(_):
        nonlocal calls
        calls += 1
        if calls == 1 or (calls == 2 and not repaired):
            wrong = json.loads(response('review'))
            wrong['final_answer']['work_decisions'] = [
                {'task_id': 'foreign', 'outcome': 'rejected', 'reason': 'Claim', 'evidence_ids': []}]
            return json.dumps(wrong), TokenUsage(prompt_tokens=1)
        return response('scan'), TokenUsage(prompt_tokens=1)

    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path / 'logs'))
    engines = {role: lambda _: pytest.fail('Protocol failure must not dispatch specialists') for role in ROLES}
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path / 'memory.db'), llm_engines=engines | {'scan': scan})
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    diff = ''.join(PATCH.replace('feature.py', f'file{i}.py') for i in range(12))
    result = workflow.start(diff, thread_id='protocol', require_human_review=False)
    assert result.status == ('completed' if repaired else 'incomplete')
    assert calls == 13
    state = workflow.graph.get_state(workflow._config('protocol')).values
    assert state['model_call_count'] == 13 and state['token_usage']['prompt_tokens'] == 13
    if not repaired:
        assert len(result.completed_files) == 11
        assert state['file_coverage']['file0.py']['units'][0]['roles']['scan']['error_code'] == 'scan_protocol_failed'
        retried = workflow.retry_incomplete('protocol')
        assert retried.status == 'completed'
        assert calls == 14


def test_retry_repaired_scan_dispatches_only_its_new_semantic_work(tmp_path):
    scans, verifications = 0, 0

    def scan(_):
        nonlocal scans
        scans += 1
        output = json.loads(response('scan'))
        if scans <= 2:
            output['final_answer']['work_decisions'] = [
                {'task_id': 'foreign', 'outcome': 'rejected', 'reason': 'Claim', 'evidence_ids': []}]
        elif scans == 14:
            output['final_answer']['followups'] = [{'reviewer': 'perf', 'question': 'Verify current change'}]
        return json.dumps(output), TokenUsage(prompt_tokens=1)

    def verify(messages):
        nonlocal verifications
        verifications += 1
        assert 'MODE=verify' in messages[0]['content']
        evidence_id = messages[1]['content'].split('Evidence ID: ', 1)[1].splitlines()[0]
        output = json.loads(response('verify', [evidence_id]))
        output['final_answer']['checked_scope'] = ['perf']
        return json.dumps(output), TokenUsage(prompt_tokens=1)

    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path / 'logs'))
    engines = {role: lambda _: pytest.fail('Unrelated reviewer was dispatched') for role in ROLES}
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path / 'memory.db'),
                                  llm_engines=engines | {'scan': scan, 'perf': verify})
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    diff = ''.join(PATCH.replace('feature.py', f'file{i}.py') for i in range(12))
    assert workflow.start(diff, thread_id='semantic-retry', require_human_review=False).status == 'incomplete'
    result = workflow.retry_incomplete('semantic-retry')
    assert result.status == 'completed'
    assert scans == 14 and verifications == 1
    state = workflow.graph.get_state(workflow._config('semantic-retry')).values
    assert state['model_call_count'] == 15
    unit = state['file_coverage']['file0.py']['units'][0]
    assert set(unit['roles']) == {'scan', 'perf'}
    assert unit['roles']['perf']['work'][0]['status'] == 'rejected'
