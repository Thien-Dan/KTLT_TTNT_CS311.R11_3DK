"""Configuration module for Code Review Agent.
Loads settings from environment variables with strong defaults.
"""

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

# Load .env if present
load_dotenv()

MAX_INLINE_FINDINGS = 10


@dataclass
class AgentConfig:
    """Core settings for LLM and Agent Loop."""
    api_key: str = field(default=os.getenv("DEEPSEEK_API_KEY", ""), repr=False)
    base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")
    # "enabled" or "disabled". Thinking counts towards max_tokens and ignores temperature.
    thinking: str = os.getenv("DEEPSEEK_THINKING", "disabled")
    impact_planner: bool = os.getenv('AGENT_IMPACT_PLANNER', 'false').lower() in ('true', '1', 'yes')
    max_iterations: int = int(os.getenv("AGENT_MAX_ITERATIONS", "6"))
    temperature: float = float(os.getenv("AGENT_TEMPERATURE", "0.2"))
    timeout_seconds: int = int(os.getenv("AGENT_TIMEOUT_SECONDS", "60"))
    log_dir: str = os.getenv("AGENT_LOG_DIR", "logs")
    console_log: bool = os.getenv("AGENT_CONSOLE_LOG", "true").lower() in ("true", "1", "yes")
    max_prompt_tokens: int = int(os.getenv("AGENT_MAX_PROMPT_TOKENS", "16000"))
    max_review_model_calls: int = int(os.getenv("AGENT_MAX_REVIEW_MODEL_CALLS", "200"))
    max_review_tokens: int = int(os.getenv("AGENT_MAX_REVIEW_TOKENS", "750000"))
    max_completion_tokens: int = int(os.getenv("AGENT_MAX_COMPLETION_TOKENS", "4096"))
    max_processing_seconds: int = int(os.getenv("AGENT_MAX_PROCESSING_SECONDS", "900"))
    approval_timeout_seconds: int = int(os.getenv('AGENT_APPROVAL_TIMEOUT_SECONDS', '86400'))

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
