"""End-to-end tests for the Agent Harness."""

from pydantic import BaseModel, Field

from agent.dispatcher import ToolDispatcher
from agent.harness import AgentHarness, MockLLM


class DiffExtractorArgs(BaseModel):
    file_path: str = Field(description="Path to file")
    context_lines: int = Field(default=3, description="Number of context lines")


def test_harness_multi_turn_successful_review():
    dispatcher = ToolDispatcher()

    @dispatcher.register(
        name="git_diff_extractor",
        description="Extract diff from file",
        args_schema=DiffExtractorArgs,
    )
    def get_diff(file_path: str, context_lines: int = 3) -> str:
        return "@@ -1,3 +1,4 @@\n+ import os\n+ os.system(user_input)"

    script = [
        # Step 1: Agent decides to extract diff
        """
        Thought: I need to inspect the code changes in auth.py.
        Action: git_diff_extractor
        Action Input: {"file_path": "auth.py", "context_lines": 3}
        """,
        # Step 2: Agent observes command injection and outputs final review
        """
        Thought: Found critical vulnerability: os.system with user_input (Command Injection).
        Final Answer: ## Security Review\nFound Command Injection on line 2. Suggest replacing with subprocess.run.
        """,
    ]

    llm = MockLLM(script=script)
    harness = AgentHarness(dispatcher=dispatcher, llm=llm, max_iterations=5)

    state = harness.run(task_id="test-sec-01", code_context="diff --git a/auth.py b/auth.py")

    assert state.is_finished
    assert state.iteration == 2
    assert len(state.steps) == 2
    assert len(state.tool_calls) == 1
    assert state.tool_calls[0].success
    assert "os.system(user_input)" in state.steps[0].observation
    assert "Command Injection" in state.final_answer


def test_harness_guardrail_infinite_loop_protection():
    dispatcher = ToolDispatcher()

    @dispatcher.register(name="dummy_tool", description="A dummy tool")
    def dummy():
        return "dummy result"

    # LLM script keeps calling dummy_tool forever
    infinite_script = [
        """
        Thought: Calling dummy tool again.
        Action: dummy_tool
        Action Input: {}
        """
    ] * 10

    llm = MockLLM(script=infinite_script)
    max_iter = 4
    harness = AgentHarness(dispatcher=dispatcher, llm=llm, max_iterations=max_iter)

    state = harness.run(task_id="test-loop-01", code_context="...")

    assert state.is_finished
    assert state.iteration == max_iter
    assert len(state.steps) == max_iter
    assert "Maximum iterations reached" in state.final_answer


def test_harness_tool_validation_error_and_recovery():
    dispatcher = ToolDispatcher()

    @dispatcher.register(
        name="strict_tool",
        description="Tool with strict integer argument",
        args_schema=DiffExtractorArgs,
    )
    def strict_tool(file_path: str, context_lines: int = 3):
        return f"Read {file_path}"

    # LLM passes invalid arguments first (missing required file_path)
    script = [
        """
        Thought: Trying with invalid arguments.
        Action: strict_tool
        Action Input: {"invalid_key": 123}
        """,
        """
        Thought: Tool returned validation error, now finishing.
        Final Answer: Handled validation error smoothly.
        """,
    ]

    llm = MockLLM(script=script)
    harness = AgentHarness(dispatcher=dispatcher, llm=llm, max_iterations=3)

    state = harness.run(task_id="test-validation", code_context="")

    assert state.is_finished
    assert state.iteration == 2
    assert not state.tool_calls[0].success
    assert "ValidationError" in state.steps[0].observation
    assert "Handled validation error smoothly" in state.final_answer


def test_harness_large_output_truncation():
    dispatcher = ToolDispatcher(max_output_chars=500)

    @dispatcher.register(name="huge_tool", description="Generates massive diff")
    def huge():
        return "A" * 5000

    result = dispatcher.dispatch("huge_tool", {})
    assert result.success
    assert len(result.output) < 700
    assert "Output truncated" in result.output
