"""Run pr-tools as a read-only MCP subprocess for an independent client."""

import asyncio
import os

from mcp.server.stdio import stdio_server

from github_integration.github_client import GitHubMCPClient
from pr_tools.audit import MCPAudit
from pr_tools.policy import RepositoryPolicy
from pr_tools.schema import repository_allowlist
from pr_tools.server import PRTools


async def main():
    audit_dir = os.getenv('PR_TOOLS_AUDIT_DIR', 'logs/pr-tools')
    raw = os.getenv('PR_TOOLS_REPOSITORIES', '').strip()
    repositories = repository_allowlist(raw) if raw else frozenset()
    policy = RepositoryPolicy(repositories, audit_dir, default_scope='read')
    if not len(policy):
        raise SystemExit('Đặt PR_TOOLS_REPOSITORIES=owner/repo trước khi mở pr-tools.')
    service = PRTools(GitHubMCPClient(), policy, MCPAudit(audit_dir))
    async with stdio_server() as (incoming, outgoing):
        await service.server.run(incoming, outgoing, service.server.create_initialization_options())


if __name__ == '__main__':
    asyncio.run(main())
