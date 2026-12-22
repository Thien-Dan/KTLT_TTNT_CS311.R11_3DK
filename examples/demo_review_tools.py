"""No API key required. Demonstrates diff extraction and code search through the dispatcher."""
import json
from pathlib import Path

from agent.dispatcher import ToolDispatcher
from tools import register_task_b_tools

PATCH = """diff --git a/review.py b/review.py
--- a/review.py
+++ b/review.py
@@ -1 +1 @@
-print("old")
+print("new")
"""
def main() -> None:
    dispatcher = register_task_b_tools(ToolDispatcher(), Path(__file__).resolve().parents[1], supplied_diff=PATCH)
    for name, arguments in [
        ("git_diff_extractor", {}),
        ("codebase_search", {"query": "class ToolDispatcher", "file_pattern": "*.py"}),
    ]:
        result = dispatcher.dispatch(name, arguments)
        print(f"{name} | success={result.success}")
        print(json.dumps(json.loads(result.output), ensure_ascii=False, indent=2)[:3000])


if __name__ == "__main__":
    main()
