"""Verification work regressions: routing, rejection, handoff and no-progress safety."""

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st
from langgraph.checkpoint.memory import InMemorySaver

from agent.config import AgentConfig
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_output import AnalysisFailure
from agent.review_units import unit_id
from agent.review_work import ReviewQuestion, WorkDecision, verification_work
from agent.state import TokenUsage
from agent.workflow import AnalysisResult, ReActAnalyzer, ReviewWorkflow

ROLES = ('security', 'perf', 'style', 'test')


def patch(path):
    return f'diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+value = 1\n'


@given(reviewer=st.sampled_from(ROLES), question=st.text(alphabet='abc xyz', min_size=1, max_size=60).filter(str.strip))
def test_repeated_work_is_idempotent_and_scoped_to_unit(reviewer, question):
    request = {'reviewer': reviewer, 'question': question}
    first = verification_work([request], 'unit-a', ROLES)
    assert first == verification_work([request, request], 'unit-a', ROLES)
    assert first[0]['task_id'] != verification_work([request], 'unit-b', ROLES)[0]['task_id']


@given(reviewer=st.text(alphabet='XYZ', min_size=1, max_size=12))
def test_unknown_reviewer_is_never_dispatched(reviewer):
    with pytest.raises(ValueError):
        verification_work([{'reviewer': reviewer, 'question': 'Verify'}], 'unit', ROLES)


def run_staged(tmp_path, monkeypatch, requested_role, behavior, candidate=False, candidate_category='logic', questions=None):
    observed = []
    count = 0

    def scan(_):
        nonlocal count
        count += 1
        output = {'coverage_status': 'full', 'issues': [], 'checked_scope': list(ROLES)}
        if count == 1:
            if candidate:
                output['issues'] = [{'file_path': 'feature.py', 'line_number': 1, 'anchor_excerpt': 'value = 1',
                                     'side': 'NEW', 'category': candidate_category, 'severity': 'major', 'confidence': 0.8,
                                     'description': 'Ứng viên cần đối chiếu.', 'suggested_fix': 'Kiểm chứng nguồn.', 'citations': []}]
            else:
                output['followups'] = questions if questions is not None else [{'reviewer': requested_role, 'question': 'Verify dependency'}]
        return json.dumps({'final_answer': output}), TokenUsage(prompt_tokens=1)

    def specialist(role):
        class Reviewer:
            def __init__(self, **kwargs):
                pass

            def __call__(self, state):
                observed.append((role, state['_review_work']))
                return behavior(role, state)
        return Reviewer

    monkeypatch.setattr('agent.multi_graph.SPECIALIST_CLASSES', {role: specialist(role) for role in ROLES})
    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path / 'logs'))
    engines = {role: lambda _: pytest.fail('Synthetic reviewer must not call provider') for role in ROLES}
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path / 'review.db'), llm_engines=engines | {'scan': scan})
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(patch('feature.py') + ''.join(patch(f'other{i}.py') for i in range(11)),
                            thread_id='work', require_human_review=False)
    return result, workflow.graph.get_state(workflow._config('work')).values, observed, workflow


def rejected(state):
    return [WorkDecision(task_id=item['task_id'], outcome='rejected', reason='Nguồn không chứng minh lỗi.',
                         evidence_ids=['diff:' + unit_id(state['diff'])]) for item in state['_review_work']]


@pytest.mark.parametrize('destination', ['feature.py', 'other1.py'])
def test_test_reviewer_can_transfer_runtime_evidence_to_perf(tmp_path, monkeypatch, destination):
    def behavior(role, state):
        if state.get('reconciling'):
            assert role == 'perf' and state['files'][0]['file_path'] == destination
            assert 'caller' in state['_review_evidence']
            return AnalysisResult(checked_scope=[role], work_decisions=rejected(state))
        task, = state['_review_work']
        decision = WorkDecision(task_id=task['task_id'], outcome='redirected', reason='Verify changed contract',
                                target_path=destination, target_anchor='+1', target_reviewer='perf',
                                evidence_ids=['caller', 'target'])
        pages = {key: {'kind': 'source', 'file_path': path, 'lines': [{'line': 1, 'text': 'value = 1'}]}
                 for key, path in [('caller', 'consumer.py'), ('target', destination)]}
        return AnalysisResult(checked_scope=[role], work_decisions=[decision], source_evidence=pages)

    result, state, observed, _ = run_staged(tmp_path, monkeypatch, 'test', behavior)
    assert [role for role, _ in observed] == ['test', 'perf']
    assert result.status == 'completed' and len(result.completed_files) == 12
    entry, = state['handoffs'][unit_id(patch(destination))]
    assert entry['origin_reviewer'] == 'test' and entry['reviewer'] == 'perf'


