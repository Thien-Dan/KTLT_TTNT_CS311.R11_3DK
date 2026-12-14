"""Fourth reviewer plumbing, read-only test discovery and checkpoint compatibility."""

import json

from langgraph.checkpoint.memory import InMemorySaver

from agent.config import AgentConfig
from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
from agent.state import ReviewIssue, TokenUsage
from agent.workflow import AnalysisResult, ReviewWorkflow

PATH = 'app/services/metrics.py'
HEAD = 'a' * 40
DIFF = (f'diff --git a/{PATH} b/{PATH}\n--- a/{PATH}\n+++ b/{PATH}\n'
        '@@ -1,2 +1,4 @@\n def average(total, count):\n+    if count == 0:\n+        return None\n     return total / count\n')


def clean(_):
    return '{"final_answer":{"coverage_status":"full","issues":[]}}', TokenUsage()


def orchestrator(tmp_path, engines):
    return MultiAgentOrchestrator(config=AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'traces')),
        db_path=str(tmp_path/'cache.db'), llm_engines=engines)


def test_fourth_reviewer_reads_existing_tests_at_the_pinned_commit(tmp_path):
    calls = []

    class GitHub:
        def get_tree(self, owner, repo, ref):
            assert ref == HEAD
            return {'truncated': False, 'tree': [{'path': PATH, 'type': 'blob'},
                {'path': 'tests/test_metrics.py', 'type': 'blob'}]}

        def get_file_content(self, owner, repo, path, ref):
            assert path == 'tests/test_metrics.py' and ref == HEAD
            return 'def test_average_normal():\n    assert average(10, 2) == 5\n'

    def test_engine(messages):
        calls.append(messages)
        assert 'Do not execute tests' in messages[0]['content']
        assert '"name": "run_tests"' not in messages[0]['content']
        if len(calls) == 1:
            response = {'action': 'list_source_files', 'action_input': {'prefix': 'tests/'}}
        elif len(calls) == 2:
            assert 'tests/test_metrics.py' in messages[-1]['content']
            response = {'action': 'read_source', 'action_input': {'file_path': 'tests/test_metrics.py'}}
        else:
            assert 'test_average_normal' in messages[-1]['content']
            response = {'final_answer': {'coverage_status': 'full', 'issues': [{'confidence': 0.8, 
                'file_path': PATH, 'line_number': 2, 'side': 'NEW', 'category': 'test', 'severity': 'major',
                'description': 'Nhánh count bằng 0 chưa được test hiện có kiểm tra.',
                'suggested_fix': 'Thêm test count bằng 0 trả None.', 'citations': [],
                'anchor_excerpt': 'if count == 0:'}]}}
        return json.dumps(response), TokenUsage()

    engines = dict.fromkeys(SPECIALIST_CLASSES, clean) | {'test': test_engine}
    orch = orchestrator(tmp_path, engines)
    orch.github_client = GitHub()
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=orch.retriever, checkpointer=InMemorySaver())
    result = workflow.start(DIFF, require_human_review=False,
        review_source={'github_context': {'owner': 'team', 'repo': 'target', 'head_sha': HEAD}})
    assert result.status == 'completed' and len(calls) == 3 and len(result.issues) == 1
    assert result.issues[0]['category'] == 'test' and result.issues[0]['supporting_roles'] == ['test']
    assert set(result.file_coverage[PATH]['units'][0]['roles']) == {'security', 'perf', 'style', 'test'}
    trace = tmp_path / 'traces' / f'graph_{result.thread_id}.jsonl'
    decisions = [json.loads(line) for line in trace.read_text(encoding='utf-8').splitlines()
                 if json.loads(line).get('type') == 'arbitration']
    assert any(row['source_role'] == 'test' and row['decision'] == 'keep' for row in decisions)


def test_retry_calls_only_the_failed_test_reviewer(tmp_path):
    counts = dict.fromkeys(SPECIALIST_CLASSES, 0)
    repaired = False

    def engine(role):
        def invoke(messages):
            counts[role] += 1
            if role == 'test' and not repaired:
                return '{"thought":"unfinished"}', TokenUsage()
            return clean(messages)
        return invoke

    orch = orchestrator(tmp_path, {role: engine(role) for role in counts})
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(DIFF, thread_id='retry-test', require_human_review=False)
    assert result.status == 'incomplete'
    assert result.file_coverage[PATH]['units'][0]['roles']['test']['execution_status'] == 'failed'
    before = dict(counts)
    repaired = True
    assert workflow.retry_incomplete('retry-test').status == 'completed'
    assert all(counts[role] == before[role] for role in ('security', 'perf', 'style'))
    assert counts['test'] == before['test'] + 1


def test_missing_injected_reviewer_never_falls_back_to_a_live_provider(tmp_path, monkeypatch):
    def provider(*args, **kwargs):
        raise AssertionError('An incomplete set of mocks must not call a live provider')

    monkeypatch.setattr('agent.loop.call_provider', provider)
    orch = orchestrator(tmp_path, dict.fromkeys(('security', 'perf', 'style'), clean))
    result = ReviewWorkflow(analyzer=orch.analyze, checkpointer=InMemorySaver()).start(DIFF, require_human_review=False)
    assert result.status == 'incomplete'
    assert result.file_coverage[PATH]['units'][0]['roles']['test']['execution_status'] == 'failed'


