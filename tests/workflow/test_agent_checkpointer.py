from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from agent.checkpointer import get_sqlite_checkpointer


def test_get_sqlite_checkpointer_creates_db_file(tmp_path: Path) -> None:
    """Kiểm tra SqliteSaver tự tạo thư mục và file .db."""
    db_file = tmp_path / "logs" / "checkpoints.db"
    assert not db_file.exists()

    saver = get_sqlite_checkpointer(str(db_file))

    assert isinstance(saver, SqliteSaver)
    assert db_file.exists()