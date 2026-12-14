"""Early acceptance cases for the five selected Code Review Agent use cases."""

import json
from contextlib import closing
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.checkpointer import get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.multi_graph import MultiAgentOrchestrator
from agent.state import TokenUsage
from agent.workflow import AnalysisResult, ReviewWorkflow
from github_integration.offline_mock import OfflineMockClient
from github_integration.tools import publish_accepted_issues
from tools.rag_tools import KnowledgeRetrieverTool

PR_FIXTURES = Path(__file__).resolve().parents[2] / 'evals' / 'prs'
TEAM_RULE = 'GoogleStyle:2.12'


def patch(case_id):
    return (PR_FIXTURES / case_id / 'change.patch').read_text(encoding='utf-8')


def truth(case_id):
    return json.loads((PR_FIXTURES / case_id / 'truth.yaml').read_text(encoding='utf-8'))


def finding(path, line, category, description, fix, rule):
    return {'confidence': 0.8, 'file_path': path, 'line_number': line, 'severity': 'major',
            'category': category, 'description': description, 'suggested_fix': fix, 'citations': [rule]}


def mutable_default(rule=TEAM_RULE):
    return finding('booking/selection.py', 1, 'convention', 'Danh sách mặc định bị dùng chung.',
                   'Khởi tạo selected từ None cho từng lời gọi.', rule)


def scripted_workflow(tmp_path, issues, *, retriever=None, **kwargs):
    def model(_messages):
        payload = {'final_answer': {'complete': True, 'issues': issues}}
        return json.dumps(payload, ensure_ascii=False), TokenUsage(prompt_tokens=15, completion_tokens=10)

    return ReviewWorkflow(
        config=AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path / 'trace')),
        repo_root=str(tmp_path), checkpointer=InMemorySaver(), llm_engine=model, retriever=retriever, **kwargs,
    )


def assert_matches_truth(issue, expected):
    assert issue['file_path'] == expected['file']
    assert expected['line_range'][0] <= issue['line_number'] <= expected['line_range'][1]
    assert issue['category'] == expected['category']
    # The product's warning corresponds to major in these starter fixtures.
    assert issue['severity'] == {'major': 'major'}[expected['severity']]


@pytest.mark.parametrize(('line', 'side', 'valid'), [(3, 'NEW', True), (2, 'NEW', False), (4, 'OLD', False)])
def test_uc01_boundary_and_anchor(tmp_path, line, side, valid):
    candidate = finding('booking/capacity.py', line, 'logic', 'Từ chối trường hợp vừa đủ chỗ.',
                        'Đổi phép so sánh sang <=.', 'TEST:boundary')
    candidate['side'] = side
    rule = KnowledgeRetrieverTool().lookup('TEST:boundary')
    workflow = scripted_workflow(tmp_path, [candidate], retriever=lambda *_: [rule])
    result = workflow.start(patch('PILOT-01'), require_human_review=False)
    if valid:
        assert result.status == 'completed' and len(result.issues) == 1
        assert_matches_truth(result.issues[0], truth('PILOT-01')[0])
    else:
        assert result.status == 'incomplete' and not result.issues
        assert 'dòng thêm hoặc xóa' in result.report


def test_uc01_clean_refactor(tmp_path):
    result = scripted_workflow(tmp_path, []).start(patch('PILOT-03'), require_human_review=False)
    assert result.status == 'completed'
    assert result.issues == truth('PILOT-03') == []


@pytest.mark.parametrize(('rule', 'retrieved'), [(TEAM_RULE, True), ('CONV-DEMO-UNKNOWN', True), (TEAM_RULE, False)])
def test_uc02_only_rules_actually_retrieved_support_findings(tmp_path, rule, retrieved):
    retriever = None if retrieved else lambda *_: []
    workflow = scripted_workflow(tmp_path, [mutable_default(rule)], retriever=retriever)
    result = workflow.start(patch('PILOT-02'), require_human_review=False)
    if retrieved and rule == TEAM_RULE:
        expected = truth('PILOT-02')[0]
        assert result.status == 'completed' and len(result.issues) == 1
        assert_matches_truth(result.issues[0], expected)
        assert result.issues[0]['citations'][0]['rule_id'] == expected['rule_id']
    else:
        assert result.status == 'incomplete' and not result.issues