@pytest.mark.parametrize('outcome', ['redirected', 'contested'])
def test_redirect_revisits_only_owner_and_preserves_source(tmp_path, monkeypatch, outcome):
    def behavior(role, state):
        work, = state['_review_work']
        if state.get('reconciling'):
            assert state['files'][0]['file_path'] == 'other1.py'
            assert set(state['_review_evidence']) == {'page'}
            return AnalysisResult(checked_scope=[role], work_decisions=rejected(state))
        decision = WorkDecision(task_id=work['task_id'], outcome=outcome, reason='Check producer',
                                finding_id='prior' if outcome == 'contested' else '',
                                target_path='other1.py', target_anchor='+1', evidence_ids=['page'])
        return AnalysisResult(checked_scope=[role], work_decisions=[decision],
                              source_evidence={'page': {'kind': 'source', 'file_path': 'other1.py',
                                                        'lines': [{'line': 1, 'text': 'value = 1'}]}})

    result, state, observed, _ = run_staged(tmp_path, monkeypatch, 'perf', behavior)
    assert result.status == ('completed' if outcome == 'redirected' else 'incomplete')
    assert len(result.completed_files) == (12 if outcome == 'redirected' else 11)
    assert len(observed) == 2 and state['reconciling']
    assert observed[1][1][0]['handoff'] == observed[0][1][0]['task_id']


@pytest.mark.parametrize('role', ROLES)
def test_followup_runs_even_when_scan_claims_all_scopes(tmp_path, monkeypatch, role):
    result, state, observed, _ = run_staged(tmp_path, monkeypatch, role,
        lambda role, state: AnalysisResult(checked_scope=[role], work_decisions=rejected(state)))
    assert result.status == 'completed' and result.issues == []
    assert [item[0] for item in observed] == [role]
    assert state['file_coverage']['feature.py']['units'][0]['roles'][role]['work'][0]['status'] == 'rejected'


def test_rejected_scan_candidate_never_becomes_a_final_finding(tmp_path, monkeypatch):
    result, state, observed, _ = run_staged(tmp_path, monkeypatch, 'perf',
        lambda role, state: AnalysisResult(checked_scope=[role], work_decisions=rejected(state)), candidate=True)
    assert result.status == 'completed' and result.issues == []
    assert [item[0] for item in observed] == ['perf']
    assert state['file_coverage']['feature.py']['units'][0]['roles']['scan']['candidates']


def test_handoff_reaches_another_reviewer_and_resolves(tmp_path, monkeypatch):
    def behavior(role, state):
        followups = [ReviewQuestion(reviewer='perf', question='Verify consumer')] if role == 'security' else []
        return AnalysisResult(complete=not followups, checked_scope=[role], followups=followups,
                              work_decisions=rejected(state))

    result, _, observed, _ = run_staged(tmp_path, monkeypatch, 'security', behavior)
    assert result.status == 'completed'
    assert [item[0] for item in observed] == ['security', 'perf']


def test_handoff_shares_only_referenced_evidence(tmp_path, monkeypatch):
    page = {'citation_id': 'source:read', 'revision': 'a' * 40, 'kind': 'source',
            'file_path': 'dependency.py', 'lines': [{'line': 1, 'text': 'value = 1'}]}

    def behavior(role, state):
        if role == 'security':
            return AnalysisResult(complete=False, checked_scope=[role], work_decisions=rejected(state),
                                  source_evidence={'source:read': page, 'source:unrelated': page},
                                  followups=[ReviewQuestion(reviewer='perf', question='Verify consumer', evidence_ids=['source:read'])])
        assert state['_review_evidence'] == {'source:read': page}
        return AnalysisResult(checked_scope=[role], work_decisions=rejected(state))

    result, _, observed, _ = run_staged(tmp_path, monkeypatch, 'security', behavior)
    assert result.status == 'completed'
    assert [role for role, _ in observed] == ['security', 'perf']


def test_pending_search_yields_to_fresh_work_and_recovers_evidence(tmp_path, monkeypatch):
    page = {'citation_id': 'page', 'file_path': 'dependency.py', 'lines': [{'line': 1, 'text': 'value = 1'}]}

    def behavior(role, state):
        item, = state['_review_work']
        if item['question'] == 'first' and not item.get('decision'):
            return AnalysisResult(complete=False, checked_scope=[role], source_evidence={'page': page},
                                  open_searches=[{'query': 'value', 'prefix': '', 'next_offset': 20}],
                                  work_decisions=[WorkDecision(task_id=item['task_id'], outcome='unresolved',
                                                               reason='Next page', evidence_ids=['page'])])
        assert state['_review_evidence'] == ({'page': page} if item['question'] == 'first' else {})
        return AnalysisResult(checked_scope=[role], work_decisions=rejected(state))

    questions = [{'reviewer': 'perf', 'question': q} for q in ('first', 'second')]
    result, _, observed, _ = run_staged(tmp_path, monkeypatch, 'perf', behavior, questions=questions)
    assert result.status == 'completed'
    assert [items[0]['question'] for _, items in observed] == ['first', 'second', 'first']


