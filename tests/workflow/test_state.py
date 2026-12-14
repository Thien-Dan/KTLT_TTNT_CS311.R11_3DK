"""Unit tests for AgentState and associated models."""

from agent.state import AgentState, StepLog, ToolCallRecord


def test_agent_state_initialization():
    state = AgentState(
        task_id="task-001",
        task_description="Review authentication PR",
        code_context="diff --git a/auth.py b/auth.py",
        max_iterations=5,
    )
    assert state.task_id == "task-001"
    assert state.iteration == 0
    assert state.max_iterations == 5
    assert not state.is_finished
    assert not state.should_terminate()


def test_agent_state_step_logging():
    state = AgentState(task_id="test", task_description="test")
    step = StepLog(
        step_number=1,
        thought="I should inspect the diff",
        action="git_diff_extractor",
        action_input={"file": "main.py"},
        observation="diff content...",
    )
    state.add_step(step)
    assert len(state.steps) == 1
    assert state.get_last_observation() == "diff content..."


def test_agent_state_max_iteration_guardrail():
    state = AgentState(task_id="test", task_description="test", max_iterations=3)
    for _ in range(3):
        state.increment_iteration()
    assert state.should_terminate()


def test_tool_call_recording():
    state = AgentState(task_id="test", task_description="test")
    record = ToolCallRecord(
        tool_name="git_diff_extractor",
        tool_args={"file": "auth.py"},
        output="added line 5",
        success=True,
    )
    state.record_tool_call(record)
    assert len(state.tool_calls) == 1
    assert state.tool_calls[0].success
