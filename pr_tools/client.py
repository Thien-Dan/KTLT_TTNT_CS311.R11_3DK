"""Use MCP for review inputs and for publication after the persisted human decision."""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import httpx
from mcp.shared.memory import create_connected_server_and_client_session

from agent.approval import approval_expired
from agent.redaction import redact
from github_integration.actions import decision_digest, review_body
from github_integration.tools import (
    inline_comment_payload,
    inline_findings,
    publish_accepted_issues,
)
from pr_tools.audit import MCPAudit
from pr_tools.server import ERRORS, PRTools, safe_output


class MCPGitHubClient:
    """Reviewdesk client connected to an SDK server with an in-process MCP transport."""

    def __init__(self, github, repositories, audit_dir, *, thread_id=None, publication=None):
        self.github = github
        self.repositories = repositories
        self.audit_dir = audit_dir
        self.boundary = PRTools(github, repositories, MCPAudit(audit_dir), publication=publication,
                               thread_id=thread_id)
        self.publication = publication

    @property
    def token(self):
        return self.github.token

    def repo_scope(self, owner, repo):
        if hasattr(self.repositories, 'scope_for'):
            return self.repositories.scope_for(owner, repo)
        return 'read_write' if (owner.casefold(), repo.casefold()) in self.repositories else None

    def allows_write(self, owner, repo):
        return self.repo_scope(owner, repo) == 'read_write'

    def allowed_repository_entries(self):
        if hasattr(self.repositories, 'list_entries'):
            return self.repositories.list_entries()
        return [
            {'full_name': f'{owner}/{repo}', 'scope': 'read_write', 'source': 'env'}
            for owner, repo in sorted(self.repositories)
        ]

    def grant_repository(self, owner, repo, scope='read'):
        if not hasattr(self.repositories, 'set_repo'):
            raise ValueError('Chính sách allowlist hiện ở chế độ cố định.')
        return self.repositories.set_repo(owner, repo, scope)

    def revoke_repository(self, owner, repo):
        if not hasattr(self.repositories, 'remove_repo'):
            raise ValueError('Chính sách allowlist hiện ở chế độ cố định.')
        self.repositories.remove_repo(owner, repo)

    def for_review(self, thread_id):
        if not thread_id or thread_id == self.boundary.thread_id:
            return self
        return MCPGitHubClient(self.github, self.repositories, self.audit_dir, thread_id=thread_id)

    async def call(self, name, **arguments):
        async with create_connected_server_and_client_session(
            self.boundary.server, read_timeout_seconds=timedelta(seconds=180),
        ) as session:
            result = await session.call_tool(name, arguments)
        payload = result.structuredContent or {}
        if result.isError:
            code = payload.get('code')
            message = ERRORS.get(code, ERRORS['operation_failed'])
            if code == 'upstream_unavailable':
                raise ConnectionError(message)
            if code == 'upstream_error' and isinstance(payload.get('status'), int):
                request = httpx.Request('GET', 'https://api.github.com')
                raise httpx.HTTPStatusError(message, request=request,
                                            response=httpx.Response(payload['status'], request=request))
            raise ValueError(message)
        return payload['data']

    # Identity and repository discovery are UI/account operations, outside the model tool surface.
    async def get_identity(self):
        return await self.github.get_identity()

    async def list_repositories(self, page=1, per_page=30):
        return await self.github.list_repositories(page=page, per_page=per_page)

    async def list_allowed_repositories(self, page=1, per_page=30):
        offset = (page - 1) * per_page
        output = []
        for owner, repo in sorted(self.repositories)[offset:offset + per_page]:
            try:
                output.append(await self.github.get_repository(owner, repo))
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (403, 404):
                    raise
        return output

    async def list_pull_requests(self, owner, repo, **kwargs):
        self.boundary.check_repo(owner, repo)
        return await self.github.list_pull_requests(owner, repo, **kwargs)

    async def list_branches(self, owner, repo, **kwargs):
        self.boundary.check_repo(owner, repo)
        return await self.github.list_branches(owner, repo, **kwargs)

    async def list_commits(self, owner, repo, **kwargs):
        self.boundary.check_repo(owner, repo)
        return await self.github.list_commits(owner, repo, **kwargs)

    async def get_repository_permission(self, owner, repo, login):
        self.boundary.check_repo(owner, repo)
        return await self.github.get_repository_permission(owner, repo, login)

    async def get_pr_details(self, owner, repo, pr_number):
        return await self.call('get_pr', owner=owner, repo=repo, pr_number=pr_number)

    async def get_pr_diff(self, owner, repo, pr_number):
        return await self.call('get_pr_diff', owner=owner, repo=repo, pr_number=pr_number)

    async def list_changed_files(self, owner, repo, pr_number, *, page=1, per_page=100):
        return await self.call(
            'list_changed_files',
            owner=owner,
            repo=repo,
            pr_number=pr_number,
            page=page,
            per_page=per_page,
        )

    async def get_tree(self, owner, repo, sha):
        return await self.call('get_source_tree', owner=owner, repo=repo, sha=sha)

    async def get_file_content(self, owner, repo, path, ref):
        return await self.call('read_file_at_ref', owner=owner, repo=repo, path=path, sha=ref)

    async def get_commit(self, owner, repo, ref):
        return await self.call('resolve_ref', owner=owner, repo=repo, ref=ref)

    async def get_commit_diff(self, owner, repo, sha):
        return await self.call('get_commit_diff', owner=owner, repo=repo, sha=sha)

    async def compare_diff(self, owner, repo, base, head):
        return await self.call('compare_commits', owner=owner, repo=repo, base=base, head=head)

    async def list_inline_comments(self, owner, repo, pr_number):
        comments = []
        for page in range(1, 101):
            data = await self.call('list_review_comments', owner=owner, repo=repo, pr_number=pr_number, page=page)
            comments.extend(data['items'])
            if not data['has_next']:
                return comments
        raise ValueError('Lịch sử comment vượt giới hạn; chưa gửi hành động.')

    async def list_reviews(self, owner, repo, number):
        return await self.call('list_review_events', owner=owner, repo=repo, pr_number=number)

    async def list_commit_statuses(self, owner, repo, sha):
        return await self.call('list_commit_statuses', owner=owner, repo=repo, sha=sha)

    async def create_inline_comment(self, owner, repo, pr_number, commit_id, path, line, body, side='RIGHT'):
        return await self.call('post_review_comment', owner=owner, repo=repo, pr_number=pr_number,
                               commit_id=commit_id, path=path, line=line, body=body, side=side)

    async def submit_review(self, owner, repo, pr_number, event, body, *, commit_id, human_approved=False):
        if not human_approved:
            raise ValueError(ERRORS['approval_denied'])
        return await self.call('submit_review', owner=owner, repo=repo, pr_number=pr_number,
                               commit_id=commit_id, event=event, body=body)

    async def set_check_status(self, owner, repo, sha, state, description, *, human_approved=False):
        if not human_approved or not self.publication:
            raise ValueError(ERRORS['approval_denied'])
        return await self.call('set_check_status', owner=owner, repo=repo,
                               pr_number=self.publication.target['pr_number'], sha=sha,
                               state=state, description=description)


