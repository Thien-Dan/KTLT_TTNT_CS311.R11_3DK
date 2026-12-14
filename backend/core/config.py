"""Configuration settings for the FastAPI backend service."""

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


@dataclass
class BackendSettings:
    """Backend service configuration."""

    app_name: str = "Code Review Agent API"
    app_version: str = "3.0.0"
    api_prefix: str = "/api/v1"
    host: str = os.getenv("BACKEND_HOST", "0.0.0.0")
    port: int = int(os.getenv("BACKEND_PORT", "8000"))
    cors_origins: list[str] = field(default_factory=lambda: [
        "http://localhost:3000",
        "http://localhost:8501",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:8501",
        "*",
    ])
    db_path: str = os.getenv("CHECKPOINT_DB_PATH", "logs/checkpoints.db")
    repo_root: str = os.getenv("REPO_ROOT", ".")
    log_dir: str = os.getenv("AGENT_LOG_DIR", "logs")
    max_workers: int = int(os.getenv("BACKEND_MAX_WORKERS", "4"))

    # Multi-Agent Orchestrator
    enable_multi_agent: bool = os.getenv("ENABLE_MULTI_AGENT", "true").lower() in ("true", "1", "yes")
    orchestrator_max_workers: int = int(os.getenv("ORCHESTRATOR_MAX_WORKERS", "4"))

    # Lifecycle & Debugging
    debug_mode: bool = os.getenv("BACKEND_DEBUG", "false").lower() in ("true", "1", "yes")
    shutdown_timeout: int = int(os.getenv("BACKEND_SHUTDOWN_TIMEOUT", "10"))

    # Integrations (empty string runs GitHubMCPClient in read-only public mode)
    github_token: str = field(default=os.getenv("GITHUB_TOKEN", ""), repr=False)
    pr_tools_enabled: bool = os.getenv("PR_TOOLS_ENABLED", "false").lower() in ("true", "1", "yes")
    pr_tools_repositories: str = os.getenv("PR_TOOLS_REPOSITORIES", "")


settings = BackendSettings()
