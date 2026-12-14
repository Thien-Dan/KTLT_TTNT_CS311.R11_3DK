"""Agent module initialization.
Exposes core classes for easy import across the repository.
"""

from agent.config import AgentConfig, config
from agent.dispatcher import (
    ToolDefinition,
    ToolDispatcher,
    ToolExecutionResult,
    default_dispatcher,
)
from agent.harness import AgentHarness, MockLLM, MultiAgentHarness
from agent.logger import AgentLogger, LogEventType
from agent.loop import ReActAgent
from agent.parser import AgentAction, ReActParser
from agent.prompts import build_step_prompt, build_system_prompt
from agent.state import (
    AgentState,
    ReviewIssue,
    ReviewResult,
    StepLog,
    TokenUsage,
    ToolCallRecord,
)

__all__ = [
    "AgentAction",
    "AgentConfig",
    "AgentHarness",
    "AgentLogger",
    "AgentState",
    "LogEventType",
    "MockLLM",
    "MultiAgentHarness",
    "ReActAgent",
    "ReActParser",
    "ReviewIssue",
    "ReviewResult",
    "StepLog",
    "TokenUsage",
    "ToolCallRecord",
    "ToolDefinition",
    "ToolDispatcher",
    "ToolExecutionResult",
    "build_step_prompt",
    "build_system_prompt",
    "config",
    "default_dispatcher",
]
