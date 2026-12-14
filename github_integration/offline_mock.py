"""Offline mock client simulating GitHub MCP actions with deterministic local data."""

from pathlib import Path
from typing import Any


class OfflineMockClient:
    """Mock for GitHub MCP tools returning deterministic local fixtures."""

    def __init__(self, examples_dir: str = "examples") -> None:
        self.examples_dir = Path(examples_dir)
        self.posted_comments: list[dict[str, Any]] = []
        self.submitted_reviews: list[dict[str, Any]] = []
        self.commit_statuses: list[dict[str, Any]] = []

    async def get_identity(self):
        return {'login': 'maintainer', 'id': 1}

    async def get_repository_permission(self, owner, repo, login):
        return {'role_name': 'maintain', 'user': {'permissions': {'maintain': True}}}

    async def get_pr_details(self, owner: str, repo: str, pr_number: int) -> dict[str, Any]:
        return {
            "number": pr_number,
            "title": f"Mock PR #{pr_number} in {owner}/{repo}",
            "head": {"sha": "mocksha123456789", "ref": "feature/mock"},
            "base": {"sha": "mockbase123456789", "ref": "main"},
            "state": "open",
        }

    async def get_pr_diff(self, owner: str, repo: str, pr_number: int) -> str:
        # Check if an example patch file exists
        p2_file = self.examples_dir / "phase2" / "security.patch"
        if p2_file.exists():
            return p2_file.read_text(encoding="utf-8")
        return "diff --git a/mock.py b/mock.py\n--- a/mock.py\n+++ b/mock.py\n@@ -1,1 +1,2 @@\n+print('hello')\n"

    async def get_file_content(self, owner: str, repo: str, path: str, ref: str = "main") -> str:
        root = self.examples_dir.resolve()
        target = (root / path).resolve()
        if not target.is_relative_to(root):
            raise ValueError("Mock file path must stay inside examples directory")
        if target.exists() and target.is_file():
            return target.read_text(encoding="utf-8")
        return f"# Mock file content for {path} at {ref}\n"

    async def create_inline_comment(
        self, owner: str, repo: str, pr_number: int, commit_id: str, path: str, line: int, body: str, side: str = "RIGHT"
    ) -> dict[str, Any]:
        comment = {
            "id": len(self.posted_comments) + 1,
            "owner": owner,
            "repo": repo,
            "pr_number": pr_number,
            "commit_id": commit_id,
            "path": path,
            "line": line,
            "body": body,
            "side": side,
            "status": "mock_posted",
        }
        self.posted_comments.append(comment)
        return comment

    async def list_inline_comments(self, owner: str, repo: str, pr_number: int) -> list[dict[str, Any]]:
        return [item for item in self.posted_comments
                if item["owner"] == owner and item["repo"] == repo and item["pr_number"] == pr_number]

    async def submit_review(
        self, owner: str, repo: str, pr_number: int, event: str = "COMMENT", body: str = "",
        *, commit_id=None, human_approved=False,
    ) -> dict[str, Any]:
        if not human_approved or event not in {'COMMENT', 'REQUEST_CHANGES', 'APPROVE'}:
            raise ValueError('Review cần người duyệt và event hợp lệ.')
        review = {
            "id": len(self.submitted_reviews) + 1,
            "owner": owner,
            "repo": repo,
            "pr_number": pr_number,
            "event": event,
            "body": body,
            "status": "mock_submitted",
            'user': {'login': 'maintainer'}, 'commit_id': commit_id,
        }
        self.submitted_reviews.append(review)
        return review

    async def list_reviews(self, owner, repo, number):
        return [row for row in self.submitted_reviews if (row['owner'], row['repo'], row['pr_number']) == (owner, repo, number)]

    async def list_commit_statuses(self, owner, repo, sha):
        return [row for row in self.commit_statuses if (row['owner'], row['repo'], row['sha']) == (owner, repo, sha)]

    async def set_check_status(self, owner, repo, sha, state, description, *, human_approved=False):
        if not human_approved or state not in {'failure', 'success'}:
            raise ValueError('Check cần người duyệt và trạng thái hợp lệ.')
        row = {'id': len(self.commit_statuses) + 1, 'owner': owner, 'repo': repo, 'sha': sha,
               'state': state, 'context': 'code-review-agent', 'description': description,
               'creator': {'login': 'maintainer'}}
        self.commit_statuses.append(row)
        return row