def test_old_reviewer_set_cannot_resume_as_a_complete_four_reviewer_review(tmp_path):
    orch = orchestrator(tmp_path, dict.fromkeys(SPECIALIST_CLASSES, clean))
    workflow = ReviewWorkflow(analyzer=orch.analyze, checkpointer=InMemorySaver())
    result = workflow.start(DIFF, thread_id='old-scope', pause_signal=lambda state: state.get('status') == 'retrieved')
    assert result.status == 'paused'
    workflow.graph.update_state(workflow._config('old-scope'), {'review_roles': ['security', 'perf', 'style']})
    result = workflow.resume_processing('old-scope')
    assert result.status == 'failed' and 'Danh sách chuyên gia đã đổi' in result.error


def test_arbiter_includes_test_findings_and_keeps_their_provenance():
    issue = {'confidence': 0.8, 'file_path': PATH, 'line_number': 2, 'severity': 'major', 'category': 'test',
        'description': 'Thiếu test nhánh mới.', 'citations': [], 'code_evidence': [{'excerpt': 'if count == 0:'}]}
    rows = MultiAgentOrchestrator.arbiter_deduplicate([], [], [issue], [issue])
    assert len(rows) == 1 and set(rows[0]['supporting_roles']) == {'style', 'test'}


def test_publish_cap_prioritizes_severity_and_keeps_overflow_in_the_report():
    from agent.config import MAX_INLINE_FINDINGS
    from agent.workflow import render_report
    from github_integration.offline_mock import OfflineMockClient
    from github_integration.tools import publish_accepted_issues

    issues = [{'confidence': 0.8, 'file_path': 'sample.py', 'line_number': i+1, 'side': 'NEW', 'severity': 'minor',
        'category': 'test', 'description': f'Finding {i}', 'suggested_fix': 'Thêm test.',
        'review_status': 'accepted'} for i in range(MAX_INLINE_FINDINGS + 2)]
    issues[-1]['severity'] = 'critical'
    client = OfflineMockClient()
    target = {'owner': 'team', 'repo': 'target', 'pr_number': 1, 'head_sha': 'mocksha123456789'}
    posted = publish_accepted_issues(target, issues, client)
    assert len(posted) == MAX_INLINE_FINDINGS
    assert issues[-1]['description'] in posted[0]['body']
    assert len(publish_accepted_issues(target, issues, client)) == MAX_INLINE_FINDINGS
    assert len(client.posted_comments) == MAX_INLINE_FINDINGS
    report = render_report({'issues': issues + [{**issues[0], 'description': 'DISMISSED', 'review_status': 'dismissed'}],
        'files': [], 'analysis_complete': True, 'skipped_files': [], 'completed_files': []}, 'approved_with_comments')
    assert 'Phát hiện còn lại trong báo cáo' in report and 'Finding 10' in report
    assert 'DISMISSED' not in report


def test_identical_finding_ids_from_two_roles_have_one_keep_and_one_merge(tmp_path, monkeypatch):
    class Specialist:
        def __init__(self, **kwargs):
            pass

        def __call__(self, state):
            issues = []
            if state['thread_id'].endswith(('_security', '_perf')):
                issues = [ReviewIssue(confidence=0.8, file_path=PATH, line_number=2, category='logic',
                    severity='warning', description='Cùng một phát hiện.', suggested_fix='Kiểm tra điều kiện.')]
            return AnalysisResult(issues=issues)

    monkeypatch.setattr('agent.multi_graph.SPECIALIST_CLASSES', dict.fromkeys(SPECIALIST_CLASSES, Specialist))
    orch = orchestrator(tmp_path, None)
    result = ReviewWorkflow(analyzer=orch.analyze, checkpointer=InMemorySaver()).start(DIFF, require_human_review=False)
    assert result.status == 'completed' and len(result.issues) == 1
    trace = tmp_path/'traces'/f'graph_{result.thread_id}.jsonl'
    rows = [json.loads(line) for line in trace.read_text(encoding='utf-8').splitlines()]
    decisions = [row['decision'] for row in rows if row.get('type') == 'arbitration']
    assert sorted(decisions) == ['keep', 'merge']


def test_arbiter_merges_same_anchor_same_category_uncited_findings_with_different_wording():
    first = {'finding_id': 'f1', 'confidence': 0.8, 'file_path': PATH, 'line_number': 2, 'side': 'NEW',
        'severity': 'major', 'category': 'logic', 'description': 'Điều kiện count == 0 trả None làm vỡ caller.',
        'citations': [], 'code_evidence': [{'excerpt': 'if count == 0:'}]}
    second = {**first, 'finding_id': 'f2', 'severity': 'minor',
        'description': 'Nhánh kiểm tra mẫu số bằng không trả giá trị không tương thích.'}
    rows = MultiAgentOrchestrator.arbiter_deduplicate([], [first], [second], [])
    assert len(rows) == 1
    assert rows[0]['finding_id'] == 'f1' and rows[0]['merged_finding_ids'] == ['f2']
    assert set(rows[0]['supporting_roles']) == {'perf', 'style'}


def test_parse_review_output_diagnostics_name_missing_issues_and_suggested_fix():
    import pytest

    from agent.review_output import AnalysisFailure, parse_review_output

    with pytest.raises(AnalysisFailure) as missing_issues:
        parse_review_output('{"coverage_status": "full"}')
    assert 'mảng issues' in str(missing_issues.value)

    bad_fix = json.dumps({
        'coverage_status': 'full',
        'issues': [{'file_path': PATH, 'side': 'NEW', 'line_number': 2, 'category': 'logic',
                    'severity': 'major', 'confidence': 0.8, 'description': 'Lỗi logic.',
                    'suggested_fix': None, 'citations': []}],
    })
    with pytest.raises(AnalysisFailure) as bad_fix_err:
        parse_review_output(bad_fix)
    assert 'suggested_fix phải là chuỗi không rỗng' in str(bad_fix_err.value)
