"""Append safe metadata to a local MCP trace and SQLite audit log."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from uuid import uuid4

_lock = Lock()


class MCPAudit:
    def __init__(self, directory):
        self.directory = Path(directory)

    def record(self, *, call_id, operation, scope, result, duration_ms, subject=None, thread_id=None):
        event = {
            'event': 'mcp_call',
            'id': call_id,
            'timestamp': datetime.now(UTC).isoformat(),
            'operation': operation,
            'scope': scope,
            'result': result,
            'duration_ms': duration_ms,
        }
        if subject:
            event['subject'] = subject
        if thread_id:
            event['thread_id'] = thread_id
        encoded = json.dumps(event, ensure_ascii=False)
        self.directory.mkdir(parents=True, exist_ok=True)
        with _lock:
            with closing(sqlite3.connect(self.directory / 'mcp_audit.sqlite3', timeout=10)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS mcp_audit (id TEXT PRIMARY KEY, record TEXT NOT NULL)')
                db.execute('INSERT INTO mcp_audit VALUES (?,?) ON CONFLICT(id) DO UPDATE SET record=excluded.record',
                           (call_id, encoded))
            with (self.directory / 'mcp_trace.jsonl').open('a', encoding='utf-8') as trace:
                trace.write(encoded + '\n')

    def recent_tools(self):
        path = (self.directory / 'mcp_audit.sqlite3').resolve()
        if not path.is_file():
            return []
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=3)) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mcp_audit'"
            ).fetchone()
            if not exists:
                return []
            rows = db.execute("""
                SELECT record FROM mcp_audit
                WHERE json_extract(record, '$.operation') NOT IN
                    ('list_tools', 'list_resources', 'list_resource_templates')
                ORDER BY rowid DESC LIMIT 30
            """).fetchall()
        return [json.loads(row[0]) for row in rows]


def call_id():
    return uuid4().hex
