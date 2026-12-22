"""GitHub REST API v3 client for Code Review MCP tools."""

import os
import re
from typing import Any
from urllib.parse import quote

import httpx

MAX_SOURCE_BYTES = 512_000


def validate_repo_parts(owner: str, repo: str) -> None:
    if (owner in {".", ".."} or repo in {".", ".."}
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", owner)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo)):
        raise ValueError("Invalid GitHub owner or repository")

class GitHubMCPClient:
    """Async client interacting with GitHub PRs, comments, and files."""

    def __init__(self, token: str | None = None, base_url: str = "https://api.github.com") -> None:
        self.token = os.getenv("GITHUB_TOKEN", "") if token is None else token
        self.base_url = base_url.rstrip("/")
        self.headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "CodeReviewAgent-Phase3",
        }
        if self.token:
            self.headers["Authorization"] = f"Bearer {self.token}"

    _repo_parts = staticmethod(validate_repo_parts)

    async def _get(self, path: str, *, params=None, diff=False):
        headers = dict(self.headers)
        if diff:
            headers["Accept"] = "application/vnd.github.diff"
        async with httpx.AsyncClient(headers=headers, timeout=20.0) as client:
            if diff:
                async with client.stream("GET", f"{self.base_url}/{path}", params=params) as response:
                    response.raise_for_status()
                    chunks = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > 1_000_000:
                            raise ValueError("Diff exceeds the 1 MB input limit.")
                        chunks.append(chunk)
                    return b"".join(chunks).decode("utf-8-sig", errors="replace")
            response = await client.get(f"{self.base_url}/{path}", params=params)
            response.raise_for_status()
            return response.text if diff else response.json()

    async def get_identity(self):
        return await self._get("user")

    async def list_repositories(self, page=1, per_page=30):
        return await self._get("user/repos", params={"page": page, "per_page": per_page,
            "sort": "pushed", "affiliation": "owner,collaborator,organization_member"})

    async def get_repository(self, owner, repo):
        self._repo_parts(owner, repo)
        return await self._get(f"repos/{owner}/{repo}")

    async def list_pull_requests(self, owner, repo, *, page=1, per_page=30, state="open"):
        self._repo_parts(owner, repo)
        return await self._get(f"repos/{owner}/{repo}/pulls", params={
            "page": page, "per_page": per_page, "state": state, "sort": "updated", "direction": "desc"})

    async def list_branches(self, owner, repo, *, page=1, per_page=30):
        self._repo_parts(owner, repo)
        return await self._get(f"repos/{owner}/{repo}/branches", params={"page": page, "per_page": per_page})

    async def list_commits(self, owner, repo, *, page=1, per_page=30):
        self._repo_parts(owner, repo)
        return await self._get(f"repos/{owner}/{repo}/commits", params={"page": page, "per_page": per_page})

    async def get_commit(self, owner, repo, ref):
        self._repo_parts(owner, repo)
        return await self._get(f"repos/{owner}/{repo}/commits/{quote(ref, safe='')}")

    async def get_commit_diff(self, owner, repo, sha):
        self._repo_parts(owner, repo)
        return await self._get(f"repos/{owner}/{repo}/commits/{quote(sha, safe='')}", diff=True)

    async def compare_diff(self, owner, repo, base, head):
        self._repo_parts(owner, repo)
        return await self._get(f"repos/{owner}/{repo}/compare/{quote(base, safe='')}...{quote(head, safe='')}", diff=True)

    async def get_pr_details(self, owner: str, repo: str, pr_number: int) -> dict[str, Any]:
        """Fetch PR metadata including title, branch, and diff_url."""
        self._repo_parts(owner, repo)
        url = f"{self.base_url}/repos/{owner}/{repo}/pulls/{pr_number}"
        async with httpx.AsyncClient(headers=self.headers, timeout=20.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            return resp.json()

    async def get_pr_diff(self, owner: str, repo: str, pr_number: int) -> str:
        """Fetch raw diff for a pull request."""
        self._repo_parts(owner, repo)
        return await self._get(f"repos/{owner}/{repo}/pulls/{pr_number}", diff=True)

    async def list_changed_files(self, owner, repo, pr_number, *, page=1, per_page=100):
        self._repo_parts(owner, repo)
        return await self._get(f"repos/{owner}/{repo}/pulls/{pr_number}/files",
                               params={"page": page, "per_page": per_page})

    async def list_review_comments_page(self, owner, repo, pr_number, *, page=1, per_page=100):
        self._repo_parts(owner, repo)
        return await self._get(f"repos/{owner}/{repo}/pulls/{pr_number}/comments",
                               params={"page": page, "per_page": per_page})

    async def get_tree(self, owner: str, repo: str, sha: str) -> dict[str, Any]:
        self._repo_parts(owner, repo)
        if not re.fullmatch(r'[a-fA-F0-9]{40,64}', sha):
            raise ValueError('Source tree requires an immutable commit SHA')
        commit = await self.get_commit(owner, repo, sha)
        tree_sha = commit['commit']['tree']['sha']
        if not re.fullmatch(r'[a-fA-F0-9]{40,64}', tree_sha):
            raise ValueError('Invalid pinned source tree')
        return await self._get(f'repos/{owner}/{repo}/git/trees/{tree_sha}', params={'recursive': '1'})

    async def get_file_content(self, owner: str, repo: str, path: str, ref: str = "main") -> str:
        """Fetch full raw content of a repository file."""
        self._repo_parts(owner, repo)
        if not path or path.startswith("/") or ".." in path.split("/"):
            raise ValueError("Invalid GitHub file path")
        url = f"{self.base_url}/repos/{owner}/{repo}/contents/{quote(path, safe='/')}"
        raw_headers = dict(self.headers, Accept="application/vnd.github.raw+json")
        async with (
            httpx.AsyncClient(headers=raw_headers, timeout=20.0) as client,
            client.stream("GET", url, params={"ref": ref}) as response,
        ):
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > MAX_SOURCE_BYTES:
                    raise ValueError('Tệp nguồn vượt giới hạn đọc.')
                body.extend(chunk)
            return body.decode(response.encoding or 'utf-8', errors='replace')

    async def list_inline_comments(self, owner: str, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """List PR review comments so publisher retries can skip existing findings."""
        self._repo_parts(owner, repo)
        url = f"{self.base_url}/repos/{owner}/{repo}/pulls/{pr_number}/comments"
        comments = []
        async with httpx.AsyncClient(headers=self.headers, timeout=20.0) as client:
            page = 1
            while True:
                resp = await client.get(url, params={"per_page": 100, "page": page})
                resp.raise_for_status()
                batch = resp.json()
                comments.extend(batch)
                if len(batch) < 100:
                    return comments
                page += 1

    async def create_inline_comment(
        self,
        owner: str,
        repo: str,
        pr_number: int,
        commit_id: str,
        path: str,
        line: int,
        body: str,
        side: str = "RIGHT",
    ) -> dict[str, Any]:
        """Post a line-level inline comment on a Pull Request."""
        if side not in {'LEFT', 'RIGHT'}:
            raise ValueError('Comment side must be LEFT or RIGHT')
        if not self.token:
            raise ValueError("GITHUB_TOKEN is required to post PR comments")
        self._repo_parts(owner, repo)
        url = f"{self.base_url}/repos/{owner}/{repo}/pulls/{pr_number}/comments"
        payload = {
            "body": body,
            "commit_id": commit_id,
            "path": path,
            "line": line,
            "side": side,
        }
        async with httpx.AsyncClient(headers=self.headers, timeout=20.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            return resp.json()

    async def submit_review(
        self,
        owner: str,
        repo: str,
        pr_number: int,
        event: str = "COMMENT",  # APPROVE | REQUEST_CHANGES | COMMENT
        body: str = "",
        *, commit_id: str | None = None, human_approved: bool = False,
    ) -> dict[str, Any]:
        """Submit an overall Pull Request review."""
        if not human_approved:
            raise ValueError("Human approval is required to submit a review")
        if not self.token:
            raise ValueError("GITHUB_TOKEN is required to submit a review")
        self._repo_parts(owner, repo)
        if event not in {"APPROVE", "REQUEST_CHANGES", "COMMENT"}:
            raise ValueError("Invalid GitHub review event")
        url = f"{self.base_url}/repos/{owner}/{repo}/pulls/{pr_number}/reviews"
        payload = {"body": body, "event": event}
        if commit_id:
            payload["commit_id"] = commit_id
        async with httpx.AsyncClient(headers=self.headers, timeout=20.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            return resp.json()


    async def get_repository_permission(self, owner, repo, login):
        self._repo_parts(owner, repo)
        return await self._get(f'repos/{owner}/{repo}/collaborators/{quote(login, safe="")}/permission')

    async def _pages(self, path):
        rows = []
        for page in range(1, 101):
            batch = await self._get(path, params={'per_page': 100, 'page': page})
            rows.extend(batch)
            if len(batch) < 100:
                return rows
        raise ValueError('Lịch sử GitHub vượt giới hạn đọc; chưa xuất bản hành động.')

    async def list_reviews(self, owner, repo, number):
        self._repo_parts(owner, repo)
        return await self._pages(f'repos/{owner}/{repo}/pulls/{number}/reviews')

    async def list_commit_statuses(self, owner, repo, sha):
        self._repo_parts(owner, repo)
        return await self._pages(f'repos/{owner}/{repo}/commits/{quote(sha, safe="")}/statuses')

    async def set_check_status(self, owner, repo, sha, state, description, *, human_approved=False):
        if not human_approved or state not in {'failure', 'success'}:
            raise ValueError('Trạng thái check cần người duyệt và giá trị hợp lệ.')
        if not self.token:
            raise ValueError('Cần token GitHub để gửi trạng thái check.')
        self._repo_parts(owner, repo)
        payload = {'state': state, 'context': 'code-review-agent', 'description': description}
        async with httpx.AsyncClient(headers=self.headers, timeout=20) as client:
            response = await client.post(f'{self.base_url}/repos/{owner}/{repo}/statuses/{quote(sha, safe="")}', json=payload)
            response.raise_for_status()
            return response.json()
