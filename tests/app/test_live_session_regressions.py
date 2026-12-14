"""Synthetic reproduction of parser, status and rule-scope failures; no private source."""

import json
from hashlib import sha256
from types import SimpleNamespace

import pytest

from agent.config import AgentConfig
from agent.conversation import ConversationAgent, ConversationAnswer
from agent.finding_evidence import anchor_finding
from agent.multi_graph import MultiAgentOrchestrator
from agent.parser import ReActParser
from agent.presentation_vi import review_summary_vi
from agent.specialists import PerfSpecialist, StyleSpecialist
from agent.state import ReviewIssue, TokenUsage
from agent.workflow import ReActAnalyzer
from app.session_service import ReviewSessionService
from evals.phase3_eval import wait_turn
from rag.query import build_code_query
from tools.rag_tools import KnowledgeRetrieverTool


def patch(code):
    lines = code.splitlines()
    return 'diff --git a/sample.py b/sample.py\n--- /dev/null\n+++ b/sample.py\n@@ -0,0 +1,' + str(len(lines)) + ' @@\n' + ''.join('+'+line+'\n' for line in lines)


def partial_review():
    roles = {role: {'execution_status': 'completed', 'coverage_status': 'full'} for role in ('security', 'perf')}
    roles['style'] = {'execution_status': 'failed', 'coverage_status': 'partial',
                      'missing_context': ['Specialist chưa tạo được kết quả hợp lệ.']}
    return {'status': 'incomplete', 'complete': False, 'analysis_complete': False, 'summary': 'Chưa hoàn tất',
            'issues': [], 'skipped_files': [], 'completed_files': [], 'total_files': 1,
            'file_coverage': {'sample.py': {'planned_units': 1, 'coverage_status': 'partial',
                'units': [{'execution_status': 'completed', 'roles': roles}]}}}


@pytest.mark.parametrize('question', ['tại sao bạn không phân tích được', 'Bạn phân tích xong chưa?',
                                    'Trạng thái review hiện tại là gì?', 'Tại sao review thất bại?'])
def test_status_questions_use_checkpoint_without_provider_or_tools(tmp_path, question):
    diff = patch('value = 1')
    answer = ConversationAgent(config=AgentConfig(console_log=False, log_dir=str(tmp_path)),
        llm_engine=lambda _: pytest.fail('Status must not invoke the provider')).answer(
        snapshot={'diff': diff, 'sha256': sha256(diff.encode()).hexdigest(), 'source': {}},
        review=partial_review(), question=question, history=[], turn_id='status', intent='status',
        cancelled=lambda: False, progress=lambda _: None)
    assert answer['response_origin'] == 'deterministic_review_status'
    assert answer['token_usage']['total_tokens'] == 0
    assert 'Bảo mật: 1/1' in answer['answer'] and 'Chất lượng: 0/1' in answer['answer']
    assert '1 tệp đã được phân tích một phần' in answer['answer']
    assert answer['citations'][0]['snapshot_sha256'] == sha256(diff.encode()).hexdigest()
    for claim in answer['claims']:
        assert claim['text'] in answer['answer']
    ConversationAnswer.model_validate({k: answer[k] for k in ('answer', 'suggestions', 'suggested_edits', 'claims', 'correction')}
                                     | {'citation_ids': ['review:status']})


def test_running_status_before_first_unit_does_not_call_model(tmp_path):
    result = ConversationAgent(config=AgentConfig(console_log=False, log_dir=str(tmp_path)),
        llm_engine=lambda _: pytest.fail('Running status does not need inference')).answer(
        snapshot={'diff': '', 'sha256':'a'*64, 'source':{}},
        review={'status':'running','summary':'Đang chạy','issues':[],'skipped_files':[]},
        question='Bạn phân tích xong chưa?', history=[], turn_id='running', intent='status', cancelled=lambda:False, progress=lambda _:None)
    assert 'vẫn đang chạy' in result['answer'] and result['token_usage']['total_tokens'] == 0


def test_partial_summary_does_not_imply_no_analysis():
    state = partial_review()
    state['files'] = [{'file_path': 'sample.py'}]
    assert '1 tệp đã được phân tích một phần' in review_summary_vi(state)


