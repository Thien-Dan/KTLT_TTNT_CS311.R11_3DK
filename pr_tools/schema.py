"""Strict wire contracts for the GitHub MCP boundary."""

from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from github_integration.github_client import validate_repo_parts
from tools.review_tools import _private_patch


def immutable_sha(value: str) -> str:
    if len(value) not in (40, 64) or any(char not in '0123456789abcdefABCDEF' for char in value):
        raise ValueError('Cần commit SHA đầy đủ.')
    return value


def safe_source_path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not path.parts or path.is_absolute() or '..' in path.parts or str(path) != value
        or any(char in value for char in '\\:%') or any(ord(char) < 32 for char in value)
        or path.name.casefold() in {'truth.yaml', 'kaggle.json'} or path.suffix.casefold() == '.pfx'
        or _private_patch(value.casefold())
    ):
        raise ValueError('Đường dẫn nguồn bị chặn.')
    return value


def repository_allowlist(value: str) -> frozenset[tuple[str, str]]:
    repositories = set()
    for name in value.split(','):
        if not name.strip():
            continue
        owner, sep, repo = name.strip().partition('/')
        if not sep:
            raise ValueError('PR_TOOLS_REPOSITORIES cần định dạng owner/repo.')
        validate_repo_parts(owner, repo)
        repositories.add((owner.casefold(), repo.casefold()))
    return frozenset(repositories)


RepoName = Annotated[str, StringConstraints(min_length=1, max_length=100)]
SHA = Annotated[str, StringConstraints(min_length=40, max_length=64), AfterValidator(immutable_sha)]
Path = Annotated[str, StringConstraints(min_length=1, max_length=2048), AfterValidator(safe_source_path)]
Body = Annotated[str, StringConstraints(min_length=1, max_length=65536)]
Ref = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Repo(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    owner: RepoName
    repo: RepoName


class PullRequest(Repo):
    pr_number: int = Field(ge=1)


class Page(PullRequest):
    page: int = Field(default=1, ge=1, le=100)
    per_page: int = Field(default=100, ge=1, le=100)


class Commit(Repo):
    sha: SHA


class CommitRef(Repo):
    ref: Ref


class Compare(Repo):
    base: SHA
    head: SHA


class FileRead(Commit):
    path: Path


class InlineComment(PullRequest):
    commit_id: SHA
    path: Path
    line: int = Field(ge=1)
    side: Literal['LEFT', 'RIGHT'] = 'RIGHT'
    body: Body


class Review(PullRequest):
    commit_id: SHA
    event: Literal['COMMENT', 'REQUEST_CHANGES', 'APPROVE']
    body: Body


class Check(PullRequest):
    sha: SHA
    state: Literal['failure', 'success']
    description: Annotated[str, StringConstraints(min_length=1, max_length=140)]
