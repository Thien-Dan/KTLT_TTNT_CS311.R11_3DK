"""Empty product reviews finish without a fabricated human decision or another LLM run."""

import pytest

from agent.checkpointer import get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.state import ReviewIssue, TokenUsage
from agent.workflow import AnalysisResult, HumanDecision, ReviewWorkflow
from app.session_service import ReviewSessionService
from github_integration.offline_mock import OfflineMockClient
from tools.rag_tools import KnowledgeRetrieverTool


def patch(name, code='new=2'):
    return f'diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n@@ -1 +1 @@\n-old=1\n+{code}\n'


def test_nine_files_and_one_skipped_file_finish_incomplete_without_human_review(tmp_path):
    calls = []
    def analyze(state):
        calls.append(state['files'][0]['file_path'])
        return AnalysisResult(summary='Thought: internal English reasoning that must not be displayed', token_usage=TokenUsage(prompt_tokens=10, completion_tokens=5))
    svc = ReviewSessionService(tmp_path/'check.db', analyzer=analyze,
        config=AgentConfig(console_log=False, log_dir=str(tmp_path/'logs')),
        publisher=lambda *args: pytest.fail('No publication without a human decision'))
    try:
        diff = ''.join(patch(f'x{i}.py') for i in range(9)) + patch('large.py', 'x'*17000)
        thread = svc.start(diff, github_pr={'owner':'team','repo':'repo','pr_number':1,'head_sha':'a'*40})
        svc.wait_for_idle(thread, timeout=30)
        view = svc.get_session(thread)
        assert view.status == 'incomplete' and not view.issues and len(calls) == 9
        assert len(view.completed_files) == 9 and view.total_files == 10
        assert view.token_usage['total_tokens'] == 135
        assert '9/10' in view.summary and 'Không có phát hiện cần duyệt' in view.summary
        assert 'Thought:' not in view.summary and 'Thought:' not in view.report
        assert 'Báo cáo kiểm tra mã nguồn' in view.report
    finally:
        svc.close()


def test_legacy_empty_checkpoint_finishes_without_reanalysis_or_human_signature(tmp_path):
    db = tmp_path/'old.db'
    saver = get_sqlite_checkpointer(str(db))
    old = ReviewWorkflow(analyzer=lambda state: AnalysisResult(token_usage=TokenUsage(prompt_tokens=123, completion_tokens=4)), checkpointer=saver)
    assert old.start(patch('x.py'), thread_id='legacy').status == 'awaiting_review'
    old.graph.update_state(old._config('legacy'), {'analysis_complete': False, 'schema_version': 3}, as_node='prepare_human_review')
    old.graph.invoke(None, old._config('legacy'))
    saver.conn.close()
    svc = ReviewSessionService(db, analyzer=lambda state: pytest.fail('Must reuse the saved analysis'), publisher=lambda *args: pytest.fail('Must not publish'))
    try:
        done = svc.finish_empty_review('legacy')
        assert done.status == 'incomplete' and done.token_usage['total_tokens'] == 127
        assert svc.finish_empty_review('legacy').status == 'incomplete'
        with svc._workflow() as workflow:
            state = workflow.graph.get_state(workflow._config('legacy')).values
            assert state['human_decision'] is None
            assert state['diff'] == patch('x.py')
    finally:
        svc.close()


def test_empty_review_endpoint_cannot_bypass_real_findings(tmp_path):
    rule = KnowledgeRetrieverTool().lookup('CWE-89')
    svc = ReviewSessionService(tmp_path/'check.db', analyzer=lambda state: AnalysisResult(
        issues=[ReviewIssue(confidence=0.8, file_path='x.py', line_number=1, description='Phát hiện thử nghiệm', citations=[rule])], knowledge=[rule]))
    try:
        thread = svc.start(patch('x.py'))
        svc.wait_for_idle(thread)
        with pytest.raises(ValueError):
            svc.finish_empty_review(thread)
        assert svc.get_session(thread).status == 'awaiting_review'
    finally:
        svc.close()


@pytest.mark.parametrize('complete', [True, False])
def test_pr_reviews_keep_or_reopen_the_decision_checkpoint(tmp_path, complete):
    calls = []
    github = OfflineMockClient()
    target = {'owner': 'team', 'repo': 'repo', 'pr_number': 1, 'head_sha': 'mocksha123456789'}

    def analyze(_state):
        calls.append(True)
        issues = [] if complete else [ReviewIssue(
            file_path='x.py', line_number=1, severity='major', category='logic', confidence=0.8,
            description='Sai giá trị trả về.', suggested_fix='Kiểm tra giá trị.',
        )]
        return AnalysisResult(issues=issues, complete=complete, coverage_status='full' if complete else 'partial')

    svc = ReviewSessionService(tmp_path/'check.db', analyzer=analyze, github_client=github,
        config=AgentConfig(console_log=False, log_dir=str(tmp_path/'logs')),
        publisher=lambda *_, **__: pytest.fail('Mở lại bước duyệt không được gọi publisher'))
    try:
        thread = svc.start(patch('x.py'), github_pr=target)
        svc.wait_for_idle(thread)
        waiting = svc.get_session(thread)
        assert waiting.status == 'awaiting_review' and bool(waiting.completed_files) == complete
        with pytest.raises(ValueError, match='Phiên PR'):
            svc.finish_empty_review(thread)
        with svc._workflow() as workflow:
            # Represent sessions already closed by the preceding version of the UI or graph.
            workflow.graph.update_state(workflow._config(thread), {
                'status': 'completed' if complete else 'incomplete',
                'verdict': 'approved' if complete else 'incomplete',
                'skip_empty_review': complete,
            }, as_node='generate_report')
        assert svc.get_session(thread).can_reopen_pr_review
        reopened = svc.open_pr_review(thread)
        assert reopened.status == 'awaiting_review' and reopened.complete == complete
        assert reopened.issues == waiting.issues and reopened.approval_deadline == waiting.approval_deadline
        assert not reopened.can_reopen_pr_review and calls == [True]
        if not complete:
            with pytest.raises(ValueError, match='phân tích chưa đủ'):
                svc.review(thread, HumanDecision(action='approve', publish_to_github=True, github_review='APPROVE'))
            assert svc.get_session(thread).status == 'awaiting_review'
    finally:
        svc.close()
