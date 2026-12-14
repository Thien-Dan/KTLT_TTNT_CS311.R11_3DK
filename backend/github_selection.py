"""Resolve a UI selection into an immutable, validated review snapshot."""

import hashlib
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.review import fetch_pr_snapshot, validate_diff
from github_integration.github_client import GitHubMCPClient


class GitHubSelection(BaseModel):
    kind: Literal["pr", "compare", "commit"]
    owner: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    repo: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    pr_number: int | None = Field(default=None, ge=1)
    base: str | None = Field(default=None, min_length=1, max_length=200)
    head: str | None = Field(default=None, min_length=1, max_length=200)
    commit: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def validate_kind(self):
        GitHubMCPClient._repo_parts(self.owner, self.repo)
        if ((self.kind == "pr" and self.pr_number is None)
                or (self.kind == "compare" and (not self.base or not self.head))
                or (self.kind == "commit" and not self.commit)):
            raise ValueError("Selection is missing its PR, comparison refs or commit")
        return self


async def resolve_selection(selection: GitHubSelection, client):
    owner, repo = selection.owner, selection.repo
    target = None
    if selection.kind == "pr":
        diff, target = await fetch_pr_snapshot(owner, repo, selection.pr_number, client)
        pinned = selection
        label = f"{owner}/{repo} · PR #{selection.pr_number}"
        context = target
    elif selection.kind == "commit":
        commit = await client.get_commit(owner, repo, selection.commit)
        pinned = selection.model_copy(update={"commit": commit["sha"]})
        diff = validate_diff(await client.get_commit_diff(owner, repo, commit["sha"]))
        label = f"{owner}/{repo} · {commit['sha'][:8]}"
        context = {"owner": owner, "repo": repo, "head_sha": commit["sha"], "pr_number": None}
    else:
        base = await client.get_commit(owner, repo, selection.base)
        head = await client.get_commit(owner, repo, selection.head)
        pinned = selection.model_copy(update={"base": base["sha"], "head": head["sha"]})
        diff = validate_diff(await client.compare_diff(owner, repo, base["sha"], head["sha"]))
        label = f"{owner}/{repo} · {selection.base} → {selection.head}"
        context = {"owner": owner, "repo": repo, "head_sha": head["sha"], "pr_number": None}
    if not diff.startswith("diff --git "):
        raise ValueError("Selection has no supported text diff to review")
    return {"diff": diff, "sha256": hashlib.sha256(diff.encode()).hexdigest(),
            "selection": pinned.model_dump(exclude_none=True), "github_pr": target,
            "github_context": context, "label": label}
