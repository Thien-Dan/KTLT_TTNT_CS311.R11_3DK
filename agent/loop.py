"""Core ReAct Agent Loop Engine for Code Review Agent.
Coordinates LLM reasoning, Tool execution via Dispatcher, State tracking,
Safe Stop Guardrails, and real-time Step Logging.
"""

import json
import time
from collections.abc import Callable
from typing import Any

import litellm

from agent.compressor import (
    compress_prompt_context,
    compress_trajectory,
    estimate_tokens,
)
from agent.config import AgentConfig
from agent.config import config as default_config
from agent.dispatcher import ToolDispatcher, ToolExecutionResult, default_dispatcher
from agent.logger import AgentLogger
from agent.parser import AgentAction, ReActParser
from agent.prompts import build_step_prompt, build_system_prompt
from agent.review_output import AnalysisFailure
from agent.state import AgentState, ReviewResult, StepLog, TokenUsage, ToolCallRecord


def strict_output_tool(schema):
    """A data envelope only; its function is never dispatched or executed."""
    return {'type': 'function', 'function': {'name': 'emit_structured_output', 'strict': True,
            'description': 'Return structured data only; no action will be executed.', 'parameters': schema}}


def call_provider(config: AgentConfig, messages: list[dict[str, str]], *, output_schema=None) -> tuple[str, TokenUsage]:
    """Shared live transport for the agent and instrumented evaluation runners."""
    options = {'response_format': {'type': 'json_object'}}
    base_url = config.base_url
    if output_schema is not None:
        if base_url.rstrip('/') not in {'https://api.deepseek.com', 'https://api.deepseek.com/v1', 'https://api.deepseek.com/beta'}:
            raise AnalysisFailure('strict_schema_endpoint', 'Strict output hiện hỗ trợ endpoint DeepSeek chính thức; không tự hạ xuống JSON mode.')
        base_url = 'https://api.deepseek.com/beta'
        tool = strict_output_tool(output_schema)
        options = {'tools': [tool], 'tool_choice': {'type': 'function', 'function': {'name': tool['function']['name']}}}
    response = litellm.completion(
        model=f"deepseek/{config.model}", api_key=config.api_key, api_base=base_url,
        messages=messages, temperature=config.temperature, timeout=config.timeout_seconds,
        max_tokens=config.max_completion_tokens, thinking={"type": config.thinking},
        **options,
    )
    raw_usage = getattr(response, "usage", None)
    usage = TokenUsage(
        prompt_tokens=int(getattr(raw_usage, "prompt_tokens", 0) or 0) if raw_usage else 0,
        completion_tokens=int(getattr(raw_usage, "completion_tokens", 0) or 0) if raw_usage else 0,
    )
    choices = getattr(response, "choices", None) or []
    message = choices[0].message if choices else None
    if output_schema is not None:
        calls = getattr(message, 'tool_calls', None) or []
        function = getattr(calls[0], 'function', None) if len(calls) == 1 else None
        if (function is None or function.name != 'emit_structured_output'
                or not isinstance(function.arguments, str)):
            raise AnalysisFailure('strict_output_missing', 'Provider chưa trả đúng strict output envelope; không nhận content JSON thay thế.', token_usage=usage)
        return calls[0].function.arguments, usage
    if message is None:
        return '', usage
    return message.content or '', usage