@pytest.mark.parametrize('shape', ['json', 'text', 'native', 'langchain'])
def test_final_answer_action_alias_is_never_dispatched_as_a_tool(shape):
    payload = {'answer': 'Đã kiểm tra.', 'citation_ids': ['review:summary']}
    if shape == 'json':
        action = ReActParser.parse(json.dumps({'action': 'final_answer', 'action_input': payload}))
    elif shape == 'text':
        action = ReActParser.parse('Action: final_answer\nAction Input: ' + json.dumps(payload))
    elif shape == 'native':
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='', tool_calls=[
            SimpleNamespace(function=SimpleNamespace(name='final_answer', arguments=json.dumps(payload))) ]))])
        action = ReActParser.parse_from_response(response)
    else:
        action = ReActParser.parse_from_response(SimpleNamespace(content='', tool_calls=[{'name':'final_answer','args':payload}]))
    assert action.is_final and action.tool_name is None
    assert json.loads(action.final_answer) == payload


def test_chat_final_action_alias_completes_in_one_call_and_is_validated(tmp_path):
    calls = []
    def engine(messages):
        calls.append(messages)
        return json.dumps({'action': 'final_answer', 'action_input': {
            'answer': 'Chưa phân tích.', 'citation_ids': ['review:summary']}}), TokenUsage(prompt_tokens=2)
    diff = patch('value = 1')
    answer = ConversationAgent(config=AgentConfig(console_log=False, log_dir=str(tmp_path)), llm_engine=engine).answer(
        snapshot={'diff': diff, 'sha256': sha256(diff.encode()).hexdigest(), 'source': {}},
        review={'status':'draft','summary':'Chưa phân tích','issues':[],'skipped_files':[]},
        question='Giải thích bản thay đổi này.', history=[], turn_id='alias', cancelled=lambda:False, progress=lambda _:None)
    assert len(calls) == 1 and answer['token_usage']['total_tokens'] == 2


def test_broad_handler_does_not_receive_bare_except_citation():
    rule = KnowledgeRetrieverTool().lookup('PEP8:E722')
    diff = patch('try:\n    run()\nexcept Exception:\n    recover()')
    issue = ReviewIssue(confidence=0.8, file_path='sample.py', line_number=3, description='Broad handler', citations=[rule])
    checked, reason = anchor_finding(issue, diff, 'sample.py')
    assert checked is None and 'except Exception không phải bare except' in reason
    assert anchor_finding(issue, diff.replace('except Exception:', 'except:'), 'sample.py')[0] is not None


def test_finding_anchor_is_limited_to_changed_lines_and_correct_side():
    diff = (
        'diff --git a/sample.py b/sample.py\n--- a/sample.py\n+++ b/sample.py\n'
        '@@ -10,2 +10,2 @@\n keep = True\n-old = 1\n+new = 2\n'
        '+outside_declared_hunk = True\n'
    )
    issue = ReviewIssue(confidence=0.8, file_path='sample.py', line_number=11, description='Thay đổi cần xem xét.')
    new, _ = anchor_finding(issue, diff, 'sample.py')
    old, _ = anchor_finding(issue.model_copy(update={'side': 'OLD'}), diff, 'sample.py')
    assert new.code_evidence[0]['excerpt'] == 'new = 2'
    assert old.code_evidence[0]['excerpt'] == 'old = 1'
    for line in (10, 12):
        rejected, reason = anchor_finding(issue.model_copy(update={'line_number': line}), diff, 'sample.py')
        assert rejected is None and 'dòng thêm hoặc xóa' in reason

    added_only = diff.replace('@@ -10,2 +10,2 @@', '@@ -10,1 +10,2 @@').replace('-old = 1\n', '')
    assert anchor_finding(issue.model_copy(update={'side': 'OLD'}), added_only, 'sample.py')[0] is None


