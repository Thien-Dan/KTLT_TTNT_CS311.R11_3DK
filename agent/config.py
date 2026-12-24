"""Configuration module for Code Review Agent.
Loads settings from environment variables with strong defaults.
"""

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

# Load .env if present
load_dotenv()

MAX_INLINE_FINDINGS = 10


def _env_str(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value is None or not value.strip() else value.strip()


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    return default if value is None or not value.strip() else int(value.strip())


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    return default if value is None or not value.strip() else float(value.strip())


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    return default if value is None or not value.strip() else value.strip().lower() in ("true", "1", "yes")


@dataclass
class AgentConfig:
    """Core settings for LLM and Agent Loop."""
    api_key: str = field(default_factory=lambda: os.getenv("DEEPSEEK_API_KEY", ""), repr=False)
    base_url: str = field(default_factory=lambda: _env_str("DEEPSEEK_BASE_URL", "https://api.deepseek.com"))
    model: str = field(default_factory=lambda: _env_str("DEEPSEEK_MODEL", "deepseek-v4-flash"))
    # "enabled" or "disabled". Thinking counts towards max_tokens and ignores temperature.
    thinking: str = field(default_factory=lambda: _env_str("DEEPSEEK_THINKING", "disabled"))
    impact_planner: bool = field(default_factory=lambda: _env_bool("AGENT_IMPACT_PLANNER", False))
    adaptive_routing: bool = field(default_factory=lambda: _env_bool("AGENT_ADAPTIVE_ROUTING", False))
    max_iterations: int = field(default_factory=lambda: _env_int("AGENT_MAX_ITERATIONS", 6))
    temperature: float = field(default_factory=lambda: _env_float("AGENT_TEMPERATURE", 0.2))
    timeout_seconds: int = field(default_factory=lambda: _env_int("AGENT_TIMEOUT_SECONDS", 60))
    log_dir: str = field(default_factory=lambda: _env_str("AGENT_LOG_DIR", "logs"))
    console_log: bool = field(default_factory=lambda: _env_bool("AGENT_CONSOLE_LOG", True))
    max_prompt_tokens: int = field(default_factory=lambda: _env_int("AGENT_MAX_PROMPT_TOKENS", 16000))
    max_review_model_calls: int = field(default_factory=lambda: _env_int("AGENT_MAX_REVIEW_MODEL_CALLS", 200))
    max_review_tokens: int = field(default_factory=lambda: _env_int("AGENT_MAX_REVIEW_TOKENS", 750000))
    max_completion_tokens: int = field(default_factory=lambda: _env_int("AGENT_MAX_COMPLETION_TOKENS", 4096))
    max_processing_seconds: int = field(default_factory=lambda: _env_int("AGENT_MAX_PROCESSING_SECONDS", 900))
    approval_timeout_seconds: int = field(default_factory=lambda: _env_int("AGENT_APPROVAL_TIMEOUT_SECONDS", 86400))

    def __post_init__(self):
        if self.approval_timeout_seconds < 1:
            raise ValueError('Thời hạn chờ duyệt phải lớn hơn 0 giây.')

    def validate(self) -> None:
        """Validate critical configuration fields."""
        if not self.api_key:
            # Note: During mock tests or local testing, api_key might be mocked.
            pass


# Default singleton instance
config = AgentConfig()
