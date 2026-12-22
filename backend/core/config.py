"""Configuration settings for the FastAPI backend service."""

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _env_str(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value is None or not value.strip() else value.strip()


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return int(value.strip())


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ("true", "1", "yes")


def _env_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS", "")
    if raw.strip():
        origins = [item.strip() for item in raw.split(",") if item.strip() and item.strip() != "*"]
        if origins:
            return origins
    return [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]


@dataclass
class BackendSettings:
    """Backend service configuration."""

    app_name: str = "Code Review Agent API"
    app_version: str = "3.0.0"
    api_prefix: str = "/api/v1"
    host: str = field(default_factory=lambda: _env_str("BACKEND_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: _env_int("BACKEND_PORT", 8000))
    cors_origins: list[str] = field(default_factory=_env_cors_origins)
    db_path: str = field(default_factory=lambda: _env_str("CHECKPOINT_DB_PATH", "logs/checkpoints.db"))
    repo_root: str = field(default_factory=lambda: _env_str("REPO_ROOT", "."))
    log_dir: str = field(default_factory=lambda: _env_str("AGENT_LOG_DIR", "logs"))
    max_workers: int = field(default_factory=lambda: _env_int("BACKEND_MAX_WORKERS", 4))

    # Multi-Agent Orchestrator
    enable_multi_agent: bool = field(default_factory=lambda: _env_bool("ENABLE_MULTI_AGENT", True))
    orchestrator_max_workers: int = field(default_factory=lambda: _env_int("ORCHESTRATOR_MAX_WORKERS", 4))

    # Lifecycle & Debugging
    debug_mode: bool = field(default_factory=lambda: _env_bool("BACKEND_DEBUG", False))
    shutdown_timeout: int = field(default_factory=lambda: _env_int("BACKEND_SHUTDOWN_TIMEOUT", 10))

    # Integrations (empty string runs GitHubMCPClient in read-only public mode)
    github_token: str = field(default_factory=lambda: os.getenv("GITHUB_TOKEN", ""), repr=False)
    pr_tools_enabled: bool = field(default_factory=lambda: _env_bool("PR_TOOLS_ENABLED", False))
    pr_tools_repositories: str = field(default_factory=lambda: os.getenv("PR_TOOLS_REPOSITORIES", ""))


settings = BackendSettings()
