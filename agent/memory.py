"""Externalized tool output memory management to protect context window."""

import sqlite3
import uuid
from contextlib import closing
from pathlib import Path


class ExternalMemory:
    """Stores oversized tool execution outputs in SQLite to preserve context budget."""

    DEFAULT_THRESHOLD: int = 6000  # Characters before externalizing

    def __init__(self, db_path: str = "logs/checkpoints.db", threshold: int = DEFAULT_THRESHOLD) -> None:
        self.db_path = db_path
        self.threshold = threshold
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _init_db(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tool_output_memory (
                    ref_id TEXT PRIMARY KEY,
                    tool_name TEXT NOT NULL,
                    char_count INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.commit()

    def maybe_store(self, tool_name: str, output: str) -> tuple[str, str | None]:
        """If output exceeds threshold, store it and return (summary, ref_id). Else return (output, None)."""
        if len(output) <= self.threshold:
            return output, None

        ref_id = f"mem-{uuid.uuid4().hex}"
        lines = output.splitlines()
        preview = "\n".join(lines[:10])[:1200]
        summary = (
            f"[External Memory Reference: {ref_id}]\n"
            f"Tool '{tool_name}' returned {len(output)} chars ({len(lines)} lines). "
            f"Full content offloaded to prevent context overflow.\n"
            f"--- Preview (first 10 lines) ---\n{preview}\n..."
        )

        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO tool_output_memory (ref_id, tool_name, char_count, summary, content) VALUES (?, ?, ?, ?, ?)",
                (ref_id, tool_name, len(output), summary, output),
            )
            conn.commit()

        return summary, ref_id

    def retrieve(self, ref_id: str) -> str | None:
        """Fetch full original tool output by ref_id."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT content FROM tool_output_memory WHERE ref_id = ?",
                (ref_id,),
            ).fetchone()
        return row[0] if row else None
