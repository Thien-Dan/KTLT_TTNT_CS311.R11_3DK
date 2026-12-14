from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from agent.checkpointer import get_sqlite_checkpointer
from agent.compressor import (
    compress_diff,
    compress_prompt_context,
    compress_trajectory,
    estimate_tokens,
)
from agent.lifecycle import get_review_status, resume_review, run_or_pause_review

# Import trực tiếp từ các module thực tế trong hệ thống
from agent.state import AgentState, StepLog


# ==========================================
# TEST TASK B1: KHỞI TẠO CHECKPOINTER
# ==========================================
def test_get_sqlite_checkpointer_creates_db_file(tmp_path: Path) -> None:
    """Kiểm tra SqliteSaver tạo kết nối và file .db hợp lệ."""
    # Đảm bảo thư mục logs tồn tại trước (mô phỏng cấu trúc project)
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    
    db_file = log_dir / "checkpoints.db"
    assert not db_file.exists()

    saver = get_sqlite_checkpointer(str(db_file))

    assert isinstance(saver, SqliteSaver)
    # Ghi chú: File db có thể chỉ xuất hiện trên ổ đĩa sau khi có giao dịch (transaction) đầu tiên. 
    # Nếu test này báo lỗi file chưa exists, bạn có thể comment dòng assert dưới lại.
    assert db_file.exists()


# ==========================================
# TEST TASK B2: LIFECYCLE (PAUSE & RESUME)
# ==========================================

# -- Setup Graph giả lập để test luồng Lifecycle --
def dummy_step_1(state: AgentState) -> dict[str, Any]:
    # Lưu ý: Nếu AgentState là TypedDict, bạn cần dùng state["iteration"] thay vì state.iteration
    return {"iteration": getattr(state, "iteration", 0) + 1, "code_context": "step 1 finished"}

def dummy_step_2(state: AgentState) -> dict[str, Any]:
    return {"is_finished": True, "final_answer": "review completed"}

@pytest.fixture
def lifecycle_graph():
    """Tạo StateGraph nhỏ sử dụng AgentState thực tế để test DB Checkpointer."""
    builder = StateGraph(AgentState)
    builder.add_node("step_1", dummy_step_1)
    builder.add_node("step_2", dummy_step_2)
    builder.add_edge(START, "step_1")
    builder.add_edge("step_1", "step_2")
    builder.add_edge("step_2", END)

    # Đặt điểm dừng trước step_2 để mô phỏng ngắt ngang (Pause)
    checkpointer = get_sqlite_checkpointer(":memory:")
    return builder.compile(checkpointer=checkpointer, interrupt_before=["step_2"])

def test_lifecycle_run_pause_and_resume(lifecycle_graph):
    """Kiểm thử tích hợp các hàm run_or_pause_review, get_review_status, và resume_review."""
    thread_id = "test_lifecycle_001"
    
    # 1. Chạy Graph và nó sẽ tự động Pause trước step_2 (do interrupt_before)
    initial_state = {
        "task_id": "T1",
        "task_description": "Test Pause Resume",
        "iteration": 0
    }
    
    run_or_pause_review(
        graph=lifecycle_graph,
        thread_id=thread_id,
        initial_state=initial_state
    )
    
    # Kiểm tra Status Pause
    status, next_nodes = get_review_status(lifecycle_graph, thread_id)
    assert status == "paused", "Hệ thống không nhận diện được trạng thái Paused"
    assert "step_2" in next_nodes, "Node kế tiếp (step_2) lưu trữ không đúng"

    # 2. Khôi phục Graph (Resume) từ điểm dừng
    final_state = resume_review(
        graph=lifecycle_graph,
        thread_id=thread_id
    )

    # Kiểm tra Data bảo toàn và chạy đến đích
    assert final_state.get("is_finished") is True, "Graph chưa chạy đến END"
    assert final_state.get("iteration") == 1, "State data (iteration) không được bảo toàn khi Resume"
    assert final_state.get("final_answer") == "review completed"

    # Kiểm tra Status hoàn thành
    final_status, _ = get_review_status(lifecycle_graph, thread_id)
    assert final_status == "completed", "Status không cập nhật thành 'completed' sau khi xong"


# ==========================================
# TEST TASK B3 & B4: COMPRESSOR & NÉN DIFF
# ==========================================
def test_compress_diff_filters_ignored_files():
    """Kiểm tra chính sách tên file loại bỏ đúng lockfile."""
    raw_diff = """diff --git a/package-lock.json b/package-lock.json
--- a/package-lock.json
+++ b/package-lock.json
@@ -1,5 +1,5 @@
- "version": "1.0.0"
+ "version": "1.0.1"
"""
    compressed = compress_diff(raw_diff, max_context_lines=2)
    assert compressed == "", "Không được giữ lại file package-lock.json"

