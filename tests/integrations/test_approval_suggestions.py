"""UC-01/07: static suggestions, durable approval audit, expiry and rejection replay."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.approval import approval_expired, record_approval
from agent.checkpointer import get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.state import ReviewIssue, TokenUsage
from agent.suggestions import verify_suggestion
from agent.workflow import AnalysisResult, ReviewWorkflow
from github_integration.offline_mock import OfflineMockClient
from github_integration.tools import publish_accepted_issues

CODE = 'def ratio(total, count):\n    return total / count\n'
DIFF = ('diff --git a/calc.py b/calc.py\nnew file mode 100644\n--- /dev/null\n+++ b/calc.py\n'
        '@@ -0,0 +1,2 @@\n+def ratio(total, count):\n+    return total / count\n')
FIX = '    return total / count if count else None'
TARGET = {'owner': 'team', 'repo': 'target', 'pr_number': 1, 'head_sha': 'mocksha123456789'}


def issue(**changes):
    return dict(confidence=0.8, file_path='calc.py', line_number=2, side='NEW', severity='warning', category='logic',
        description='Chưa xử lý count bằng 0.', suggested_fix='Kiểm tra count.', citations=[],
        anchor_excerpt='return total / count', **changes)


def config(tmp_path):
    return AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'traces'))


def workflow(tmp_path, client=None, saver=None):
    def model(_):
        return json.dumps({'final_answer': {'coverage_status': 'full', 'issues': [issue(suggestion=FIX)]}}), TokenUsage()
    return ReviewWorkflow(config=config(tmp_path), retriever=lambda *_: [], llm_engine=model,
        checkpointer=saver or InMemorySaver(), publisher=(lambda target, issues: publish_accepted_issues(target, issues, client)) if client else None)


def audit(tmp_path):
    with closing(sqlite3.connect(tmp_path/'traces'/'approval_audit.sqlite3')) as db:
        return [json.loads(row[0]) for row in db.execute('SELECT record FROM approval_audit')]


@pytest.mark.parametrize(('replacement', 'side', 'path', 'status'), [
    (FIX, 'NEW', 'calc.py', 'verified'), ('    if', 'NEW', 'calc.py', 'invalid'),
    ('return None', 'NEW', 'calc.py', 'invalid'), (FIX, 'OLD', 'calc.py', 'unverified'),
    ('return null;', 'NEW', 'calc.ts', 'unverified'), (None, 'NEW', 'calc.py', 'not_provided'),
])
def test_suggestion_status_distinguishes_valid_invalid_and_unsupported(replacement, side, path, status):
    class Source:
        def complete_text(self, _path):
            return CODE
    candidate = ReviewIssue(confidence=0.8, file_path=path, line_number=2, side=side, category='logic',
        description='Test.', suggestion=replacement)
    assert verify_suggestion(candidate, Source()).suggestion_status == status


def test_syntax_check_never_executes_proposed_code(monkeypatch):
    monkeypatch.setattr('os.system', lambda *_: pytest.fail('PR code must never execute'))
    class Source:
        def complete_text(self, _path):
            return CODE
    candidate = ReviewIssue(**{key: value for key, value in issue().items() if key != 'anchor_excerpt'},
        suggestion="    return __import__('os').system('do-not-run')")
    assert verify_suggestion(candidate, Source()).suggestion_status == 'verified'


def test_partial_snapshot_cannot_claim_a_verified_replacement(tmp_path):
    partial = DIFF.replace('new file mode 100644\n', '').replace('--- /dev/null', '--- a/calc.py')
    result = workflow(tmp_path).start(partial, require_human_review=False)
    assert result.status == 'completed' and result.issues[0]['suggestion_status'] == 'unverified'


def test_human_edit_is_reverified_audited_and_published_exactly(tmp_path):
    client = OfflineMockClient()
    review = workflow(tmp_path, client)
    pending = review.start(DIFF, github_pr=TARGET)
    assert pending.status == 'awaiting_review' and pending.approval_deadline and not client.posted_comments
    assert pending.issues[0]['suggestion_status'] == 'verified'
    changed = '    return None if count == 0 else total / count'
    result = review.resume(pending.thread_id, {'action': 'edit', 'reviewer': 'qa', 'publish_to_github': True,
        'updates': [{'index': 0, 'suggested_fix': 'Xử lý rõ count bằng 0.', 'suggestion': changed}]})
    assert result.status == 'completed' and len(client.posted_comments) == 1
    assert changed in client.posted_comments[0]['body'] and '```suggestion' in client.posted_comments[0]['body']
    records = audit(tmp_path)
    assert len(records) == 1 and records[0]['decision']['reviewer'] == 'qa'
    assert records[0]['before'][0]['suggestion'] == FIX and records[0]['after'][0]['suggestion'] == changed


def test_invalid_edited_code_never_gets_a_clickable_github_suggestion(tmp_path):
    client = OfflineMockClient()
    review = workflow(tmp_path, client)
    pending = review.start(DIFF, github_pr=TARGET)
    result = review.resume(pending.thread_id, {'action': 'edit', 'publish_to_github': True,
        'updates': [{'index': 0, 'suggestion': '    if'}]})
    assert result.issues[0]['suggestion_status'] == 'invalid'
    assert len(client.posted_comments) == 1 and '```suggestion' not in client.posted_comments[0]['body']


def test_expired_approval_is_terminal_and_never_publishes(tmp_path, monkeypatch):
    client = OfflineMockClient()
    review = workflow(tmp_path, client)
    pending = review.start(DIFF, github_pr=TARGET)
    class LateClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2100, 1, 1, tzinfo=UTC)
    monkeypatch.setattr('agent.approval.datetime', LateClock)
    result = review.get_result(pending.thread_id)
    assert result.status == 'failed' and 'hết thời hạn' in result.error and not client.posted_comments
    assert audit(tmp_path)[0]['decision']['action'] == 'expired'
    assert approval_expired('not-a-date') and approval_expired('2000-01-01')


def test_approval_deadline_survives_reopening_sqlite(tmp_path):
    db = str(tmp_path/'checkpoints.db')
    saver = get_sqlite_checkpointer(db)
    with closing(saver.conn):
        review = workflow(tmp_path, saver=saver)
        pending = review.start(DIFF, thread_id='persisted-approval')
        deadline = pending.approval_deadline
    saver = get_sqlite_checkpointer(db)
    with closing(saver.conn):
        review = workflow(tmp_path, saver=saver)
        assert review.get_result('persisted-approval').approval_deadline == deadline
        assert review.resume('persisted-approval', {'action': 'approve'}).status == 'completed'


def test_audit_is_idempotent_and_masks_secrets(tmp_path):
    secret = 'ghp_' + 'A'*32
    state = {'thread_id': 'audit', 'issues': [{'description': secret}], 'diff': DIFF}
    decision = {'action': 'reject', 'reviewer': 'qa', 'comment': secret}
    first = record_approval(tmp_path/'traces', state, decision, [])
    assert record_approval(tmp_path/'traces', state, decision, []) == first
    rows = audit(tmp_path)
    assert len(rows) == 1 and secret not in json.dumps(rows, ensure_ascii=False)


def test_reworded_rejected_finding_stays_dismissed_after_retry(tmp_path):
    calls = []

    def analyze(_):
        calls.append(True)
        return AnalysisResult(complete=len(calls) > 1, issues=[ReviewIssue(confidence=0.8, file_path='calc.py', line_number=2,
            category='logic', severity='warning', description='First proposal' if len(calls) == 1 else 'Reworded proposal')])

    review = ReviewWorkflow(config=config(tmp_path), analyzer=analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    pending = review.start(DIFF, thread_id='reject-retry', skip_empty_review=True)
    assert review.resume(pending.thread_id, {'action': 'reject'}).status == 'incomplete'
    result = review.retry_incomplete(pending.thread_id)
    assert result.status == 'completed' and result.issues[0]['review_status'] == 'dismissed'
    assert 'Reworded proposal' not in result.report