class ApprovedPublication:
    """An internal capability built from a checkpoint and its saved approval record."""

    def __init__(self, state, approval_dir, token=''):
        self.target = state['github_pr']
        self.deadline = state.get('approval_deadline')
        self.decision = state['human_decision']
        issues = state.get('issues', [])
        event_id = state.get('approval_event_id')
        if (not event_id or state.get('status') != 'reviewed' or not self.deadline
                or approval_expired(self.deadline) or not self.decision.get('publish_to_github')
                or self.decision.get('action') not in {'approve', 'edit'}):
            raise ValueError(ERRORS['approval_denied'])
        path = (Path(approval_dir) / 'approval_audit.sqlite3').resolve()
        try:
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
                row = db.execute('SELECT record FROM approval_audit WHERE event_id=?', (event_id,)).fetchone()
        except sqlite3.Error:
            raise ValueError(ERRORS['approval_denied']) from None
        audit = json.loads(row[0]) if row else {}
        expected = {'thread_id': state['thread_id'], 'review_revision': state.get('review_revision', 0),
                    'github_pr': self.target, 'decision': self.decision, 'after': issues,
                    'snapshot_sha256': hashlib.sha256(state.get('diff', '').encode()).hexdigest()}
        expected = json.loads(redact(json.dumps(expected, ensure_ascii=False)))
        if any(audit.get(key) != value for key, value in expected.items()):
            raise ValueError(ERRORS['approval_denied'])

        self.issues = safe_output(issues, token)
        self.decision = safe_output(self.decision, token)
        self.inline = set()
        for issue in inline_findings(self.issues):
            line, body, marker = inline_comment_payload(self.target, issue)
            side = 'LEFT' if issue.get('side') == 'OLD' else 'RIGHT'
            self.inline.add((issue['file_path'], line, side, body + '\n\n' + marker))
        digest = decision_digest(self.target, self.decision)
        self.review_body = review_body(self.decision, self.issues, f'<!-- code-review-action:{digest}:review -->')
        self.check_description = f'Human-approved review {digest}'

    def allows(self, name, args, head):
        if approval_expired(self.deadline) or (args.owner, args.repo, args.pr_number, head) != (
            self.target['owner'], self.target['repo'], self.target['pr_number'], self.target['head_sha'],
        ):
            return False
        if name == 'post_review_comment':
            return (args.path, args.line, args.side, args.body) in self.inline
        if name == 'submit_review':
            return args.event == self.decision.get('github_review') and args.body == self.review_body
        return (name == 'set_check_status' and args.state == self.decision.get('github_check')
                and args.description == self.check_description)


class MCPPublisher:
    def __init__(self, client, approval_dir):
        self.client = client
        self.approval_dir = approval_dir

    def publish_review(self, state):
        publication = ApprovedPublication(state, self.approval_dir, self.client.token)
        client = MCPGitHubClient(self.client.github, self.client.repositories, self.client.audit_dir,
                                thread_id=state['thread_id'], publication=publication)
        return publish_accepted_issues(publication.target, publication.issues, client=client,
                                       decision=publication.decision)