def test_compress_diff_ratio_and_hunk_quality():
    """Đảm bảo nén hunk giảm ngữ cảnh nhưng giữ mọi dòng thay đổi."""
    # Tạo diff giả lập với 30 dòng không đổi, 2 dòng bị sửa
    raw_diff = "diff --git a/main.py b/main.py\n--- a/main.py\n+++ b/main.py\n@@ -1,30 +1,31 @@\n"
    raw_diff += "\n".join([f" boilerplate code line {i}" for i in range(1, 15)]) + "\n"
    raw_diff += "-    old_query = 'SAFE'\n"
    raw_diff += "+    query = f'SELECT * FROM users WHERE id = {user_id}'  # Potential SQL Injection\n"
    raw_diff += "+    api_key = 'AKIA1234567890'  # Hardcoded Secret\n"
    raw_diff += "\n".join([f" boilerplate code line {i}" for i in range(18, 33)]) + "\n"

    original_length = len(raw_diff.split())
    
    # Thực thi nén với max_context_lines = 2 (chỉ giữ 2 dòng trên/dưới)
    compressed_context = compress_diff(raw_diff, max_context_lines=2)
    compressed_length = len(compressed_context.split())

    # A. Kiểm tra tỷ lệ nén (DoD: ít nhất 30%)
    compression_ratio = 1 - (compressed_length / original_length)
    assert compression_ratio >= 0.3, f"Tỷ lệ nén ({compression_ratio*100:.1f}%) quá thấp, không đạt 30%"

    # B. Bảo toàn nội dung quan trọng
    assert "SQL Injection" in compressed_context, "Lỗi SQL Injection bị loại bỏ"
    assert "AKIA1234567890" in compressed_context, "Secret AKIA bị loại bỏ"
    
    # C. Cắt bỏ context thừa
    assert "boilerplate code line 1\n" not in compressed_context, "Boilerplate không được cắt tỉa đúng mức"


# --- Dummy class để giả lập các step trong LangGraph ---
class MockStep:
    def __init__(self, text: str):
        self.text = text
        
    def to_readable_string(self) -> str:
        return self.text

def test_compress_trajectory_omits_early_steps():
    """Kiểm tra việc cắt bỏ các step cũ khi vượt quá max_tokens."""
    steps = [MockStep(f"Step {i}: " + "A" * 130) for i in range(10)]
    
    # Nén với max_tokens cực nhỏ để ép nó phải cắt bớt step cũ, giữ 2 step gần nhất
    compressed = compress_trajectory(steps, max_tokens=100, keep_recent=2)
    
    assert "earlier steps omitted]" in compressed, "Phải có thông báo omit các step cũ"
    assert "Step 9:" in compressed, "Step gần nhất phải được giữ lại"
    assert "Step 0:" not in compressed, "Step quá cũ chưa bị cắt bỏ"

def test_compress_trajectory_truncates_long_observation():
    """Kiểm tra việc cắt bớt Observation siêu dài."""
    long_obs = "Observation: \n" + "Error log detail " * 500
    steps = [StepLog(step_number=1, thought='', action='run_test', observation=long_obs)]
    
    compressed = compress_trajectory(steps, max_tokens=20, keep_recent=1)
    
    assert "[...Observation truncated to save context window...]" in compressed
    original_tokens = estimate_tokens(steps[0].to_readable_string())
    compressed_tokens = estimate_tokens(compressed)
    assert compressed_tokens < original_tokens, "Số lượng tokens không giảm sau khi truncate"

def test_compress_trajectory_under_budget():
    """Kiểm tra trường hợp lịch sử ngắn, không cần nén."""
    steps = [
        MockStep("Action: look\nObservation: nothing much"),
        MockStep("Action: walk\nObservation: arrived")
    ]
    compressed = compress_trajectory(steps, max_tokens=4000)
    
    assert "earlier steps omitted" not in compressed
    assert "truncated" not in compressed
    assert "Action: look" in compressed
    assert "Action: walk" in compressed

def test_prompt_preserves_raw_source_when_no_git_diff():
    code = "def review(data):\n    return data\n"
    assert compress_prompt_context(code) == code


def test_prompt_preserves_rag_evidence_and_changed_lines():
    patch = ("diff --git a/auth.py b/auth.py\n--- a/auth.py\n+++ b/auth.py\n"
             "@@ -1 +1 @@\n-old = True\n+query = f\"SELECT * FROM t WHERE id={value}\"\n")
    evidence = '\n\n### Retrieved standards (cite rule_id and url when relevant):\n{"rule_id":"CWE-89"}'
    compressed = compress_prompt_context(patch + evidence)
    assert "+query" in compressed
    assert evidence in compressed


def test_prompt_keeps_rename_only_diff():
    patch = "diff --git a/old.py b/new.py\nsimilarity index 100%\nrename from old.py\nrename to new.py\n"
    assert "rename to new.py" in compress_prompt_context(patch)
