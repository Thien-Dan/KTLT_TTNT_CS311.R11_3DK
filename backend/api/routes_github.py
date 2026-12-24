"""GitHub integration endpoints: fetch PR diff, check metadata."""

import asyncio
import sqlite3
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.review import fetch_pr_snapshot, load_pr_diff, parse_pr_url
from backend.api.deps import get_github_client, get_workspace, require_github_client
from backend.github_selection import GitHubSelection, resolve_selection
from github_integration.github_client import GitHubMCPClient
from pr_tools.client import MCPGitHubClient
from pr_tools.server import OPERATIONS

router = APIRouter(prefix="/github", tags=["github"])
Client = Annotated[GitHubMCPClient, Depends(require_github_client)]
Page = Annotated[int, Query(ge=1, le=1000)]


def github_error(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        detail = {401: "GitHub token không hợp lệ. Kết nối lại tại mục Kết nối GitHub.",
                  403: "GitHub từ chối truy cập hoặc đã hết rate limit.",
                  404: "Không tìm thấy repository/diff hoặc token chưa có quyền truy cập."}.get(code, "Không thể đọc dữ liệu GitHub.")
        return HTTPException(status_code=code if code in {401, 403, 404} else 502, detail=detail)
    return HTTPException(status_code=502, detail="Không kết nối được GitHub. Thử lại sau.")


@router.get("/connection")
async def connection(request: Request, client: Client):
    workspace = get_workspace(request)
    if workspace:
        return {"connected": True, "login": workspace.identity["login"], "message": "GitHub đã kết nối trong phiên này"}
    if not client.token:
        return {"connected": False, "login": None, "message": "Nhập token tại mục Kết nối GitHub ở thanh bên để chọn repository."}
    try:
        identity = await client.get_identity()
        return {"connected": True, "login": identity["login"], "message": "GitHub đã kết nối"}
    except httpx.HTTPError as exc:
        raise github_error(exc) from exc


@router.post("/connection")
async def connect_github(request: Request):
    # Parse manually: validation errors must never echo a supplied token.
    try:
        if len(await request.body()) > 4096:
            raise ValueError
        payload = await request.json()
        token = payload.get("token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token.strip() or len(token) > 1024 or any(c.isspace() for c in token.strip()):
            raise ValueError
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Nhập GitHub token hợp lệ.") from None
    client = GitHubMCPClient(token=token.strip())
    try:
        identity = await client.get_identity()
        if not isinstance(identity.get("id"), int) or not identity.get("login"):
            raise ValueError
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=401, detail="Không xác thực được GitHub. Kiểm tra token và quyền truy cập.") from None
    registry = getattr(request.app.state, "github_connections", None)
    if registry is None:
        raise HTTPException(status_code=503, detail="Backend chưa sẵn sàng nhận kết nối.")
    try:
        handle = registry.add(client, {"id": identity["id"], "login": identity["login"]})
    except ValueError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from None
    return {"connection_id": handle, "login": identity["login"], "connected": True}


@router.delete("/connection")
def disconnect_github(request: Request):
    handle = request.headers.get("X-Review-Session")
    registry = getattr(request.app.state, "github_connections", None)
    if handle and registry:
        registry.revoke(handle)
    return {"connected": False}


@router.get("/repositories")
async def repositories(client: Client, page: Page = 1, mcp_only: bool = False):
    if not client.token:
        raise HTTPException(status_code=400, detail="Kết nối GitHub ở thanh bên để liệt kê repository.")
    try:
        allowed = isinstance(client, MCPGitHubClient)
        if allowed and mcp_only:
            rows = await client.list_allowed_repositories(page=page)
            has_next = page * 30 < len(client.repositories)
        else:
            rows = await client.list_repositories(page=page)
            has_next = len(rows) == 30
        items = []
        for row in rows:
            item = {key: row.get(key) for key in ("full_name", "private", "description", "default_branch", "html_url")}
            if allowed:
                owner_name, repo_name = row["full_name"].split("/", 1)
                scope = client.repo_scope(owner_name, repo_name)
                item["mcp_allowed"] = scope is not None
                item["mcp_scope"] = scope
            items.append(item)
        return {"items": items, "page": page, "has_next": has_next}
    except httpx.HTTPError as exc:
        raise github_error(exc) from exc


class MCPRepositoryPolicyRequest(BaseModel):
    full_name: str = Field(..., min_length=3, max_length=200)
    scope: Literal["read", "read_write"] = "read"


@router.get("/pr-tools")
def pr_tools_info(client: Client):
    if not isinstance(client, MCPGitHubClient):
        raise HTTPException(status_code=404, detail="MCP pr-tools chưa được bật.")
    try:
        recent = client.boundary.audit.recent_tools() if client.token else []
        entries = client.allowed_repository_entries()
    except sqlite3.Error as exc:
        raise HTTPException(status_code=503, detail="Chưa đọc được nhật ký MCP. Hãy thử lại.") from exc
    return {
        "server": "pr-tools",
        "allowed_repository_count": len(entries),
        "allowed_repositories": entries,
        "tools": [{"name": name, "scope": "write" if operation.write else "read"}
                  for name, operation in OPERATIONS.items()],
        "recent_calls": recent,
    }


@router.put("/pr-tools/repositories")
def upsert_pr_tools_repository(payload: MCPRepositoryPolicyRequest, client: Client):
    if not isinstance(client, MCPGitHubClient):
        raise HTTPException(status_code=404, detail="MCP pr-tools chưa được bật.")
    if not client.token:
        raise HTTPException(status_code=401, detail="Kết nối GitHub để thay đổi chính sách MCP.")
    parts = payload.full_name.strip().split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise HTTPException(status_code=400, detail="Nhập tên repository theo định dạng owner/repo.")
    try:
        entry = client.grant_repository(parts[0], parts[1], payload.scope)
        entries = client.allowed_repository_entries()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sqlite3.Error as exc:
        raise HTTPException(status_code=503, detail="Chưa lưu được chính sách MCP. Hãy thử lại.") from exc
    return {
        "entry": entry,
        "allowed_repository_count": len(entries),
        "allowed_repositories": entries,
    }


@router.delete("/pr-tools/repositories/{owner}/{repo}")
def delete_pr_tools_repository(owner: str, repo: str, client: Client):
    if not isinstance(client, MCPGitHubClient):
        raise HTTPException(status_code=404, detail="MCP pr-tools chưa được bật.")
    if not client.token:
        raise HTTPException(status_code=401, detail="Kết nối GitHub để thay đổi chính sách MCP.")
    try:
        client.revoke_repository(owner, repo)
        entries = client.allowed_repository_entries()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sqlite3.Error as exc:
        raise HTTPException(status_code=503, detail="Chưa cập nhật được chính sách MCP. Hãy thử lại.") from exc
    return {
        "removed": f"{owner}/{repo}",
        "allowed_repository_count": len(entries),
        "allowed_repositories": entries,
    }


@router.get("/repositories/{owner}/{repo}/{kind}")
async def repository_choices(owner: str, repo: str, kind: Literal["pulls", "branches", "commits"],
                             client: Client, page: Page = 1, state: Literal["open", "closed", "all"] = "open"):
    try:
        if kind == "pulls":
            rows = await client.list_pull_requests(owner, repo, page=page, state=state)
            items = [{"number": r["number"], "title": r["title"], "state": r["state"], "url": r["html_url"],
                      "base": r["base"]["ref"], "head": r["head"]["ref"]} for r in rows]
        elif kind == "branches":
            rows = await client.list_branches(owner, repo, page=page)
            items = [{"name": r["name"], "sha": r["commit"]["sha"]} for r in rows]
        else:
            rows = await client.list_commits(owner, repo, page=page)
            items = [{"sha": r["sha"], "message": next(iter((r["commit"].get("message") or "").splitlines()), ""), "url": r["html_url"]} for r in rows]
        return {"items": items, "page": page, "has_next": len(rows) == 30}
    except httpx.HTTPError as exc:
        raise github_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/preview")
async def preview(selection: GitHubSelection, client: Client):
    try:
        return await resolve_selection(selection, client)
    except httpx.HTTPError as exc:
        raise github_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class LoadPRRequest(BaseModel):
    github_url: str = Field(..., description="Full GitHub PR URL (e.g. https://github.com/owner/repo/pull/123)")


class LoadPRResponse(BaseModel):
    diff: str
    char_count: int
    url: str


@router.post("/load_pr", response_model=LoadPRResponse)
async def fetch_pr_diff(payload: LoadPRRequest, request: Request):
    """Fetch diff text from a GitHub Pull Request URL."""
    try:
        client = get_github_client(request)
        if client is not None:
            diff_text, _ = await fetch_pr_snapshot(*parse_pr_url(payload.github_url), client)
        else:
            diff_text = await asyncio.to_thread(load_pr_diff, payload.github_url)
        return LoadPRResponse(
            diff=diff_text,
            char_count=len(diff_text),
            url=payload.github_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise github_error(exc) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Không thể tải diff từ GitHub. Thử lại sau.",
        ) from exc