class ReActAgent:
    """Autonomous ReAct Code Review Agent."""

    def __init__(
        self,
        config: AgentConfig | None = None,
        dispatcher: ToolDispatcher | None = None,
        logger: AgentLogger | None = None,
        llm_engine: Callable[[list[dict[str, str]]], tuple[str, TokenUsage]] | None = None,
        skill: Any | None = None,
        raise_on_error: bool = False,
        context_prepared: bool = False,
        agent_role: str | None = None,
        system_instruction: str = "",
        final_validator: Callable[[str], Any] | None = None,
        validation_feedback: str | Callable[[ValueError], str] | None = None,
        trajectory_formatter: Callable[[list[StepLog]], str] | None = None,
        reserve_final_steps: int = 0,
        step_guard: Callable[[], None] | None = None,
        max_validation_failures: int = 2,
        compact_review_prompt: bool = False,
        synthesis_engine=None,
    ) -> None:
        self.config = config or default_config
        self.dispatcher = dispatcher or default_dispatcher
        self.logger = logger
        self._llm_engine = llm_engine
        self.skill = skill
        self.raise_on_error = raise_on_error
        self.context_prepared = context_prepared
        self.agent_role = agent_role
        self.system_instruction = system_instruction
        self.final_validator = final_validator
        self.validation_feedback = validation_feedback
        self.trajectory_formatter = trajectory_formatter
        self.reserve_final_steps = max(0, reserve_final_steps)
        self.step_guard = step_guard
        self.max_validation_failures = max(1,max_validation_failures)
        self.compact_review_prompt = compact_review_prompt
        self.synthesis_engine = synthesis_engine

    def run(
        self,
        task_id: str,
        code_context: str,
        task_description: str = "Perform comprehensive code review on the provided changes.",
        session_id: str | None = None,
    ) -> AgentState:
        """Execute the autonomous ReAct loop from task input to final code review."""
        start_time = time.perf_counter()

        # 1. Initialize Logger & State
        active_logger = self.logger or AgentLogger(
            log_dir=self.config.log_dir,
            console_enabled=self.config.console_log,
            session_id=session_id or f"review_{task_id}",
        )
        active_logger.log_session_start(
            task_id=task_id,
            task_description=task_description,
            code_context_preview=code_context,
        )

        state = AgentState(
            task_id=task_id,
            task_description=task_description,
            code_context=code_context,
            max_iterations=self.config.max_iterations,
        )

        tools_schema = self.dispatcher.to_prompt_schema()
        system_prompt = build_system_prompt(tools_schema, skill=self.skill)
        if self.system_instruction:
            system_prompt += "\n\n" + self.system_instruction
        final_system_prompt = system_prompt
        if self.compact_review_prompt:
            final_system_prompt = build_system_prompt('', skill=self.skill) + '\n\n' + self.system_instruction
        compressed_code = (code_context if self.context_prepared else
                           compress_prompt_context(code_context, max_context_lines=2))

        # 2. ReAct Loop
        last_action_signature: tuple[str, str] | None = None
        invalid_finals = 0
        anchor_retry_used = False
        last_validation_error, repeated_validation_errors = None, 0
        action_counts = {}
        ready_to_finish = False

        while not state.should_terminate():
            if self.step_guard:
                self.step_guard()
            current_iter = state.increment_iteration()
            step_start = time.perf_counter()

            # Assemble Prompts
            compressed_traj = (self.trajectory_formatter(state.steps) if self.trajectory_formatter
                               else compress_trajectory(state.steps, max_tokens=4000))
            user_prompt = build_step_prompt(
                task_description=task_description,
                code_context=compressed_code,
                trajectory=compressed_traj,
                current_step=current_iter,
                max_steps=state.max_iterations,
                compact_review=self.compact_review_prompt,
            )
            synthesis_only = (self.reserve_final_steps > 0 and current_iter > max(0,state.max_iterations-self.reserve_final_steps)
                              or ready_to_finish or bool(self.synthesis_engine and invalid_finals))
            if synthesis_only:
                user_prompt += ('\n\nFINAL SYNTHESIS: The tool budget is exhausted. Return final_answer NOW using only evidence already read. '
                    'Do not call another tool. Return full only when your assigned scope and verification work are resolved by already-read evidence. '
                    'A specific open question that may change the verdict requires partial and its missing_context; never invent proof because tool turns ended. '
                    'During an initial scan, list concrete verification concerns in followups instead of reporting hypotheses as confirmed defects. '
                    'If repairing output, retain the same evidence and return the required JSON schema.')

            current_system_prompt = final_system_prompt if synthesis_only else system_prompt
            messages = [
                {"role": "system", "content": current_system_prompt},
                {"role": "user", "content": user_prompt},
            ]

            # LLM Call
            if estimate_tokens(current_system_prompt + user_prompt) > self.config.max_prompt_tokens:
                raise AnalysisFailure("prompt_budget_exceeded",
                    "Prompt exceeds configured token estimate; split the input before reviewing.",
                    token_usage=state.token_usage)
            try:
                engine = self.synthesis_engine if synthesis_only and self.synthesis_engine else self._call_llm
                llm_text, token_usage = engine(messages)
            except Exception as exc:
                if self.raise_on_error:
                    raise
                state.mark_error(f"LLM API Error ({type(exc).__name__})")
                state.final_answer = "Review failed; no approval decision was made."
                break
            state.token_usage.add(token_usage.prompt_tokens, token_usage.completion_tokens)

            # Parse Action
            action: AgentAction = ReActParser.parse(llm_text)
            if not synthesis_only and self.synthesis_engine and action.tool_name == 'finish_review':
                ready_to_finish = True
                continue
            if action.parse_error and self.final_validator is None:
                if self.raise_on_error:
                    raise ValueError("LLM returned an invalid or empty response")
                state.mark_error("LLM returned an invalid or empty response")
                break

            # Check for Final Answer
            if action.is_final or not action.tool_name:
                if self.final_validator:
                    try:
                        self.final_validator(action.final_answer or llm_text)
                    except ValueError as exc:
                        anchor_error = isinstance(exc, AnalysisFailure) and exc.code == 'invalid_anchor'
                        if not anchor_error:
                            invalid_finals += 1
                        state.validation_diagnostic = (str(exc) if isinstance(exc, AnalysisFailure)
                                                       else 'Kết quả chưa đáp ứng hợp đồng đầu ra.')
                        signature = (exc.code,str(exc)) if isinstance(exc,AnalysisFailure) else type(exc).__name__
                        repeated_validation_errors = repeated_validation_errors+1 if signature==last_validation_error else 1
                        last_validation_error = signature
                        feedback = StepLog(
                            step_number=current_iter, agent_role=self.agent_role,
                            thought="Final output did not match the required review schema.",
                            action="validate_review_output", action_input={
                                "error_code": exc.code if isinstance(exc, AnalysisFailure) else "invalid_final_output"},
                            observation=(self.validation_feedback(exc) if callable(self.validation_feedback) else self.validation_feedback) or ('Return a valid final_answer object with boolean complete and array issues. '
                                         'Thought-only or Markdown-only output is not a completed review. '
                                         'Each issue needs file_path, positive integer line_number, severity, description, suggested_fix and citations array. '
                                         'Use complete=false if evidence is insufficient; do not invent findings or citations.'),
                            duration_ms=(time.perf_counter() - step_start) * 1000)
                        state.add_step(feedback)
                        active_logger.log_step(feedback, token_usage=token_usage)
                        if anchor_error and self.synthesis_engine and not anchor_retry_used:
                            anchor_retry_used = True
                            if current_iter == state.max_iterations:
                                state.max_iterations += 1
                            continue
                        repairable = isinstance(exc, AnalysisFailure) and exc.code in {
                            'invalid_review_work', 'invalid_review_mode',
                            'invalid_review_schema', 'invalid_review_json'}
                        if (self.synthesis_engine and repairable and invalid_finals == 1
                                and current_iter == state.max_iterations and invalid_finals < self.max_validation_failures):
                            # Only the final synthesis may extend the loop, still under the shared budget.
                            state.max_iterations += 1
                        if anchor_error or invalid_finals >= self.max_validation_failures or repeated_validation_errors >= 2:
                            state.error_code = 'invalid_final_output'
                            state.mark_error("Structured output invalid within the bounded validation repair budget.")
                            break
                        continue
                total_duration = time.perf_counter() - start_time
                final_step_duration = (time.perf_counter() - step_start) * 1000
                final_step_log = StepLog(
                    step_number=current_iter,
                    agent_role=self.agent_role,
                    thought=action.thought or "Final review synthesis.",
                    action=None,
                    action_input=None,
                    observation=None,
                    duration_ms=final_step_duration,
                )
                state.add_step(final_step_log)
                active_logger.log_step(final_step_log, token_usage=token_usage)

                review_result = ReviewResult(
                    summary=action.thought or "Code review complete.",
                    raw_markdown=action.final_answer or llm_text,
                    total_steps=current_iter,
                    total_duration_seconds=total_duration,
                    token_usage=state.token_usage,
                )
                state.mark_finished(
                    final_answer=action.final_answer or llm_text,
                    review_result=review_result,
                )
                active_logger.log_final_review(state.final_answer, review_result)
                break

            # Stuck Detection Guardrail
            current_sig = (action.tool_name, json.dumps(action.tool_args, sort_keys=True, ensure_ascii=False))
            is_stuck = current_sig == last_action_signature or action_counts.get(current_sig, 0) >= 2
            action_counts[current_sig] = action_counts.get(current_sig, 0) + 1
            last_action_signature = current_sig

            # Tool Dispatch
            if synthesis_only:
                obs_output = 'No tool executed. You must return a final_answer from existing evidence and clearly disclose what has not been read.'
                exec_duration = 0.0
                exec_success = False
            elif action.tool_name == 'invalid_read_arguments':
                obs_output = 'No tool executed. Supply one registered action and arguments_json encoding a JSON object.'
                exec_duration = 0.0
                exec_success = False
            elif is_stuck:
                obs_output = (
                    f"Guardrail Warning: You called tool '{action.tool_name}' with identical arguments "
                    f"in the previous turn. Please synthesize findings and provide Final Answer."
                )
                exec_duration = 0.0
                exec_success = False
            else:
                if self.step_guard:
                    self.step_guard()
                exec_result: ToolExecutionResult = self.dispatcher.dispatch(
                    tool_name=action.tool_name,
                    arguments=action.tool_args,
                )
                obs_output = exec_result.output
                exec_duration = exec_result.duration_ms
                exec_success = exec_result.success

            step_duration = (time.perf_counter() - step_start) * 1000

            # Record Tool Call
            tool_record = ToolCallRecord(
                tool_name=action.tool_name,
                tool_args=action.tool_args,
                output=obs_output,
                success=exec_success,
                execution_time_ms=exec_duration,
            )
            state.record_tool_call(tool_record)

            # Record Step Log
            step_log = StepLog(
                step_number=current_iter,
                agent_role=self.agent_role,
                thought=action.thought or "Analyzing context.",
                action=action.tool_name,
                action_input=action.tool_args,
                observation=obs_output,
                duration_ms=step_duration,
            )
            state.add_step(step_log)

            # Log step
            active_logger.log_step(step_log, token_usage=token_usage)

        # 3. Check if loop ended due to Max Iterations Guardrail
        if not state.is_finished and state.iteration >= state.max_iterations:
            total_duration = time.perf_counter() - start_time
            reason = f"Max iterations ({state.max_iterations}) exceeded without final answer."
            active_logger.log_guardrail_stop(
                reason=reason,
                max_iterations=state.max_iterations,
                current_iteration=state.iteration,
            )
            fallback_answer = (
                f"## ⚠️ Code Review Stopped by Safe Guardrail\n\n"
                f"The Agent reached the maximum iteration limit ({state.max_iterations} turns). "
                f"Summary of findings up to last step:\n{state.get_last_observation() or 'No observations recorded.'}"
            )
            review_result = ReviewResult(
                summary="Stopped by safety guardrail.",
                raw_markdown=fallback_answer,
                total_steps=state.iteration,
                total_duration_seconds=total_duration,
                token_usage=state.token_usage,
            )
            state.mark_finished(final_answer=fallback_answer, review_result=review_result)
            state.error = reason
            state.error_code = 'invalid_final_output' if invalid_finals else 'iteration_limit'
            active_logger.log_final_review(fallback_answer, review_result)

        return state

    def _call_llm(self, messages: list[dict[str, str]]) -> tuple[str, TokenUsage]:
        """Call LLM engine (either custom injected callback or live DeepSeek via LiteLLM)."""
        if self._llm_engine is not None:
            return self._llm_engine(messages)

        return call_provider(self.config, messages)
