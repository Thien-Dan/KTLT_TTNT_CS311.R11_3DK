"""Register MCP tools with Agent ToolDispatcher."""

import asyncio
import hashlib
import re

import httpx

from agent.dispatcher import ToolDispatcher
from agent.redaction import redact
from agent.severity import SEVERITY_LABELS, severity_rank
from github_integration.actions import _run_async, maintainer, publish_actions
from github_integration.github_client import GitHubMCPClient
from github_integration.offline_mock import OfflineMockClient
from tools.review_tools import _private_patch


def register_mcp_tools(dispatcher: ToolDispatcher, client: GitHubMCPClient | OfflineMockClient | None = None,
                       *, target: dict | None = None, reviewed_diff: str | None = None) -> None:
    """Register GitHub MCP tools into a ToolDispatcher instance."""
    mcp_client = client or OfflineMockClient()

    def check_target(owner, repo, number=None):
        if target and (owner != target["owner"] or repo != target["repo"] or
                       (number is not None and number != target["pr_number"])):
            raise ValueError("GitHub tool must stay within the reviewed pull request")

    def github_get_pr_diff(owner: str, repo: str, pr_number: int) -> str:
        """Fetch unified git diff for a GitHub Pull Request."""
        check_target(owner, repo, pr_number)
        if target and reviewed_diff is not None:
            return reviewed_diff
        if asyncio.iscoroutinefunction(mcp_client.get_pr_diff):
            return _run_async(mcp_client.get_pr_diff(owner, repo, pr_number))
        return str(mcp_client.get_pr_diff(owner, repo, pr_number))

    def github_get_file(owner: str, repo: str, path: str, ref: str | None = None) -> str:
        """Fetch full content of a file from a repository."""
        check_target(owner, repo)
        if _private_patch(path):
            raise ValueError("Không được đọc tệp có thể chứa thông tin xác thực.")
        if target:
            if ref is not None and ref != target["head_sha"]:
                raise ValueError("File reads must use the reviewed head SHA")
            ref = target["head_sha"]
        else:
            ref = ref or "main"
        if asyncio.iscoroutinefunction(mcp_client.get_file_content):
            return _run_async(mcp_client.get_file_content(owner, repo, path, ref))
        return str(mcp_client.get_file_content(owner, repo, path, ref))

    dispatcher.register(
        name="github_get_pr_diff",
        func=github_get_pr_diff,
        description="Fetch unified git diff text for a specified GitHub Pull Request.",
    )
    dispatcher.register(
        name="github_get_file",
        func=github_get_file,
        description="Fetch the complete contents of any file in the GitHub repository.",
    )


def inline_findings(issues):
    from agent.config import MAX_INLINE_FINDINGS

    return sorted((i for i in issues if i.get("review_status") in {"accepted", "edited"}),
        key=lambda i: severity_rank(i.get('severity', 'minor')))[:MAX_INLINE_FINDINGS]


def inline_comment_payload(target, issue):
    body = (f"{SEVERITY_LABELS.get(issue['severity'], 'Nhận xét')}: {issue['description']}\n\n"
            f"Gợi ý sửa: {issue.get('suggested_fix') or 'Xem báo cáo kiểm tra.'}")
    code = issue.get('suggestion')
    line = issue['line_number']
    if code and issue.get('suggestion_status') == 'verified' and issue.get('side', 'NEW') == 'NEW':
        line = issue.get('suggestion_line') or line
        if not isinstance(line, int) or isinstance(line, bool) or line < 1:
            raise ValueError('Dòng sửa không hợp lệ.')
        if line != issue['line_number']:
            body += f"\n\nPhát hiện ở dòng {issue['line_number']}, đề xuất sửa dòng {line}."
        fence = '`' * max(3, 1 + max((len(m) for m in re.findall(r"`+", code)), default=0))
        body += f'\n\n{fence}suggestion\n{code.rstrip()}\n{fence}'
    body = redact(body)
    fingerprint = hashlib.sha256(
        f"{target['head_sha']}:{issue['file_path']}:{line}:{issue.get('side', 'NEW')}:{body}".encode()
    ).hexdigest()[:16]
    return line, body, f'<!-- code-review-agent:{fingerprint} -->'


