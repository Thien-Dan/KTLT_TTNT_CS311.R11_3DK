"""Durable human decision audit and approval deadlines."""

import ast
import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent.redaction import redact


def approval_window(seconds):
    requested = datetime.now(UTC)
    return requested.isoformat(), (requested + timedelta(seconds=seconds)).isoformat()


def approval_expired(deadline):
    if not deadline:
        return False
    try:
        return datetime.now(UTC) >= datetime.fromisoformat(deadline)
    except (TypeError, ValueError):
        return True


def record_approval(log_dir, state, decision, updated):
    """Insert once across checkpoint replay; store only redacted decision content."""
    payload = {'thread_id': state['thread_id'], 'review_revision': state.get('review_revision', 0),
        'github_pr': state.get('github_pr'), 'snapshot_sha256': hashlib.sha256(state.get('diff', '').encode()).hexdigest(),
        'decision': decision, 'before': state.get('issues', []), 'after': updated}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    event_id = hashlib.sha256(raw.encode()).hexdigest()
    record = json.loads(redact(raw))
    record.update(event_id=event_id, timestamp=datetime.now(UTC).isoformat())
    path = Path(log_dir) / 'approval_audit.sqlite3'
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    try:
        with connection:
            connection.execute('CREATE TABLE IF NOT EXISTS approval_audit (event_id TEXT PRIMARY KEY, record TEXT NOT NULL)')
            connection.execute('INSERT OR IGNORE INTO approval_audit VALUES (?,?)',
                (event_id, json.dumps(record, ensure_ascii=False)))
    finally:
        connection.close()
    return event_id


def finding_key(issue):
    return (issue.get('file_path'), issue.get('side') or 'NEW', issue.get('line_number'))


def code_anchor(issue):
    excerpts = [row.get('excerpt', '') for row in issue.get('code_evidence', [])]
    text = '\n'.join(excerpts).strip()
    if not text:
        return None
    try:
        text = ast.dump(ast.parse(text), include_attributes=False)
    except (SyntaxError, ValueError, RecursionError):
        pass
    return issue.get('file_path'), issue.get('side') or 'NEW', text


def rejection_ledger(state, updated):
    rejected = {finding_key(issue): issue for issue in state.get('rejected_findings', [])}
    retained = {finding_key(issue) for issue in updated}
    for issue in [*state.get('issues', []), *updated]:
        if issue.get('review_status') == 'dismissed' or finding_key(issue) not in retained:
            rejected[finding_key(issue)] = {key: issue.get(key) for key in
                ('file_path', 'side', 'line_number', 'category', 'description', 'code_evidence')}
            rejected[finding_key(issue)]['side'] = issue.get('side') or 'NEW'
    return list(rejected.values())


def preserve_rejections(state, issues):
    # shortcut: rejecting a code anchor suppresses every category there; distinct defects at that statement need a new review.
    rejected = {finding_key(issue) for issue in state.get('rejected_findings', [])}
    anchors = {code_anchor(issue) for issue in state.get('rejected_findings', [])} - {None}
    return [dict(issue, review_status='dismissed', rejection_reason='prior_human_rejection')
            if finding_key(issue) in rejected or code_anchor(issue) in anchors else issue for issue in issues]
