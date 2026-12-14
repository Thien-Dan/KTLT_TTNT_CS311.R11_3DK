"""The pr-tools MCP server. Each connection has a server-owned scope."""

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
from mcp import types
from mcp.server import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.shared.exceptions import McpError
from pydantic import AnyUrl, ValidationError

from agent.redaction import redact
from github_integration.github_client import MAX_SOURCE_BYTES, validate_repo_parts
from pr_tools import schema
from pr_tools.audit import call_id

KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / 'knowledge'
DOCUMENTS = {
    'pr-tools://knowledge/CONVENTIONS.md': 'CONVENTIONS.md',
    'pr-tools://knowledge/REVIEW_CHECKLIST.md': 'REVIEW_CHECKLIST.md',
}
PR_TEMPLATE = 'pr-tools://github/{owner}/{repo}/pulls/{pr_number}'


@dataclass(frozen=True)
class Operation:
    model: type[schema.Repo]
    description: str
    write: bool = False
    result_type: str = 'object'


OPERATIONS = {
    'get_pr': Operation(schema.PullRequest, 'Read metadata and head SHA for an allowlisted PR.'),
    'get_pr_diff': Operation(schema.PullRequest, 'Read the unified diff, limited to 1 MB.', result_type='string'),
    'list_changed_files': Operation(schema.Page, 'List changed file metadata, one page at a time.'),
    'read_file_at_ref': Operation(schema.FileRead, 'Read a permitted source path at an immutable SHA.', result_type='string'),
    'list_review_comments': Operation(schema.Page, 'List inline review comments for the PR.'),
    'post_review_comment': Operation(schema.InlineComment, 'Post a human-approved inline comment.', True),
    'submit_review': Operation(schema.Review, 'Send the human-approved PR review event.', True),
    'set_check_status': Operation(schema.Check, 'Send the approved status for the reviewed PR head.', True),
    'get_source_tree': Operation(schema.Commit, 'Enumerate safe source paths at an immutable SHA.'),
    'resolve_ref': Operation(schema.CommitRef, 'Resolve a commit or branch reference to its SHA.'),
    'get_commit_diff': Operation(schema.Commit, 'Read the diff for an immutable commit.', result_type='string'),
    'compare_commits': Operation(schema.Compare, 'Read the diff between two immutable commits.', result_type='string'),
    'list_review_events': Operation(schema.PullRequest, 'List prior review events for retry reconciliation.', result_type='array'),
    'list_commit_statuses': Operation(schema.Commit, 'List prior status events for retry reconciliation.', result_type='array'),
}

ERRORS = {
    'unknown_tool': 'Tool MCP không tồn tại.',
    'invalid_input': 'Tham số tool MCP không hợp lệ.',
    'repository_denied': 'Repository không nằm trong allowlist của pr-tools.',
    'scope_denied': 'Phiên MCP này chỉ có quyền read.',
    'approval_denied': 'Hành động không khớp quyết định đã duyệt hoặc PR head đã thay đổi.',
    'resource_denied': 'Resource MCP không tồn tại hoặc không được cấp quyền.',
    'upstream_error': 'GitHub từ chối yêu cầu MCP.',
    'upstream_unavailable': 'Kết nối GitHub qua MCP bị gián đoạn.',
    'operation_failed': 'Không thể xử lý thao tác MCP.',
    'audit_unavailable': 'Không thể ghi audit MCP.',
}


class Denied(ValueError):
    def __init__(self, code):
        super().__init__(ERRORS[code])
        self.code = code


def safe_output(value, token):
    """Preserve original layout and coordinates while masking credentials."""
    if isinstance(value, str):
        return redact(value.replace(token, '[ĐÃ CHE KHÓA]') if token else value)
    if isinstance(value, dict):
        return {safe_output(k, token): safe_output(v, token) for k, v in value.items()}
    if isinstance(value, list):
        return [safe_output(item, token) for item in value]
    return value


def pr_metadata(row):
    return {**{key: row[key] for key in ('number', 'title', 'body', 'state', 'html_url') if key in row},
            **{side: {key: row[side][key] for key in ('sha', 'ref') if key in row[side]}
               for side in ('head', 'base') if side in row}}


