"""Unit tests for the Core ReAct Agent Loop (Task A1)."""

import json
import os

import pytest

from agent.config import AgentConfig
from agent.dispatcher import ToolDispatcher
from agent.logger import AgentLogger
from agent.loop import ReActAgent
from agent.state import TokenUsage


def test_react_agent_multi_turn_execution(tmp_path):
    """Test standard multi-turn ReAct reasoning loop with mock LLM engine."""
    dispatcher = ToolDispatcher()

    @dispatcher.register(
        name="git_diff_extractor",
        description="Extract diff from file",
        parameters={
            "type": "object",
            "properties": {"file_path": {"type": "string"}},
            "required": ["file_path"],
        },
    )
    def diff_extractor(file_path: str) -> str:
        return "+ def authenticate(): return eval(untrusted_input)"

    # Scripted LLM turns
    responses = [
        # Turn 1: Call diff tool
        json.dumps({
            "thought": "Need to check code changes in auth.py.",
            "action": "git_diff_extractor",
            "action_input": {"file_path": "auth.py"},
        }),
        # Turn 2: Analyze observation and deliver Final Review
        json.dumps({
            "thought": "Found dangerous eval() call with untrusted input.",
            "final_answer": "## Code Review\nFound Critical Remote Code Execution risk using eval() on line 1.",
        }),
    ]
    call_index = 0

    def mock_llm_engine(messages: list[dict[str, str]]) -> tuple[str, TokenUsage]:
        nonlocal call_index
        text = responses[call_index]
        call_index += 1
        return text, TokenUsage(prompt_tokens=100, completion_tokens=50)

    logger = AgentLogger(log_dir=str(tmp_path), console_enabled=False, session_id="test_loop_01")
    agent = ReActAgent(dispatcher=dispatcher, logger=logger, llm_engine=mock_llm_engine)

    state = agent.run(task_id="PR-01", code_context="diff --git a/auth.py b/auth.py")

    assert state.is_finished
    assert state.iteration == 2
    assert len(state.steps) == 2
    assert "eval(untrusted_input)" in state.steps[0].observation
    assert "Remote Code Execution" in state.final_answer
    assert state.token_usage.total_tokens == 300


def test_react_agent_max_iterations_guardrail(tmp_path):
    """Test safe circuit breaker when LLM loops forever."""
    dispatcher = ToolDispatcher()

    @dispatcher.register(name="ping", description="Ping tool")
    def ping():
        return "pong"

    # Infinite tool calling response
    def infinite_llm(messages: list[dict[str, str]]) -> tuple[str, TokenUsage]:
        return (
            json.dumps({"thought": "Pinging...", "action": "ping", "action_input": {}}),
            TokenUsage(prompt_tokens=50, completion_tokens=20),
        )

    logger = AgentLogger(log_dir=str(tmp_path), console_enabled=False, session_id="test_guardrail")
    cfg = AgentConfig(max_iterations=4)
    agent = ReActAgent(config=cfg, dispatcher=dispatcher, logger=logger, llm_engine=infinite_llm)

    state = agent.run(task_id="PR-LOOP", code_context="code...")

    assert state.is_finished
    assert state.iteration == 4
    assert "Stopped by Safe Guardrail" in state.final_answer


def test_react_agent_stuck_detection(tmp_path):
    """Test that repeating the identical tool call triggers stuck warning."""
    dispatcher = ToolDispatcher()

    @dispatcher.register(name="repeat_tool", description="Tool")
    def repeat_tool():
        return "result"

    turn_count = 0

    def stuck_llm(messages: list[dict[str, str]]) -> tuple[str, TokenUsage]:
        nonlocal turn_count
        turn_count += 1
        if turn_count < 3:
            return json.dumps({"thought": "Repeating...", "action": "repeat_tool", "action_input": {}}), TokenUsage()
        return json.dumps({"thought": "Done after warning.", "final_answer": "Finalized review."}), TokenUsage()

    logger = AgentLogger(log_dir=str(tmp_path), console_enabled=False, session_id="test_stuck")
    agent = ReActAgent(dispatcher=dispatcher, logger=logger, llm_engine=stuck_llm)

    state = agent.run(task_id="PR-STUCK", code_context="code...")

    assert state.is_finished
    # Turn 2 should have caught the repeated call and issued warning
    assert "Guardrail Warning" in state.steps[1].observation


def test_react_agent_live_deepseek_call(tmp_path):
    """Optional live test with DeepSeek API if API key is configured."""
    if os.getenv("RUN_LIVE_LLM_TESTS") != "1":
        pytest.skip("Live LLM tests require explicit RUN_LIVE_LLM_TESTS=1")
    api_key = os.getenv("DEEPSEEK_API_KEY", "")
    if not api_key or api_key == "your_deepseek_api_key_here":
        return

    dispatcher = ToolDispatcher()

    @dispatcher.register(
        name="syntax_check",
        description="Verify syntax correctness of Python code",
        parameters={
            "type": "object",
            "properties": {"code": {"type": "string"}},
            "required": ["code"],
        },
    )
    def check_syntax(code: str) -> str:
        return "Syntax valid. No compiler errors found."

    logger = AgentLogger(log_dir=str(tmp_path), console_enabled=False, session_id="test_live_deepseek")
    cfg = AgentConfig(max_iterations=3)
    agent = ReActAgent(config=cfg, dispatcher=dispatcher, logger=logger)

    diff = """
    @@ -1,4 +1,4 @@
    - def divide(a, b):
    -     return a / b
    + def divide(a, b):
    +     return a / b if b != 0 else None
    """

    state = agent.run(
        task_id="PR-LIVE-01",
        code_context=diff,
        task_description="Review this PR that fixes ZeroDivisionError in divide().",
    )

    assert state.is_finished
    assert state.final_answer is not None
    assert len(state.final_answer) > 20
