"""Durable successful specialist outputs and attempt costs for one review unit."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path


class SpecialistCache:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute("CREATE TABLE IF NOT EXISTS specialist_results (cache_key TEXT, role TEXT, result TEXT, PRIMARY KEY(cache_key,role))")
            conn.execute("CREATE TABLE IF NOT EXISTS specialist_attempts (cache_key TEXT, role TEXT, prompt INTEGER, completion INTEGER, calls INTEGER)")
            conn.execute("CREATE TABLE IF NOT EXISTS specialist_owners (cache_key TEXT PRIMARY KEY, thread_id TEXT)")
            if 'elapsed_ms' not in {row[1] for row in conn.execute('PRAGMA table_info(specialist_attempts)')}:
                conn.execute('ALTER TABLE specialist_attempts ADD COLUMN elapsed_ms REAL NOT NULL DEFAULT 0')

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def register(self, key, thread_id):
        with self.db() as conn:
            conn.execute('INSERT OR REPLACE INTO specialist_owners VALUES(?,?)', (key, thread_id))

    def delete_thread(self, thread_id):
        with self.db() as conn:
            for table in ('specialist_results', 'specialist_attempts'):
                conn.execute(f'DELETE FROM {table} WHERE cache_key IN (SELECT cache_key FROM specialist_owners WHERE thread_id=?)', (thread_id,))
            conn.execute('DELETE FROM specialist_owners WHERE thread_id=?', (thread_id,))

    @staticmethod
    def key(state, config, fingerprint):
        payload = {key: state.get(key) for key in ("thread_id", "diff", "knowledge", "related_diffs", "snapshot_diffs", "task_description", "review_source", "github_pr")}
        payload.update(version="verification-work-v94", corpus=fingerprint,
                       planned_questions=state.get('_planned_questions', []),
                       config={key: getattr(config, key) for key in ("model", "thinking", "base_url", "temperature", "max_iterations", "max_prompt_tokens", "max_completion_tokens", "impact_planner")})
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def get(self, key, role):
        with self.db() as conn:
            row = conn.execute("SELECT result FROM specialist_results WHERE cache_key=? AND role=?", (key, role)).fetchone()
        return json.loads(row[0]) if row else None

    def planning_costs(self, thread_id):
        """Include interrupted planner attempts even if its input/config cache key changed."""
        with self.db() as conn:
            return conn.execute(
                'SELECT COALESCE(SUM(a.prompt),0),COALESCE(SUM(a.completion),0),'
                'COALESCE(SUM(a.calls),0),COALESCE(SUM(a.elapsed_ms),0) '
                'FROM specialist_attempts a JOIN specialist_owners o ON o.cache_key=a.cache_key '
                'WHERE o.thread_id=? AND a.role=?', (thread_id, 'planner')).fetchone()

    def save(self, key, role, result):
        with self.db() as conn:
            conn.execute("INSERT OR REPLACE INTO specialist_results VALUES(?,?,?)", (key, role, json.dumps(result, ensure_ascii=False)))

    def attempt(self, key, role, usage, calls, elapsed_ms=0):
        with self.db() as conn:
            conn.execute("INSERT INTO specialist_attempts(cache_key,role,prompt,completion,calls,elapsed_ms) VALUES(?,?,?,?,?,?)", (key, role, usage.prompt_tokens, usage.completion_tokens, calls, elapsed_ms))

    def duration(self, key):
        with self.db() as conn:
            return conn.execute('SELECT COALESCE(SUM(elapsed_ms),0) FROM specialist_attempts WHERE cache_key=?', (key,)).fetchone()[0]

    def costs(self, key):
        with self.db() as conn:
            row = conn.execute("SELECT COALESCE(SUM(prompt),0),COALESCE(SUM(completion),0),COALESCE(SUM(calls),0) FROM specialist_attempts WHERE cache_key=?", (key,)).fetchone()
        return row

    def ensure_cost_floor(self, key, previous_unit):
        """Persist historical billing before new attempts, including paused ones."""
        usage = previous_unit.get('token_usage', {})
        with self.db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            prompt, completion, calls, elapsed = conn.execute(
                'SELECT COALESCE(SUM(prompt),0),COALESCE(SUM(completion),0),'
                'COALESCE(SUM(calls),0),COALESCE(SUM(elapsed_ms),0) FROM specialist_attempts WHERE cache_key=?',
                (key,)).fetchone()
            delta = (max(0, usage.get('prompt_tokens', 0) - prompt),
                     max(0, usage.get('completion_tokens', 0) - completion),
                     max(0, previous_unit.get('model_calls', 0) - calls),
                     max(0, previous_unit.get('processing_ms', 0) - elapsed))
            if any(delta):
                conn.execute('INSERT INTO specialist_attempts(cache_key,role,prompt,completion,calls,elapsed_ms) '
                             'VALUES(?,?,?,?,?,?)', (key, '__historical__', *delta))