def publish_accepted_issues(target: dict, issues: list[dict],
                            client: GitHubMCPClient | OfflineMockClient | None = None, *, decision: dict | None = None) -> list[dict]:
    """Publish only human-approved findings against the exact reviewed PR head."""
    mcp_client = client or GitHubMCPClient()
    accepted = inline_findings(issues)
    for issue in accepted:
        if not issue.get("file_path") or not isinstance(issue.get("line_number"), int) or issue["line_number"] < 1:
            raise ValueError("Accepted GitHub finding needs a file path and positive line number")

    async def publish() -> list[dict]:
        owner, repo, number = target["owner"], target["repo"], target["pr_number"]
        if decision and (decision.get("github_review") or decision.get("github_check")):
            if not decision.get('publish_to_github') or decision.get('action') not in {'approve', 'edit'}:
                raise ValueError('Chưa duyệt hành động GitHub.')
            actor = await maintainer(mcp_client, target)
            if actor != decision.get("github_actor"):
                raise ValueError("Tài khoản GitHub không khớp quyết định đã duyệt.")
        details = await mcp_client.get_pr_details(owner, repo, number)
        if details["head"]["sha"] != target["head_sha"]:
            raise ValueError("PR head changed since review; rerun the review before publishing")
        existing = await mcp_client.list_inline_comments(owner, repo, number)
        comments = []
        for issue in accepted:
            line, body, marker = inline_comment_payload(target, issue)
            legacy = hashlib.sha256((f"{target['head_sha']}:{issue['file_path']}:{issue['line_number']}:{issue['description']}"
                + (':OLD' if issue.get('side') == 'OLD' else '')).encode()).hexdigest()[:16]
            legacy_marker = f'<!-- code-review-agent:{legacy} -->'
            prior = next((item for item in existing if (
                marker in (item.get('body') or '') or legacy_marker in (item.get('body') or ''))
                and (item.get('body') or '').rsplit('\n\n', 1)[0] == body
                and item.get('path') == issue['file_path']
                and (item.get('line') or item.get('original_line')) == line
                and item.get('side', 'RIGHT') == ('LEFT' if issue.get('side') == 'OLD' else 'RIGHT')
                and item.get('commit_id') == target['head_sha']), None)
            if prior is not None:
                comments.append(prior)
                continue
            body += '\n\n' + marker
            if (await mcp_client.get_pr_details(owner, repo, number))['head']['sha'] != target['head_sha']:
                raise ValueError('PR head đã đổi trong lúc xuất bản; dừng trước nhận xét tiếp theo.')
            if issue.get('side') == 'OLD':
                posted = await mcp_client.create_inline_comment(
                    owner, repo, number, target['head_sha'], issue['file_path'], issue['line_number'], body, side='LEFT')
                comments.append(posted)
                existing.append(posted)
                continue
            posted = await mcp_client.create_inline_comment(
                owner, repo, number, target["head_sha"], issue["file_path"], line, body)
            comments.append(posted)
            existing.append(posted)
        comments.extend(await publish_actions(mcp_client, target, decision or {}, issues))
        return comments

    if not accepted and not (decision and (decision.get("github_review") or decision.get("github_check"))):
        return []
    try:
        return _run_async(publish())
    except httpx.TransportError as exc:
        raise ConnectionError('Kết nối GitHub gián đoạn; tiếp tục phiên để kiểm tra và gửi phần còn thiếu.') from exc
    except httpx.HTTPStatusError as exc:
        raise ValueError(f"GitHub publication failed (HTTP {exc.response.status_code}).") from exc
    except httpx.HTTPError as exc:
        raise ValueError("GitHub publication failed due to an HTTP error.") from exc
