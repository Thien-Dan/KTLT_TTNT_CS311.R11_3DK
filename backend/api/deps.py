"""Dependency injection providers for FastAPI endpoints."""

from fastapi import HTTPException, Request, status

from app.session_service import ReviewSessionService
from github_integration.github_client import GitHubMCPClient


def get_workspace(request: Request):
    handle = request.headers.get("X-Review-Session")
    if not handle:
        return None
    registry = getattr(request.app.state, "github_connections", None)
    if registry is None:
        raise HTTPException(status_code=401, detail="Kết nối GitHub không còn hoạt động. Kết nối lại.")
    try:
        return registry.resolve(handle)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from None


def get_session_service(request: Request) -> ReviewSessionService:
    """Return the initialized ReviewSessionService instance from app state.

    Raises:
        RuntimeError: If ReviewSessionService has not been initialized on app.state.
    """
    workspace = get_workspace(request)
    service: ReviewSessionService | None = workspace.service if workspace else getattr(request.app.state, "session_service", None)
    if service is None:
        raise RuntimeError("ReviewSessionService is not initialized on app state.")
    return service


def get_github_client(request: Request) -> GitHubMCPClient | None:
    """Return the GitHubMCPClient instance from app state, or None if unavailable."""
    workspace = get_workspace(request)
    return workspace.service.github_client if workspace else getattr(request.app.state, "github_client", None)


def require_github_client(request: Request) -> GitHubMCPClient:
    """Return the active GitHubMCPClient instance from app state.

    Raises:
        HTTPException: 503 Service Unavailable if the GitHub client is not initialized.
    """
    client = get_github_client(request)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "GitHub client chưa sẵn sàng. "
                "Kiểm tra GITHUB_TOKEN trong .env."
            ),
        )
    return client
