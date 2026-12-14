"""Persistent per-workspace repository allowlist and read/write scope policy for pr-tools."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Literal

from github_integration.github_client import validate_repo_parts
from pr_tools.audit import MCPAudit, call_id

RepoScope = Literal['read', 'read_write']
VALID_SCOPES: frozenset[str] = frozenset({'read', 'read_write'})
_POLICY_TABLE = """
CREATE TABLE IF NOT EXISTS mcp_repo_policy (
    repo_key TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    scope TEXT NOT NULL CHECK(scope IN ('read', 'read_write', 'removed')),
    updated_at TEXT NOT NULL
)
"""


def _normalize_repo(owner: str, repo: str) -> tuple[tuple[str, str], str, str]:
    validate_repo_parts(owner, repo)
    key_tuple = (owner.casefold(), repo.casefold())
    return key_tuple, f'{key_tuple[0]}/{key_tuple[1]}', f'{owner}/{repo}'


class RepositoryPolicy:
    """Thread-safe, SQLite-backed repository allowlist with per-repo read/read_write scope.

    Implements the container protocol over ``(owner_lower, repo_lower)`` tuples so existing
    callers using ``in``, ``len``, and iteration continue to work unchanged.
    """

    def __init__(
        self,
        default_repositories: Iterable[tuple[str, str]],
        audit_dir: str | Path,
        *,
        default_scope: RepoScope = 'read_write',
    ) -> None:
        if default_scope not in VALID_SCOPES:
            raise ValueError(f'Scope không hợp lệ: {default_scope}')
        self.audit_dir = Path(audit_dir)
        self.db_path = self.audit_dir / 'mcp_audit.sqlite3'
        self.audit = MCPAudit(self.audit_dir)
        self.default_scope: RepoScope = default_scope
        self._lock = RLock()
        self._defaults: dict[tuple[str, str], str] = {}
        for owner, repo in default_repositories:
            key_tuple, _, full_name = _normalize_repo(owner, repo)
            self._defaults[key_tuple] = full_name

    def _load_overrides(self) -> dict[tuple[str, str], tuple[str, str]]:
        if not self.db_path.is_file():
            return {}
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mcp_repo_policy'"
            ).fetchone()
            if not exists:
                return {}
            rows = db.execute('SELECT repo_key, full_name, scope FROM mcp_repo_policy').fetchall()
        overrides: dict[tuple[str, str], tuple[str, str]] = {}
        for repo_key, full_name, scope in rows:
            parts = str(repo_key).split('/', 1)
            if len(parts) == 2:
                overrides[(parts[0], parts[1])] = (str(full_name), str(scope))
        return overrides

    def _effective(self) -> dict[tuple[str, str], tuple[str, RepoScope, str]]:
        with self._lock:
            overrides = self._load_overrides()
            effective: dict[tuple[str, str], tuple[str, RepoScope, str]] = {
                key: (full_name, self.default_scope, 'env')
                for key, full_name in self._defaults.items()
            }
            for key, (full_name, scope) in overrides.items():
                if scope == 'removed':
                    effective.pop(key, None)
                elif scope in VALID_SCOPES:
                    source = 'env' if key in self._defaults else 'custom'
                    effective[key] = (full_name, scope, source)  # type: ignore[assignment]
            return effective

    def __contains__(self, item: object) -> bool:
        if not isinstance(item, tuple) or len(item) != 2:
            return False
        owner, repo = item
        if not isinstance(owner, str) or not isinstance(repo, str):
            return False
        return (owner.casefold(), repo.casefold()) in self._effective()

    def __len__(self) -> int:
        return len(self._effective())

    def __iter__(self) -> Iterator[tuple[str, str]]:
        return iter(sorted(self._effective().keys()))

    def scope_for(self, owner: str, repo: str) -> RepoScope | None:
        validate_repo_parts(owner, repo)
        entry = self._effective().get((owner.casefold(), repo.casefold()))
        return entry[1] if entry else None

    def allows_write(self, owner: str, repo: str) -> bool:
        return self.scope_for(owner, repo) == 'read_write'

    def list_entries(self) -> list[dict[str, str]]:
        effective = self._effective()
        return [
            {'full_name': full_name, 'scope': scope, 'source': source}
            for _, (full_name, scope, source) in sorted(effective.items(), key=lambda pair: pair[0])
        ]

    def set_repo(self, owner: str, repo: str, scope: RepoScope) -> dict[str, str]:
        if scope not in VALID_SCOPES:
            raise ValueError('Quyền MCP chỉ hỗ trợ read hoặc read_write.')
        key_tuple, repo_key, full_name = _normalize_repo(owner, repo)
        now = datetime.now(UTC).isoformat()
        with self._lock:
            self.audit_dir.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.db_path, timeout=10)) as db, db:
                db.execute(_POLICY_TABLE)
                db.execute(
                    """
                    INSERT INTO mcp_repo_policy (repo_key, full_name, scope, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(repo_key) DO UPDATE SET
                        full_name=excluded.full_name,
                        scope=excluded.scope,
                        updated_at=excluded.updated_at
                    """,
                    (repo_key, full_name, scope, now),
                )
            self.audit.record(
                call_id=call_id(),
                operation='policy_grant',
                scope='write' if scope == 'read_write' else 'read',
                result='ok',
                duration_ms=0,
                subject={'repo': full_name},
            )
            source = 'env' if key_tuple in self._defaults else 'custom'
            return {'full_name': full_name, 'scope': scope, 'source': source}

    def remove_repo(self, owner: str, repo: str) -> None:
        key_tuple, repo_key, full_name = _normalize_repo(owner, repo)
        now = datetime.now(UTC).isoformat()
        with self._lock:
            self.audit_dir.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.db_path, timeout=10)) as db, db:
                db.execute(_POLICY_TABLE)
                if key_tuple in self._defaults:
                    db.execute(
                        """
                        INSERT INTO mcp_repo_policy (repo_key, full_name, scope, updated_at)
                        VALUES (?, ?, 'removed', ?)
                        ON CONFLICT(repo_key) DO UPDATE SET
                            full_name=excluded.full_name,
                            scope='removed',
                            updated_at=excluded.updated_at
                        """,
                        (repo_key, full_name, now),
                    )
                else:
                    db.execute('DELETE FROM mcp_repo_policy WHERE repo_key=?', (repo_key,))
            self.audit.record(
                call_id=call_id(),
                operation='policy_revoke',
                scope='read',
                result='ok',
                duration_ms=0,
                subject={'repo': full_name},
            )
