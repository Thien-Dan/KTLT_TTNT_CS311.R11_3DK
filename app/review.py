"""Input loading plus a legacy Phase 1 runner; Phase 2 UI uses session_service."""

import asyncio
import os
import uuid
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import httpx

from agent.config import AgentConfig
from agent.dispatcher import ToolDispatcher
from agent.logger import AgentLogger
from agent.loop import ReActAgent
from agent.state import AgentState
from github_integration.github_client import GitHubMCPClient, validate_repo_parts
from tools.review_tools import register_task_b_tools

MAX_DIFF_BYTES = 1_000_000


def parse_pr_url(url):
    try:
        parsed = urlparse(url.strip())
        parts = parsed.path.strip('/').split('/')
        if (parsed.scheme != 'https' or parsed.hostname != 'github.com' or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.port or len(parts) != 4 or parts[2] != 'pull'
                or not parts[3].isascii() or not parts[3].isdecimal() or int(parts[3]) < 1):
            raise ValueError('Invalid GitHub PR URL')
        owner, repo = parts[:2]
        validate_repo_parts(owner, repo)
        return owner, repo, int(parts[3])
    except (ValueError, AttributeError) as exc:
        raise ValueError('Enter a GitHub PR URL such as https://github.com/owner/repo/pull/123.') from exc


async def fetch_pr_snapshot(owner: str, repo: str, number: int, client) -> tuple[str, dict]:
    """Bind downloaded diff and dependent-file reads to a stable PR head."""
    from pr_tools.client import MCPGitHubClient

    before = await client.get_pr_details(owner, repo, number)
    diff = validate_diff(await client.get_pr_diff(owner, repo, number))
    if isinstance(client, MCPGitHubClient):
        await client.list_changed_files(owner, repo, number, page=1, per_page=100)
    after = await client.get_pr_details(owner, repo, number)
    if before["head"]["sha"] != after["head"]["sha"]:
        raise ValueError("PR head changed while loading diff; try again")
    return diff, {"owner": owner, "repo": repo, "pr_number": number, "head_sha": after["head"]["sha"]}


def load_pr_snapshot(url: str) -> tuple[str, dict | None]:
    """Public HTTP fallback stays read-only; token mode captures a stable head."""
    if not os.getenv("GITHUB_TOKEN"):
        return load_pr_diff(url), None
    owner, repo, number = parse_pr_url(url)
    try:
        return asyncio.run(fetch_pr_snapshot(owner, repo, number, GitHubMCPClient()))
    except httpx.HTTPError as exc:
        raise ValueError(f"Could not load GitHub PR snapshot: {exc}") from exc


def load_pr_diff(url: str) -> str:
    """Download a public GitHub PR diff, rejecting unrelated URLs and large responses."""
    owner, repo, number = parse_pr_url(url)
    if os.getenv("GITHUB_TOKEN"):
        try:
            return validate_diff(asyncio.run(GitHubMCPClient().get_pr_diff(owner, repo, number)))
        except httpx.HTTPError as exc:
            raise ValueError(f"Could not load GitHub PR diff: {exc}") from exc
    diff_url = f"https://github.com/{owner}/{repo}/pull/{number}.diff"
    request = Request(diff_url, headers={"User-Agent": "nhom-52-code-review/1.0"})
    with urlopen(request, timeout=20) as response:
        content = response.read(MAX_DIFF_BYTES + 1)
    if len(content) > MAX_DIFF_BYTES:
        raise ValueError("PR diff exceeds the 1 MB input limit.")
    return validate_diff(content.decode("utf-8-sig", errors="replace"))


def load_pr_context(url: str) -> dict | None:
    """Capture the reviewed PR head so comments cannot target a later commit."""
    if not os.getenv("GITHUB_TOKEN"):
        return None
    owner, repo, number = parse_pr_url(url)
    try:
        details = asyncio.run(GitHubMCPClient().get_pr_details(owner, repo, number))
    except httpx.HTTPError as exc:
        raise ValueError(f"Could not load GitHub PR details: {exc}") from exc
    return {"owner": owner, "repo": repo, "pr_number": number, "head_sha": details["head"]["sha"]}


def validate_diff(text: str) -> str:
    """Reject blank or oversized input before sending it to the model."""
    text = text.strip("\r\n")
    if not text.strip():
        raise ValueError("Provide a nonempty patch or git diff.")
    if len(text.encode("utf-8")) > MAX_DIFF_BYTES:
        raise ValueError("Diff exceeds the 1 MB input limit.")
    return text


def decode_patch(content: bytes) -> str:
    if len(content) > MAX_DIFF_BYTES:
        raise ValueError("Patch exceeds the 1 MB input limit.")
    return validate_diff(content.decode("utf-8-sig", errors="replace"))


def run_review(diff: str, *, config: AgentConfig | None = None,
               dispatcher: ToolDispatcher | None = None,
               llm_engine=None, log_dir: str | Path | None = None) -> AgentState:
    """Execute one review with a unique trace file and return its full state."""
    diff = validate_diff(diff)
    active_config = config or AgentConfig()
    if llm_engine is None and not active_config.api_key:
        raise ValueError("Set DEEPSEEK_API_KEY in .env before starting a live review.")
    session_id = f"review_{uuid.uuid4().hex}"
    logger = AgentLogger(
        log_dir=str(log_dir or active_config.log_dir),
        console_enabled=False,
        session_id=session_id,
    )
    # If no dispatcher is passed, automatically register Member B's review tools
    if dispatcher is None:
        dispatcher = ToolDispatcher()
        try:
            register_task_b_tools(dispatcher, repo_root=".", supplied_diff=diff)
        except Exception:  # noqa: BLE001, S110
            # Fallback if working directory doesn't have git repo
            pass

    agent = ReActAgent(config=active_config, dispatcher=dispatcher, logger=logger, llm_engine=llm_engine)
    return agent.run(task_id=session_id, code_context=diff,
                     task_description="Review this git diff. Present findings in a Markdown table with file, line, severity, issue, and suggested fix. If there are no issues, say so clearly.")
