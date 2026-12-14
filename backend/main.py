"""FastAPI main entrypoint with lifespan managing singleton services."""

import hashlib
import logging
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from agent.config import config as agent_config
from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
from app.session_service import ReviewSessionService
from backend.api.routes_conversation import router as conversation_router
from backend.api.routes_github import router as github_router
from backend.api.routes_review import router as review_router
from backend.core.config import settings
from backend.github_connections import GitHubConnections
from github_integration.github_client import GitHubMCPClient
from github_integration.tools import publish_accepted_issues
from pr_tools.client import MCPGitHubClient, MCPPublisher
from pr_tools.policy import RepositoryPolicy
from pr_tools.schema import repository_allowlist

logging.basicConfig(
    level=logging.DEBUG if settings.debug_mode else logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
)
_log = logging.getLogger("backend.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize singleton services on startup and clean up on shutdown."""
    repositories = repository_allowlist(settings.pr_tools_repositories) if settings.pr_tools_enabled else None
    if settings.pr_tools_enabled and not repositories:
        raise ValueError('PR_TOOLS_ENABLED cần PR_TOOLS_REPOSITORIES chứa ít nhất một repository của nhóm.')
    initial_repositories = (
        [
            tuple(part.strip().split("/", 1))
            for part in settings.pr_tools_repositories.split(",")
            if part.strip()
        ]
        if repositories is not None
        else None
    )

    def github_access(raw, log_dir, *, can_publish):
        if initial_repositories is not None:
            audit_dir = Path(log_dir) / "pr-tools"
            policy = RepositoryPolicy(initial_repositories, audit_dir)
            client = MCPGitHubClient(raw, policy, audit_dir)
            return client, MCPPublisher(client, log_dir) if can_publish else None
        return raw, partial(publish_accepted_issues, client=raw) if can_publish else None

    app.state.github_client, system_publisher = github_access(
        GitHubMCPClient(token=settings.github_token), agent_config.log_dir, can_publish=bool(settings.github_token),
    )

    if settings.enable_multi_agent:
        _log.info("[STARTUP] Đang khởi tạo MultiAgentOrchestrator...")
        app.state.orchestrator = MultiAgentOrchestrator(
            config=agent_config,
            db_path=settings.db_path,
            repo_root=settings.repo_root,
            max_workers=settings.orchestrator_max_workers,
            github_client=app.state.github_client,
        )
        _log.info(
            "[STARTUP] MultiAgentOrchestrator sẵn sàng "
            "(max_workers=%d).", settings.orchestrator_max_workers
        )
    else:
        _log.info("[STARTUP] Chạy single-agent mode (ENABLE_MULTI_AGENT=false).")
        app.state.orchestrator = None

    app.state.session_service = ReviewSessionService(
        db_path=settings.db_path, config=agent_config, repo_root=settings.repo_root,
        max_workers=settings.max_workers,
        analyzer=app.state.orchestrator.analyze if app.state.orchestrator else None,
        github_client=app.state.github_client,
        publisher=system_publisher,
        trace_roles=tuple(SPECIALIST_CLASSES) if app.state.orchestrator else (),
    )
    def personal_workspace(client, identity):
        # Stable account namespace restores reviews after reconnect. It contains
        # neither the PAT nor the random connection handle.
        account = hashlib.sha256(f"{identity['id']}:{identity['login']}".encode()).hexdigest()[:24]
        directory = Path(settings.db_path).parent / "github_workspaces" / account
        config = replace(agent_config, log_dir=str(directory / "traces"))
        client, publisher = github_access(client, config.log_dir, can_publish=True)
        orchestrator = MultiAgentOrchestrator(config=config, db_path=str(directory / "checkpoints.db"),
            repo_root=settings.repo_root, max_workers=settings.orchestrator_max_workers, github_client=client) if settings.enable_multi_agent else None
        return ReviewSessionService(directory / "checkpoints.db", config=config, repo_root=settings.repo_root,
            analyzer=orchestrator.analyze if orchestrator else None, github_client=client,
            publisher=publisher, max_workers=settings.max_workers,
            trace_roles=tuple(SPECIALIST_CLASSES) if orchestrator else ())
    app.state.github_connections = GitHubConnections(personal_workspace)
    try:
        yield
    finally:
        app.state.github_connections.close()
        app.state.session_service.close()
        app.state.orchestrator = None
        app.state.github_client = None


def create_app() -> FastAPI:
    """Application factory for FastAPI service."""
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(conversation_router, prefix=settings.api_prefix)
    app.include_router(review_router, prefix=settings.api_prefix)
    app.include_router(github_router, prefix=settings.api_prefix)

    @app.get("/healthz", tags=["Health"])
    def health_check():
        """Return service health status and component readiness."""
        services_up: list[str] = []

        if hasattr(app.state, "session_service") and app.state.session_service:
            services_up.append("session_service")

        orchestrator_ready = (
            hasattr(app.state, "orchestrator")
            and app.state.orchestrator is not None
        )
        if orchestrator_ready:
            services_up.append("multi_agent_orchestrator")

        github_ready = (
            hasattr(app.state, "github_client")
            and app.state.github_client is not None
        )
        if github_ready:
            services_up.append("github_client")

        return {
            "status": "ok",
            "app": settings.app_name,
            "version": settings.app_version,
            "mode": "multi-agent" if settings.enable_multi_agent else "single-agent",
            "orchestrator_ready": orchestrator_ready,
            "github_client_ready": github_ready,
            "pr_tools_enabled": settings.pr_tools_enabled,
            "services_up": services_up,
        }

    return app


app = create_app()