def test_wrong_exception_rule_is_repaired_before_accepting_review(tmp_path):
    calls = []
    retriever = KnowledgeRetrieverTool()
    e722, broad = retriever.lookup('PEP8:E722'), retriever.lookup('GoogleStyle:2.4')
    def engine(messages):
        calls.append(messages)
        if len(calls) > 1:
            assert 'rule_not_applicable' in messages[-1]['content']
        rule = e722 if len(calls) == 1 else broad
        return json.dumps({'final_answer': {'complete': True, 'issues': [{'category': 'other', 'confidence': 0.8, 
            'file_path':'sample.py','line_number':3,'severity':'major','description':'Cần kiểm tra chính sách phục hồi lỗi.',
            'suggested_fix':'Xử lý lỗi theo hợp đồng đã xác minh.','citations':[rule]}]}}), TokenUsage(prompt_tokens=2)
    diff = patch('try:\n    run()\nexcept Exception:\n    pass')
    result = ReActAnalyzer(config=AgentConfig(console_log=False, log_dir=str(tmp_path)), llm_engine=engine,
                           retriever=retriever)({'thread_id':'exception-rule','diff':diff,'files':[{'file_path':'sample.py'}],
                           'task_description':'Review','knowledge':[e722,broad]})
    assert len(calls) == 2 and result.complete
    assert result.issues[0].citations[0].rule_id == 'GoogleStyle:2.4'


def test_rag_signals_and_assignment_cover_data_contracts(tmp_path):
    ids = build_code_query("try:\n    result = {'id': row.get('id', 0), **row}\nexcept Exception:\n    pass").rule_ids
    assert ids == ()
    assert 'ExceptHandler' in build_code_query("try:\n    result = {'id': row.get('id', 0), **row}\nexcept Exception:\n    pass").structure
    perf = PerfSpecialist(config=AgentConfig(console_log=False), memory_db_path=str(tmp_path/'roles.db'))
    style = StyleSpecialist(config=AgentConfig(console_log=False), memory_db_path=str(tmp_path/'roles.db'))
    assert {'PY:dict-default-contract','PY:dict-unpack-precedence'} <= set(perf.focus_rule_ids)
    assert 'PY:dict-default-contract' not in style.focus_rule_ids


def iter_router():
    replies = iter(['{"action":"review","explicit":true}', '{"action":"status"}'])
    return lambda _: (next(replies), TokenUsage())


def test_review_then_status_chat_then_retry_uses_actual_session_service(tmp_path):
    counts = dict.fromkeys(('security', 'perf', 'style', 'test'), 0)
    def engine(role):
        def invoke(_):
            counts[role] += 1
            payload = {'complete': True, 'issues': []}
            if role == 'style' and counts[role] == 1:
                payload['coverage_status'] = 'partial'
            return json.dumps({'action':'final_answer','action_input':payload}), TokenUsage(prompt_tokens=2)
        return invoke
    cfg = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'logs'))
    orchestrator = MultiAgentOrchestrator(config=cfg, db_path=str(tmp_path/'roles.db'),
                                         llm_engines={role: engine(role) for role in counts})
    service = ReviewSessionService(tmp_path/'sessions.db', config=cfg, analyzer=orchestrator.analyze,
        conversation_engine=lambda _: pytest.fail('Saved review status must not call a model'),
        intent_engine=iter_router())
    try:
        diff = patch('value = 1')
        service.prepare_conversation(diff=diff, thread_id='live-regression')
        turn = service.conversations.submit('live-regression', message='review', request_id='review', intent='auto')
        assert wait_turn(service, 'live-regression', turn, 15)['status'] == 'completed'
        service.wait_for_idle('live-regression', 30)
        view = service.get_session('live-regression')
        assert view.status == 'incomplete'
        assert '1 tệp đã được phân tích một phần' in view.summary
        turn = service.conversations.submit('live-regression', message='tại sao bạn không phân tích được',
                                            request_id='question', intent='auto')
        answer = wait_turn(service, 'live-regression', turn, 15)
        assert answer['status'] == 'completed' and answer['answer']['token_usage']['total_tokens'] == 0
        assert 'Chất lượng: 0/1' in answer['answer']['answer']
        assert counts == {'security': 1, 'perf': 1, 'style': 1, 'test': 1}
        service.retry_incomplete('live-regression')
        service.wait_for_idle('live-regression', 30)
        assert service.get_session('live-regression').status == 'completed'
        assert counts == {'security': 1, 'perf': 1, 'style': 2, 'test': 1}
    finally:
        service.close()
