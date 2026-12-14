"""Simulation and Testing Harness for Code Review Agent.
Enables deterministic local testing and validation of the ReAct Loop,
Tool Dispatcher, and State Tracking without making live LLM API calls.
"""

from pathlib import Path

from agent.config import AgentConfig
from agent.dispatcher import ToolDispatcher, ToolExecutionResult
from agent.parser import AgentAction, ReActParser
from agent.state import AgentState, ReviewResult, StepLog, TokenUsage, ToolCallRecord


class MockLLM:
    """Mock LLM engine that serves scripted responses or custom callbacks."""

    def __init__(self, script: list[str] | None = None) -> None:
        self.script = script or []
        self.call_count = 0
        self.prompts_received: list[str] = []

    def generate(self, prompt: str) -> str:
        """Return next response from script or a default final answer."""
        self.prompts_received.append(prompt)
        if self.call_count < len(self.script):
            response = self.script[self.call_count]
            self.call_count += 1
            return response
        return "Final Answer: Default mock review completed."


class AgentHarness:
    """Execution harness to validate the ReAct loop contract and state transitions."""

    def __init__(self, dispatcher: ToolDispatcher, llm: MockLLM, max_iterations: int = 6) -> None:
        self.dispatcher = dispatcher
        self.llm = llm
        self.max_iterations = max_iterations

    def run(self, task_id: str, code_context: str, task_description: str = "Code Review") -> AgentState:
        """Run a complete simulated agent loop through the harness."""
        state = AgentState(
            task_id=task_id,
            task_description=task_description,
            code_context=code_context,
            max_iterations=self.max_iterations,
        )

        while not state.should_terminate():
            current_iter = state.increment_iteration()

            # Build prompt with history
            trajectory = state.format_trajectory_for_prompt()
            tools_schema = self.dispatcher.to_prompt_schema()
            prompt = (
                f"Task: {task_description}\n"
                f"Code Context:\n{code_context}\n\n"
                f"Available Tools:\n{tools_schema}\n\n"
                f"Previous Steps:\n{trajectory}\n\n"
                f"Step {current_iter}: Please provide your Thought and Action or Final Answer."
            )

            # 1. LLM step
            raw_response = self.llm.generate(prompt)

            # 2. Parse step
            action: AgentAction = ReActParser.parse(raw_response)

            # 3. Check for final answer
            if action.is_final or not action.tool_name:
                step_log = StepLog(
                    step_number=current_iter,
                    thought=action.thought or "Finalizing review.",
                    action=None,
                    action_input=None,
                    observation=None,
                )
                state.add_step(step_log)
                state.mark_finished(
                    final_answer=action.final_answer or raw_response,
                    review_result=ReviewResult(
                        summary=action.thought or "Review completed.",
                        raw_markdown=action.final_answer or raw_response,
                        total_steps=current_iter,
                    ),
                )
                break

            # 4. Dispatch tool
            exec_result: ToolExecutionResult = self.dispatcher.dispatch(
                tool_name=action.tool_name,
                arguments=action.tool_args,
            )

            # 5. Record tool call and step
            tool_record = ToolCallRecord(
                tool_name=action.tool_name,
                tool_args=action.tool_args,
                output=exec_result.output,
                success=exec_result.success,
                execution_time_ms=exec_result.duration_ms,
                error=exec_result.error,
            )
            state.record_tool_call(tool_record)

            step_log = StepLog(
                step_number=current_iter,
                thought=action.thought,
                action=action.tool_name,
                action_input=action.tool_args,
                observation=exec_result.output,
                duration_ms=exec_result.duration_ms,
            )
            state.add_step(step_log)

        # Handle termination when reaching max iterations without final answer
        if not state.is_finished and state.iteration >= state.max_iterations:
            state.mark_finished(
                final_answer="Stopped by Safe Guardrail: Maximum iterations reached before completion.",
                review_result=ReviewResult(
                    summary="Review stopped by iteration limit guardrail.",
                    raw_markdown="Warning: Maximum reasoning iterations reached.",
                    total_steps=state.iteration,
                ),
            )

        return state


class MultiAgentHarness:
    """Run specialist workflows with independent scripted models."""

    def __init__(self, models: dict[str, MockLLM], *, db_path: str = "logs/checkpoints.db") -> None:
        from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator

        missing = SPECIALIST_CLASSES.keys() - models.keys()
        if missing:
            raise ValueError(f"Missing specialist mocks: {', '.join(sorted(missing))}")

        def engine(model: MockLLM):
            return lambda messages: (model.generate("\n".join(item["content"] for item in messages)),
                                     TokenUsage())

        self.orchestrator = MultiAgentOrchestrator(
            config=AgentConfig(log_dir=str(Path(db_path).parent)), db_path=db_path,
            llm_engines={role: engine(model) for role, model in models.items()})

    def run(self, thread_id: str, diff: str) -> dict:
        return self.orchestrator.run_multi_review(thread_id, diff)
