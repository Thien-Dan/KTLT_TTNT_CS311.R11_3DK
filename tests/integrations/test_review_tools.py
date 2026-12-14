"""Task B offline acceptance tests; no API token required."""
import json
import subprocess

from agent.dispatcher import ToolDispatcher
from tools import codebase_search, git_diff_extractor, register_task_b_tools

PATCH = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -3,2 +3,3 @@
-old = 1
+new = 2
+print(new)
 context
"""

def test_b1_diff_line_numbers(tmp_path):
    data = git_diff_extractor(tmp_path, diff_text=PATCH)
    assert data["success"] and data["file_count"] == 1
    h = data["files"][0]["hunks"][0]
    assert h["removed"][0] == {"line": 3, "code": "old = 1"}
    assert h["added"][0] == {"line": 3, "code": "new = 2"}
    assert h["added"][1]["line"] == 4

def test_b1_empty_and_wrong_path(tmp_path):
    assert git_diff_extractor(tmp_path, diff_text="")["files"] == []
    assert git_diff_extractor(tmp_path, diff_text=PATCH, file_path="no.py")["files"] == []
    assert not git_diff_extractor(tmp_path, diff_text=PATCH, file_path="../outside")["success"]
    assert not git_diff_extractor(tmp_path, diff_text=PATCH, file_path="/etc/passwd")["success"]

def test_b1_limit_and_missing_diff(tmp_path):
    assert not git_diff_extractor(tmp_path, diff_text="x" * 200001)["success"]
    assert not git_diff_extractor(tmp_path)["success"]

def test_b1_local_git(tmp_path):
    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "b@example.com")
    git("config", "user.name", "Team B")
    f = tmp_path / "app.py"
    f.write_text("value = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    f.write_text("value = 2\n")
    assert git_diff_extractor(tmp_path, source="working_tree")["files"][0]["added_count"] == 1
    git("add", ".")
    assert git_diff_extractor(tmp_path, source="staged")["files"][0]["removed_count"] == 1
    assert git_diff_extractor(tmp_path, source="commit", revision="HEAD")["success"]
    assert not git_diff_extractor(tmp_path, source="commit", revision="--upload-pack=evil")["success"]

def test_b2_search_and_line_numbers(tmp_path):
    f = tmp_path / "main.py"
    f.write_text("first\ndef payment():\n    return 1\n")
    result = codebase_search(tmp_path, "payment")
    assert result["success"]
    assert result["matches"][0]["file_path"] == "main.py"
    assert result["matches"][0]["line"] == 2
    assert codebase_search(tmp_path, "PAYMENT", case_sensitive=True)["matches"] == []

def test_b2_private_files_and_invalid_args(tmp_path):
    (tmp_path / ".env").write_text("SECRET_FIND=abcd")
    (tmp_path / "credentials.json").write_text("SECRET_FIND=abcd")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "a.py").write_text("SECRET_FIND=abcd")
    (tmp_path / "visible.py").write_text("SECRET_FIND=abcd")
    assert [m["file_path"] for m in codebase_search(tmp_path, "SECRET_FIND")["matches"]] == ["visible.py"]
    assert not codebase_search(tmp_path, "", max_results=2)["success"]

def test_b2_limits(tmp_path):
    (tmp_path / "many.py").write_text("find_me\n" * 100)
    r = codebase_search(tmp_path, "find_me", max_results=3)
    assert len(r["matches"]) == 3 and r["truncated"]

def test_b3_registration_and_real_dispatch(tmp_path):
    (tmp_path / "hello.py").write_text("def hello():\n    pass\n")
    dispatcher = register_task_b_tools(ToolDispatcher(), tmp_path, supplied_diff=PATCH)
    assert {"git_diff_extractor", "codebase_search"} <= set(dispatcher.list_tool_names())
    assert len(dispatcher.to_openai_tools()) == 2
    a = dispatcher.dispatch("git_diff_extractor", {})
    b = dispatcher.dispatch("codebase_search", {"query": "hello"})
    assert a.success and b.success
    assert json.loads(a.output)["file_count"] == 1
    assert json.loads(b.output)["matches"][0]["line"] == 1

def test_b3_invalid_tool_args_are_caught(tmp_path):
    dispatcher = register_task_b_tools(ToolDispatcher(), tmp_path)
    outcome = dispatcher.dispatch("codebase_search", {"query": "", "max_results": 999})
    assert not outcome.success