class PRTools:
    def __init__(self, github, repositories, audit, *, publication=None, thread_id=None):
        self.github = github
        self.repositories = repositories
        self.audit = audit
        self.publication = publication
        self.thread_id = thread_id
        self.scope = 'write' if publication else 'read'
        self.server = Server('pr-tools')
        self.server.list_tools()(self.list_tools)
        self.server.call_tool(validate_input=False)(self.call_tool)
        dispatch_tool = self.server.request_handlers[types.CallToolRequest]

        async def dispatch_known_tool(request):
            if request.params.name not in OPERATIONS:
                # The SDK's unknown-tool warning would log the untrusted tool name.
                return types.ServerResult(await self.call_tool('unknown_tool', {}))
            return await dispatch_tool(request)

        self.server.request_handlers[types.CallToolRequest] = dispatch_known_tool
        self.server.list_resources()(self.list_resources)
        self.server.list_resource_templates()(self.list_templates)
        self.server.read_resource()(self.read_resource)

    @property
    def token(self):
        return getattr(self.github, 'token', '')

    def check_repo(self, owner, repo, *, write=False):
        try:
            validate_repo_parts(owner, repo)
        except ValueError as exc:
            raise Denied('invalid_input') from exc
        if (owner.casefold(), repo.casefold()) not in self.repositories:
            raise Denied('repository_denied')
        if write and hasattr(self.repositories, 'allows_write') and not self.repositories.allows_write(owner, repo):
            raise Denied('scope_denied')

    async def list_tools(self):
        self.record(call_id(), 'list_tools', 'ok', time.monotonic(), None)
        return [types.Tool(name=name, description=op.description, inputSchema=op.model.model_json_schema(),
                           outputSchema={'type': 'object', 'required': ['data'],
                                         'properties': {'data': {'type': op.result_type}}},
                           annotations=types.ToolAnnotations(readOnlyHint=not op.write, openWorldHint=True))
                for name, op in OPERATIONS.items()]

    async def list_resources(self):
        self.record(call_id(), 'list_resources', 'ok', time.monotonic(), None)
        return [types.Resource(uri=AnyUrl(uri), name=name, mimeType='text/markdown',
                               description='Tài liệu đã triển khai cho nhóm.')
                for uri, name in DOCUMENTS.items()]

    async def list_templates(self):
        self.record(call_id(), 'list_resource_templates', 'ok', time.monotonic(), None)
        return [types.ResourceTemplate(uriTemplate=PR_TEMPLATE, name='Metadata PR',
                                       mimeType='application/json',
                                       description='Thông tin của PR thuộc allowlist.')]

    async def call_tool(self, name, arguments):
        started = time.monotonic()
        identifier = call_id()
        op = OPERATIONS.get(name)
        operation = name if op else 'unknown_tool'
        subject = None
        status = None
        try:
            if not op:
                raise Denied('unknown_tool')
            if op.write and not self.publication:
                raise Denied('scope_denied')
            payload = op.model.model_validate(arguments)
            self.check_repo(payload.owner, payload.repo, write=op.write)
            subject = self.subject(payload)
            if op.write:
                # A missing audit sink must block writes before contacting GitHub.
                self.record(identifier, operation, 'started', started, subject)
            data = await getattr(self, name)(payload)
            result = 'ok'
        except Denied as exc:
            result = exc.code
        except ValidationError:
            result = 'invalid_input'
        except httpx.HTTPStatusError as exc:
            result, status = 'upstream_error', exc.response.status_code
        except (httpx.TransportError, ConnectionError):
            result = 'upstream_unavailable'
        except sqlite3.Error:
            result = 'audit_unavailable'
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            result = 'operation_failed'
        try:
            self.record(identifier, operation, result, started, subject)
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            result, status = 'audit_unavailable', None
        if result != 'ok':
            return types.CallToolResult(isError=True, structuredContent={'code': result, 'status': status},
                                        content=[types.TextContent(type='text', text=ERRORS[result])])
        return {'data': safe_output(data, self.token)}

    def record(self, identifier, operation, result, started, subject):
        self.audit.record(call_id=identifier, operation=operation, scope=self.scope, result=result,
                          duration_ms=round((time.monotonic() - started) * 1000),
                          subject=subject, thread_id=safe_output(self.thread_id, self.token))

    def subject(self, args):
        subject = {'repo': f'{args.owner}/{args.repo}'}
        if isinstance(args, schema.PullRequest):
            subject['pr_number'] = args.pr_number
        if isinstance(args, schema.Commit):
            subject['sha'] = args.sha
        return safe_output(subject, self.token)

    async def read_resource(self, uri):
        identifier, started = call_id(), time.monotonic()
        uri = str(uri)
        subject = None
        result = 'resource_denied'
        try:
            if uri in DOCUMENTS:
                content = (KNOWLEDGE_DIR / DOCUMENTS[uri]).read_text(encoding='utf-8')
                mime = 'text/markdown'
            else:
                parts = uri.removeprefix('pr-tools://github/').split('/')
                if not uri.startswith('pr-tools://github/') or len(parts) != 4 or parts[2] != 'pulls':
                    raise Denied('resource_denied')
                owner, repo, _, number = parts
                args = schema.PullRequest(owner=owner, repo=repo, pr_number=int(number))
                self.check_repo(owner, repo)
                subject = self.subject(args)
                content = json.dumps(await self.get_pr(args), ensure_ascii=False)
                mime = 'application/json'
            result = 'ok'
            return [ReadResourceContents(safe_output(content, self.token), mime_type=mime)]
        except (Denied, httpx.HTTPError, ValueError, OSError, KeyError):
            raise McpError(types.ErrorData(code=types.INVALID_PARAMS, message=ERRORS[result])) from None
        finally:
            try:
                self.record(identifier, 'read_resource', result, started, subject)
            except (OSError, sqlite3.Error):
                raise McpError(types.ErrorData(code=types.INTERNAL_ERROR, message=ERRORS['audit_unavailable'])) from None

    async def get_pr(self, args):
        return pr_metadata(await self.github.get_pr_details(args.owner, args.repo, args.pr_number))

    async def get_pr_diff(self, args):
        return await self.github.get_pr_diff(args.owner, args.repo, args.pr_number)

    async def list_changed_files(self, args):
        rows = await self.github.list_changed_files(args.owner, args.repo, args.pr_number,
                                                    page=args.page, per_page=args.per_page)
        keys = ('filename', 'previous_filename', 'status', 'additions', 'deletions', 'changes', 'sha')
        return {'items': [{key: row[key] for key in keys if key in row} for row in rows],
                'has_next': len(rows) == args.per_page}

    async def read_file_at_ref(self, args):
        content = await self.github.get_file_content(args.owner, args.repo, args.path, args.sha)
        if not isinstance(content, str) or len(content.encode()) > MAX_SOURCE_BYTES:
            raise ValueError('Tệp nguồn vượt giới hạn.')
        return content

    async def list_review_comments(self, args):
        rows = await self.github.list_review_comments_page(args.owner, args.repo, args.pr_number,
                                                          page=args.page, per_page=args.per_page)
        return {'items': rows, 'has_next': len(rows) == args.per_page}

    async def get_source_tree(self, args):
        tree = await self.github.get_tree(args.owner, args.repo, args.sha)
        rows = tree.get('tree', [])
        paths = []
        for row in rows[:5000]:
            if row.get('type') != 'blob':
                continue
            try:
                path = schema.safe_source_path(row['path'])
            except ValueError:
                continue
            paths.append({'type': 'blob', 'path': path})
        return {'tree': paths, 'truncated': bool(tree.get('truncated')) or len(rows) > 5000}

    async def resolve_ref(self, args):
        return {'sha': (await self.github.get_commit(args.owner, args.repo, args.ref))['sha']}

    async def get_commit_diff(self, args):
        return await self.github.get_commit_diff(args.owner, args.repo, args.sha)

    async def compare_commits(self, args):
        return await self.github.compare_diff(args.owner, args.repo, args.base, args.head)

    async def list_review_events(self, args):
        return await self.github.list_reviews(args.owner, args.repo, args.pr_number)

    async def list_commit_statuses(self, args):
        return await self.github.list_commit_statuses(args.owner, args.repo, args.sha)

    async def check_write(self, name, args, head):
        if not self.publication.allows(name, args, head):
            raise Denied('approval_denied')
        details = await self.github.get_pr_details(args.owner, args.repo, args.pr_number)
        if details['head']['sha'] != head:
            raise Denied('approval_denied')

    async def post_review_comment(self, args):
        await self.check_write('post_review_comment', args, args.commit_id)
        return await self.github.create_inline_comment(**args.model_dump())

    async def submit_review(self, args):
        await self.check_write('submit_review', args, args.commit_id)
        return await self.github.submit_review(**args.model_dump(), human_approved=True)

    async def set_check_status(self, args):
        await self.check_write('set_check_status', args, args.sha)
        return await self.github.set_check_status(**args.model_dump(exclude={'pr_number'}), human_approved=True)