def test_uc04_arbiter_merges_same_anchored_finding(tmp_path):
    workflow = scripted_workflow(tmp_path, [mutable_default()])
    result = workflow.start(patch('PILOT-02'), require_human_review=False)
    issue = result.issues[0]
    duplicate = {**issue, 'description': 'Nhiều lần gọi dùng cùng một danh sách mặc định.',
                 'finding_id': 'pilot-duplicate'}
    merged = MultiAgentOrchestrator.arbiter_deduplicate(security=[], perf=[duplicate], style=[issue])
    assert len(merged) == 1
    assert set(merged[0]['supporting_roles']) == {'perf', 'style'}
    assert_matches_truth(merged[0], truth('PILOT-02')[0])


def added_file(path, lines):
    return (f'diff --git a/{path} b/{path}\nnew file mode 100644\n'
            f'--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n'
            + ''.join(f'+{line}\n' for line in lines))


@pytest.mark.parametrize('pause_points', [(2,), (2, 11)])
def test_uc05_sqlite_resume_does_not_repeat_files(tmp_path, pause_points):
    paths = [f'booking/part_{i:02}.py' for i in range(32)]
    diff = ''.join(added_file(path, [f'PART = {i}']) for i, path in enumerate(paths))
    diff += added_file('uv.lock', [f'# generated {i}' for i in range(5000)])
    analyzed = []

    def analyzer(state):
        analyzed.append(state['files'][0]['file_path'])
        return AnalysisResult(token_usage=TokenUsage(prompt_tokens=5, completion_tokens=1))

    def stop_after(count):
        return lambda state: state.get('file_index', 0) >= count

    db = str(tmp_path / 'resume.sqlite3')
    for index, stop in enumerate((*pause_points, None)):
        saver = get_sqlite_checkpointer(db)
        with closing(saver.conn):
            workflow = ReviewWorkflow(analyzer=analyzer, retriever=lambda *_: [], repo_root=str(tmp_path), checkpointer=saver)
            if index == 0:
                result = workflow.start(diff, thread_id='pilot-large', require_human_review=False, pause_signal=stop_after(stop))
            else:
                result = workflow.resume_processing('pilot-large', pause_signal=stop_after(stop) if stop else None)
            assert result.status == ('paused' if stop else 'completed')
            assert analyzed == paths[:stop]
            if stop is None:
                state = workflow.graph.get_state(workflow._config('pilot-large')).values
                assert state['token_usage']['total_tokens'] == 32 * 6
    assert result.total_files == len(result.completed_files) == 32


@pytest.mark.parametrize('action', ['approve', 'edit', 'reject'])
def test_uc07_only_publishes_human_selected_content(tmp_path, action):
    client = OfflineMockClient(examples_dir=str(tmp_path))
    target = {'owner': 'demo', 'repo': 'booking', 'pr_number': 2, 'head_sha': 'mocksha123456789'}
    workflow = scripted_workflow(tmp_path, [mutable_default()],
        publisher=lambda target, issues: publish_accepted_issues(target, issues, client))
    pending = workflow.start(patch('PILOT-02'), github_pr=target)
    assert pending.status == 'awaiting_review' and client.posted_comments == []
    decision = {'action': action, 'publish_to_github': True}
    edited = 'Dùng None và khởi tạo danh sách mới ngay trong hàm.'
    if action == 'edit':
        decision['updates'] = [{'index': 0, 'suggested_fix': edited}]
    result = workflow.resume(pending.thread_id, decision)
    assert result.status == 'completed'
    if action == 'reject':
        assert client.posted_comments == []
    else:
        assert len(client.posted_comments) == 1
        comment = client.posted_comments[0]
        expected = truth('PILOT-02')[0]
        assert (comment['path'], comment['line']) == (expected['file'], expected['line'])
        assert (edited if action == 'edit' else mutable_default()['suggested_fix']) in comment['body']
