"""Standalone external MCP client demo connecting to `python -m pr_tools` over stdio.

Usage (offline/read-only discovery & security boundary demo):
    python scripts/demo_external_mcp_client.py --repo Thien-Dan/fastapi-ecommerce-api-demo

Usage (live PR read on an allowlisted repo with GITHUB_TOKEN in environment):
    python scripts/demo_external_mcp_client.py --repo Thien-Dan/fastapi-ecommerce-api-demo --pr 1
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def run_demo(repository: str, pr_number: int | None, audit_dir: Path) -> dict:
    owner, sep, repo = repository.partition('/')
    if not sep:
        raise ValueError('Tham số --repo cần định dạng owner/repo.')
    audit_dir.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        'PR_TOOLS_REPOSITORIES': repository,
        'PR_TOOLS_AUDIT_DIR': str(audit_dir),
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=['-m', 'pr_tools'],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
    )
    summary: dict = {'repository': repository, 'audit_dir': str(audit_dir)}
    async with stdio_client(params) as (incoming, outgoing), ClientSession(incoming, outgoing) as client:
        init = await client.initialize()
        summary['server'] = init.serverInfo.name

        tools = (await client.list_tools()).tools
        summary['tools'] = [
            {'name': tool.name, 'read_only': bool(tool.annotations and tool.annotations.readOnlyHint)}
            for tool in tools
        ]

        resources = (await client.list_resources()).resources
        templates = (await client.list_resource_templates()).resourceTemplates
        summary['resources'] = [str(r.uri) for r in resources]
        summary['resource_templates'] = [t.uriTemplate for t in templates]

        conventions = await client.read_resource('pr-tools://knowledge/CONVENTIONS.md')
        summary['conventions_preview'] = conventions.contents[0].text.splitlines()[0]

        denied_write = await client.call_tool('post_review_comment', {
            'owner': owner, 'repo': repo, 'pr_number': pr_number or 1,
            'commit_id': 'a' * 40, 'path': 'app.py', 'line': 1, 'body': 'Demo write from read-only client',
        })
        summary['read_only_write_attempt'] = {
            'is_error': denied_write.isError,
            'code': (denied_write.structuredContent or {}).get('code'),
        }

        denied_repo = await client.call_tool('get_pr', {'owner': 'other-org', 'repo': 'outside-repo', 'pr_number': 1})
        summary['outside_allowlist_attempt'] = {
            'is_error': denied_repo.isError,
            'code': (denied_repo.structuredContent or {}).get('code'),
        }

        denied_path = await client.call_tool('read_file_at_ref', {
            'owner': owner, 'repo': repo, 'sha': 'a' * 40, 'path': '../../.env',
        })
        summary['path_traversal_attempt'] = {
            'is_error': denied_path.isError,
            'code': (denied_path.structuredContent or {}).get('code'),
        }

        if pr_number is not None:
            pr_res = await client.call_tool('get_pr', {'owner': owner, 'repo': repo, 'pr_number': pr_number})
            summary['live_get_pr'] = {
                'is_error': pr_res.isError,
                'data': (pr_res.structuredContent or {}).get('data') if not pr_res.isError else pr_res.structuredContent,
            }

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', default='Thien-Dan/fastapi-ecommerce-api-demo', help='Allowlisted owner/repo')
    parser.add_argument('--pr', type=int, default=None, help='Optional PR number to fetch live via get_pr')
    parser.add_argument('--audit-dir', type=Path, default=Path('logs/pr-tools-external-demo'))
    args = parser.parse_args()
    result = asyncio.run(run_demo(args.repo, args.pr, args.audit_dir))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
