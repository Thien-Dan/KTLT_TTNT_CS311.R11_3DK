import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

DEFAULT_DB_PATH = "logs/checkpoints.db"

def get_sqlite_checkpointer(db_path: str = DEFAULT_DB_PATH) -> SqliteSaver:
    """
    Khởi tạo SqliteSaver và tự động tạo thư mục chứa file DB nếu chưa có.
    """
    path_obj = Path(db_path)
    path_obj.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(path_obj), timeout=30.0, check_same_thread=False)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            pass
        checkpointer = SqliteSaver(conn)
        checkpointer.setup()
        return checkpointer
    except Exception:
        conn.close()
        raise