def test_unresolved_work_does_not_loop_or_claim_full(tmp_path, monkeypatch):
    def behavior(role, state):
        return AnalysisResult(complete=False, missing_context=['Missing dependency'], checked_scope=[role])

    result, state, observed, _ = run_staged(tmp_path, monkeypatch, 'perf', behavior)
    assert result.status == 'incomplete' and result.issues == []
    assert len(observed) == 1
    assert state['working_memory']['open_risks_and_next']['pending_work']


def test_retry_retains_work_ids_and_does_not_repeat_completed_reviewer(tmp_path, monkeypatch):
    attempts = 0

    def behavior(role, state):
        nonlocal attempts
        followups = []
        if role == 'security':
            followups = [ReviewQuestion(reviewer='perf', question='Verify consumer')]
        if role == 'perf':
            attempts += 1
            if attempts == 1:
                return AnalysisResult(complete=False, checked_scope=[role], missing_context=['Dependency unavailable'])
        return AnalysisResult(complete=not followups, checked_scope=[role], followups=followups,
                              work_decisions=rejected(state))

    result, state, observed, workflow = run_staged(tmp_path, monkeypatch, 'security', behavior)
    assert result.status == 'incomplete'
    before = state['file_coverage']['feature.py']['units'][0]['roles']['perf']['work'][0]['task_id']
    retried = workflow.retry_incomplete('work')
    restored = workflow.graph.get_state(workflow._config('work')).values
    assert retried.status == 'completed'
    assert [role for role, _ in observed].count('security') == 1
    after = restored['file_coverage']['feature.py']['units'][0]['roles']['perf']['work'][0]
    assert after['task_id'] == before and after['status'] == 'rejected'


def test_missing_decision_does_not_turn_pending_work_into_full(tmp_path, monkeypatch):
    result, _, observed, _ = run_staged(tmp_path, monkeypatch, 'perf',
        lambda role, state: AnalysisResult(checked_scope=[role]))
    assert result.status == 'incomplete'
    assert len(observed) == 1


@pytest.mark.parametrize('evidence', [[], ['source:invented']])
def test_decisions_without_available_evidence_cannot_complete(tmp_path, evidence):
    diff = patch('feature.py')
    work = verification_work([{'reviewer': 'perf', 'question': 'Verify'}], unit_id(diff), ROLES)

    def engine(_):
        return json.dumps({'final_answer': {'coverage_status': 'full', 'issues': [], 'work_decisions': [
            {'task_id': work[0]['task_id'], 'outcome': 'rejected', 'reason': 'Claim', 'evidence_ids': evidence}]}}), TokenUsage()

    analyzer = ReActAnalyzer(AgentConfig(api_key='', console_log=False, max_iterations=2,
                                        log_dir=str(tmp_path / 'logs')), llm_engine=engine, retriever=None)
    with pytest.raises(ValueError):
        analyzer({'thread_id': 'invalid-proof', 'diff': diff, 'files': [{'file_path': 'feature.py'}],
                  'task_description': 'Review', '_review_work': work})


def test_invalid_scan_scope_preserves_spent_usage(tmp_path):
    def scan(_):
        return '{"final_answer":{"coverage_status":"full","issues":[],"checked_scope":["unknown"]}}', TokenUsage(prompt_tokens=7)

    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path / 'logs'))
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path / 'review.db'), llm_engines={'scan': scan})
    # A protocol repair now gets one extra scan call, without opening specialists.
    with pytest.raises(AnalysisFailure) as caught:
        orch.analyze({'thread_id': 'invalid-scope', 'review_pass': 'scan', 'diff': patch('feature.py'),
                      'files': [{'file_path': 'feature.py'}], 'task_description': 'Review'})
    assert caught.value.code == 'scan_protocol_failed'
    assert caught.value.model_calls == 2
    assert caught.value.token_usage.prompt_tokens == 14


def test_unowned_candidate_is_not_silently_marked_clean(tmp_path, monkeypatch):
    result, state, observed, _ = run_staged(tmp_path, monkeypatch, 'perf',
        lambda *_: pytest.fail('No reviewer owns this category'), candidate=True, candidate_category='other')
    assert result.status == 'failed'
    assert observed == []
    assert state['model_call_count'] == 1


@pytest.mark.parametrize('count', [2, 7])
def test_concerns_are_serially_bound_and_round_limit_keeps_pending_work(tmp_path, monkeypatch, count):
    def behavior(role, state):
        assert len(state['_review_work']) == 1
        return AnalysisResult(checked_scope=[role], work_decisions=rejected(state))

    questions = [{'reviewer': 'perf', 'question': f'Verify independent concern {i}'} for i in range(count)]
    result, state, observed, _ = run_staged(tmp_path, monkeypatch, 'perf', behavior, questions=questions)
    assert len(observed) == min(count, 6)
    assert result.status == ('completed' if count <= 6 else 'incomplete')
    work = state['file_coverage']['feature.py']['units'][0]['roles']['perf']['work']
    assert len(work) == count
    assert sum(item['status'] == 'pending' for item in work) == max(0, count - 6)
