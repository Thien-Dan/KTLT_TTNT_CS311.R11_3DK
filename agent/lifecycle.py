from collections.abc import Callable
from inspect import signature
from typing import Any

from langgraph.graph.state import CompiledStateGraph

TRANSIENT_KEYWORD_ERRORS = (
    "ratelimit",
    "rate_limit",
    "resourceexhausted",
    "429",
    "quota",
    "timeout",
    "connection",
)


def _is_transient_error(exc: Exception) -> bool:
    """Kiểm tra xem lỗi có phải do hết quota hoặc lỗi mạng tạm thời không."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, (ValueError, TypeError)):
        return False
    if getattr(exc, "status_code", None) in {429, 500, 502, 503, 504}:
        return True
    err_msg = f"{type(exc).__name__}: {exc!s}".lower()
    return any(keyword in err_msg for keyword in TRANSIENT_KEYWORD_ERRORS)


def _has_checkpoint(snapshot: Any) -> bool:
    """Kiểm tra snapshot có chứa dấu hiệu của checkpoint hay không."""
    if not snapshot:
        return False
    configurable = snapshot.config.get("configurable", {})
    return bool(configurable.get("checkpoint_id")) or bool(snapshot.values)


def run_or_pause_review(
    graph: CompiledStateGraph,
    thread_id: str,
    initial_state: dict[str, Any] | None = None,
    pause_signal: Callable[..., bool] | None = None,
) -> dict[str, Any]:
    """
    Chạy mới (khi có initial_state) hoặc chạy tiếp (khi initial_state=None).
    Tự động dừng an toàn khi có pause_signal() hoặc gặp lỗi Quota/Mạng.
    """
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 1000}

    try:
        needs_state = pause_signal is not None and bool(signature(pause_signal).parameters)
        # Persist each superstep before a callback can inspect get_state().
        # Async durability lets a no-argument pause callback see the prior file.
        for state in graph.stream(initial_state, config, stream_mode="values", durability="sync"):
            if pause_signal is not None and (
                pause_signal(state) if needs_state else pause_signal()
            ):
                break
    except Exception as exc:
        if not _is_transient_error(exc):
            raise
    snapshot = graph.get_state(config)
    return dict(snapshot.values) if snapshot and snapshot.values else {}


def resume_review(
    graph: CompiledStateGraph,
    thread_id: str,
    pause_signal: Callable[..., bool] | None = None,
) -> dict[str, Any]:
    """
        Nạp lại toàn bộ state từ logs/checkpoints.db qua thread_id và chạy tiếp từ node dừng.
    """
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = graph.get_state(config)

    if not _has_checkpoint(snapshot):
        raise ValueError(f"Không tìm thấy checkpoint nào cho thread_id='{thread_id}'")

    if not snapshot.next:
        return dict(snapshot.values)

    # Dynamic LangGraph interrupt() requires a reviewer decision, not invoke(None).
    # The human-review owner is ReviewWorkflow.resume(thread_id, decision).
    if any(getattr(task, "interrupts", ()) for task in getattr(snapshot, "tasks", ())):
        raise ValueError(
            "Thread is awaiting human review; use ReviewWorkflow.resume(thread_id, decision)."
        )

    return run_or_pause_review(
        graph=graph,
        thread_id=thread_id,
        initial_state=None,
        pause_signal=pause_signal,
    )


def get_review_status(graph: CompiledStateGraph, thread_id: str) -> tuple[str, tuple[str, ...]]:
    """
        Kiểm tra trạng thái phiên review
    """
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = graph.get_state(config)

    if not _has_checkpoint(snapshot):
        return "not_found", ()
    if any(getattr(task, "interrupts", ()) for task in getattr(snapshot, "tasks", ())):
        return "awaiting_review", snapshot.next
    if snapshot.next:
        return "paused", snapshot.next
    if snapshot.values.get("status") in {"failed", "incomplete"}:
        return snapshot.values["status"], ()
    return "completed", ()
