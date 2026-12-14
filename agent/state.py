"""State management module for Code Review Agent.
Defines robust Pydantic models for AgentState, StepLog, ToolCallRecord, and ReviewResult.
Provides trajectory tracking, token usage accumulation, and serialization methods.
"""

import json
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from agent.severity import Severity, normalize_severity
from rag.catalog import validate_source_url


class Citation(BaseModel):
    """Verified technical standard citation."""
    rule_id: str
    standard: str
    title: str
    excerpt: str
    url: str

    @field_validator("url")
    @classmethod
    def official_https_only(cls, value: str) -> str:
        return validate_source_url(value)



class StepLog(BaseModel):
    """Log record of a single ReAct reasoning cycle."""
    step_number: int
    agent_role: str | None = None
    thought: str = Field(description="Agent's reasoning before taking action")
    action: str | None = Field(default=None, description="Name of the tool called, if any")
    action_input: dict[str, Any] | None = Field(default=None, description="Arguments passed to tool")
    observation: str | None = Field(default=None, description="Raw output returned by the tool")
    duration_ms: float = Field(default=0.0, description="Duration of this step in milliseconds")
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_readable_string(self) -> str:
        """Format step as clean human-readable text."""
        parts = [f"--- Step {self.step_number} ---", f"Thought: {self.thought}"]
        if self.action:
            parts.append(f"Action: {self.action}")
            parts.append(f"Action Input: {self.action_input}")
        if self.observation is not None:
            parts.append(f"Observation: {self.observation}")
        return "\n".join(parts)


class ToolCallRecord(BaseModel):
    """Detailed record of a tool execution."""
    tool_name: str
    tool_args: dict[str, Any]
    output: str
    success: bool
    execution_time_ms: float = 0.0
    error: str | None = None
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class ReviewIssue(BaseModel):
    """Structured code review issue/finding."""
    file_path: str | None = None
    line_number: int | None = None
    severity: Severity = 'minor'
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False, strict=True)
    category: str = Field(default="general", description="security | logic | style | performance | clean_code")
    description: str
    suggested_fix: str | None = None
    suggestion: str | None = Field(default=None, max_length=16000)
    suggestion_line: int | None = Field(default=None, ge=1, strict=True)
    suggestion_status: Literal['not_provided', 'verified', 'unverified', 'invalid'] = 'not_provided'
    suggestion_error: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    finding_id: str | None = None
    origin_unit_id: str | None = None
    side: Literal["OLD", "NEW"] = "NEW"
    assumptions: list[str] = Field(default_factory=list, max_length=20)
    evidence_status: Literal["unverified", "conditional", "code_anchored"] = "unverified"
    code_evidence: list[dict[str, Any]] = Field(default_factory=list)
    supporting_roles: list[str] = Field(default_factory=list)
    merged_finding_ids: list[str] = Field(default_factory=list)
    merge_reason: str | None = None

    @field_validator("severity", mode='before')
    @classmethod
    def valid_severity(cls, value: str) -> str:
        return normalize_severity(value)


class TokenUsage(BaseModel):
    """Token consumption tracker."""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def model_post_init(self, __context: Any, /) -> None:
        if self.total_tokens == 0 and (self.prompt_tokens > 0 or self.completion_tokens > 0):
            self.total_tokens = self.prompt_tokens + self.completion_tokens

    def add(self, prompt: int = 0, completion: int = 0) -> None:
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.total_tokens += (prompt + completion)


class ReviewResult(BaseModel):
    """Final output of the Code Review Agent."""
    summary: str
    issues: list[ReviewIssue] = Field(default_factory=list)
    raw_markdown: str
    total_steps: int
    total_duration_seconds: float = 0.0
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    completed_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class AgentState(BaseModel):
    """Central state tracker for the Code Review Agent execution."""
    task_id: str
    task_description: str
    code_context: str = Field(default="", description="Git diff or code content to review")
    
    # Trajectory
    steps: list[StepLog] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    history_messages: list[dict[str, Any]] = Field(default_factory=list)
    
    # Loop control & metrics
    iteration: int = 0
    max_iterations: int = 6
    is_finished: bool = False
    final_answer: str | None = None
    review_result: ReviewResult | None = None
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    error: str | None = None
    error_code: str | None = None
    validation_diagnostic: str | None = None
    
    # Timestamps
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    finished_at: str | None = None

    def add_step(self, step: StepLog) -> None:
        """Record a completed reasoning step."""
        self.steps.append(step)

    def record_tool_call(self, record: ToolCallRecord) -> None:
        """Record a tool execution result."""
        self.tool_calls.append(record)

    def increment_iteration(self) -> int:
        """Increment and return current iteration counter."""
        self.iteration += 1
        return self.iteration

    def should_terminate(self) -> bool:
        """Check if agent loop should stop (either finished or reached max iterations)."""
        return self.is_finished or self.iteration >= self.max_iterations

    def get_last_observation(self) -> str | None:
        """Return observation from the most recent step, if available."""
        if self.steps and self.steps[-1].observation is not None:
            return self.steps[-1].observation
        return None

    def mark_finished(self, final_answer: str, review_result: ReviewResult | None = None) -> None:
        """Mark agent as completed successfully."""
        self.is_finished = True
        self.final_answer = final_answer
        self.review_result = review_result
        self.finished_at = datetime.now(UTC).isoformat()

    def mark_error(self, error_message: str) -> None:
        """Mark agent terminated with error."""
        self.is_finished = True
        self.error = error_message
        self.finished_at = datetime.now(UTC).isoformat()

    def format_trajectory_for_prompt(self) -> str:
        """Format the trajectory of steps into standard ReAct history format."""
        if not self.steps:
            return ""
        blocks = []
        for s in self.steps:
            blocks.append(f"--- Turn {s.step_number} ---")
            blocks.append(f"Thought: {s.thought}")
            if s.action:
                blocks.append(f"Action: {s.action}")
                args_str = json.dumps(s.action_input, ensure_ascii=False) if s.action_input else "{}"
                blocks.append(f"Action Input: {args_str}")
            if s.observation is not None:
                blocks.append(f"Observation: {s.observation}")
        return "\n".join(blocks)
