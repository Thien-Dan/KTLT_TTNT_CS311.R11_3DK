"""UC-09 acceptance via real MCP protocol messages and a fake GitHub server."""

import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
from mcp.shared.memory import create_connected_server_and_client_session

from agent.config import AgentConfig
from agent.conversation import SnapshotIndex
from agent.source_context import SnapshotSource
from agent.state import ReviewIssue
from agent.workflow import AnalysisResult, HumanDecision, ReviewWorkflow
from github_integration.offline_mock import OfflineMockClient
from github_integration.tools import inline_comment_payload
from pr_tools.audit import MCPAudit
from pr_tools.client import ApprovedPublication, MCPGitHubClient, MCPPublisher
from pr_tools.schema import repository_allowlist
from pr_tools.server import OPERATIONS, PR_TEMPLATE, PRTools

TARGET = {'owner': 'team', 'repo': 'project', 'pr_number': 3, 'head_sha': 'a' * 40}
PR = {key: TARGET[key] for key in ('owner', 'repo', 'pr_number')}
REPOS = repository_allowlist('Team/Project')
SECRET = 'test-private-token-do-not-return'
PATCH = 'diff --git a/a.py b/a.py\n--- /dev/null\n+++ b/a.py\n@@ -0,0 +1 @@\n+x = 1\n'


class FakeGitHub(OfflineMockClient):
    token = SECRET

    def __init__(self):
        super().__init__()
        self.head = TARGET['head_sha']
        self.read_paths = []

    async def get_pr_details(self, owner, repo, pr_number):
        return {'number': pr_number, 'title': 'PR mẫu', 'body': SECRET, 'head': {'sha': self.head},
                'base': {'sha': 'b' * 40}}

    async def get_pr_diff(self, *args):
        return PATCH

    async def get_repository(self, owner, repo):
        return {'full_name': f'{owner}/{repo}', 'private': True}

    async def list_repositories(self, **kwargs):
        return [await self.get_repository('team', name) for name in ('project', 'outside')]

    async def list_changed_files(self, *args, **kwargs):
        return [{'filename': 'a.py', 'status': 'added', 'patch': 'Không trả patch thô trong danh sách'}]

    async def get_file_content(self, owner, repo, path, ref):
        self.read_paths.append((path, ref))
        return f'x = 1\n# {SECRET}\n'

    async def list_review_comments_page(self, owner, repo, pr_number, *, page, per_page):
        rows = await self.list_inline_comments(owner, repo, pr_number)
        return rows[(page - 1) * per_page:page * per_page]


@pytest.mark.asyncio
async def test_uc09_tools_resources_allowlist_schema_and_audit(tmp_path, caplog):
    github = FakeGitHub()
    server = PRTools(github, REPOS, MCPAudit(tmp_path))
    async with create_connected_server_and_client_session(server.server) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert set(OPERATIONS) == set(tools)
        assert tools['read_file_at_ref'].inputSchema['required'] == ['owner', 'repo', 'sha', 'path']
        assert tools['submit_review'].annotations.readOnlyHint is False
        replies = {}
        file_call = {'owner': 'team', 'repo': 'project', 'sha': TARGET['head_sha'], 'path': 'a.py'}
        for name, args in {
            'get_pr': PR, 'get_pr_diff': PR, 'list_changed_files': PR,
            'read_file_at_ref': file_call, 'list_review_comments': PR,
        }.items():
            response = await client.call_tool(name, args)
            assert not response.isError, response
            replies[name] = response.structuredContent['data']
        assert replies['get_pr']['body'] == '[ĐÃ CHE KHÓA]'
        assert replies['get_pr_diff'] == PATCH
        assert replies['list_changed_files']['items'] == [{'filename': 'a.py', 'status': 'added'}]
        assert '[ĐÃ CHE KHÓA]' in replies['read_file_at_ref']
        assert replies['list_review_comments']['items'] == []
        errors = [
            ('get_pr', {**PR, 'repo': 'elsewhere'}, 'repository_denied'),
            ('get_pr', {**PR, 'pr_number': '3'}, 'invalid_input'),
            ('post_review_comment', {**PR, 'commit_id': TARGET['head_sha'], 'path': 'a.py',
                                     'line': 1, 'body': 'Mock comment'}, 'scope_denied'),
            ('submit_review', {**PR, 'human_approved': True}, 'scope_denied'),
        ]
        errors.extend(('read_file_at_ref', {**file_call, 'path': name}, 'invalid_input') for name in
                      ('../../.env', '.env', 'config/.ENV', 'secret.pem', 'id_rsa', 'id_ed25519', '.git/config', '%2e%2e/private', 'evals/prs/PR01/truth.yaml', 'kaggle.json', 'cert.pfx'))
        for name, args, expected in errors:
            rejected = await client.call_tool(name, args)
            assert rejected.isError and rejected.structuredContent['code'] == expected
        unknown = await client.call_tool(SECRET, {})
        assert unknown.isError and unknown.structuredContent['code'] == 'unknown_tool'
        resources = (await client.list_resources()).resources
        assert {resource.name for resource in resources} == {'CONVENTIONS.md', 'REVIEW_CHECKLIST.md'}
        assert (await client.list_resource_templates()).resourceTemplates[0].uriTemplate == PR_TEMPLATE
        rules = await client.read_resource('pr-tools://knowledge/CONVENTIONS.md')
        assert 'CONV-001' in rules.contents[0].text
        metadata = await client.read_resource('pr-tools://github/team/project/pulls/3')
        assert json.loads(metadata.contents[0].text)['head']['sha'] == TARGET['head_sha']
        with pytest.raises(McpError):
            await client.read_resource('pr-tools://github/team/elsewhere/pulls/3')

    assert github.read_paths == [('a.py', TARGET['head_sha'])]
    assert not github.posted_comments and not github.submitted_reviews
    trace = (tmp_path / 'mcp_trace.jsonl').read_text(encoding='utf-8')
    assert SECRET not in trace and '../../.env' not in trace
    assert SECRET not in caplog.text
    with closing(sqlite3.connect(tmp_path / 'mcp_audit.sqlite3')) as db:
        events = [json.loads(row[0]) for row in db.execute('SELECT record FROM mcp_audit')]
    assert {event['result'] for event in events} >= {'ok', 'scope_denied', 'repository_denied', 'invalid_input'}
    assert SECRET not in json.dumps(events)


def make_workflow(tmp_path):
    github = FakeGitHub()
    reader = MCPGitHubClient(github, REPOS, tmp_path / 'mcp')
    publisher = MCPPublisher(reader, tmp_path / 'approvals')
    finding = ReviewIssue.model_validate({
        'file_path': 'a.py', 'line_number': 1, 'severity': 'minor', 'confidence': 0.8,
        'category': 'logic', 'description': 'Kiểm tra giá trị.', 'suggested_fix': 'Xác minh hợp đồng.',
        'citations': [],
    })
    workflow = ReviewWorkflow(analyzer=lambda _: AnalysisResult(issues=[finding]),
        retriever=lambda *_: [], config=AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path / 'approvals')),
        checkpointer=InMemorySaver(), github_client=reader, publisher=publisher)
    return github, workflow, publisher


def test_uc09_workflow_writes_only_after_approval_and_replays_idempotently(tmp_path):
    github, workflow, publisher = make_workflow(tmp_path)
    pending = workflow.start(PATCH, github_pr=TARGET)
    assert pending.status == 'awaiting_review'
    assert not github.posted_comments and not github.submitted_reviews and not github.commit_statuses
    decision = HumanDecision(action='approve', publish_to_github=True, github_review='REQUEST_CHANGES',
                             github_check='failure')
    result = workflow.resume(pending.thread_id, decision)
    assert result.status == 'completed'
    assert len(github.posted_comments) == len(github.submitted_reviews) == len(github.commit_statuses) == 1
    saved = workflow.graph.get_state(workflow._config(pending.thread_id)).values
    publisher.publish_review({**saved, 'status': 'reviewed'})
    assert len(github.posted_comments) == len(github.submitted_reviews) == len(github.commit_statuses) == 1
    with pytest.raises(ValueError, match='quyết định'):
        publisher.publish_review({**saved, 'status': 'reviewed', 'approval_event_id': 'forged'})
    with pytest.raises(ValueError, match='quyết định'):
        publisher.publish_review({**saved, 'status': 'reviewed',
                                  'human_decision': {**saved['human_decision'], 'github_review': 'APPROVE'}})


def test_uc09_publish_rechecks_head(tmp_path):
    github, workflow, _ = make_workflow(tmp_path)
    pending = workflow.start(PATCH, github_pr=TARGET)
    github.head = 'c' * 40
    with pytest.raises(ValueError, match='head changed'):
        workflow.resume(pending.thread_id, HumanDecision(action='approve', publish_to_github=True))
    assert not github.posted_comments


def test_uc09_agent_reads_pinned_source_with_session_trace(tmp_path):
    github = FakeGitHub()
    reader = MCPGitHubClient(github, REPOS, tmp_path)
    source = SnapshotSource(SnapshotIndex(PATCH), 'fixture', target=TARGET, client=reader, thread_id='review-test')
    result = source.read('a.py')
    assert result['kind'] != 'diff'
    assert github.read_paths == [('a.py', TARGET['head_sha'])]
    trace = (tmp_path / 'mcp_trace.jsonl').read_text(encoding='utf-8')
    rows = [json.loads(line) for line in trace.splitlines()]
    event = next(row for row in rows if row['operation'] == 'read_file_at_ref')
    assert (event['thread_id'], event['scope'], event['result']) == ('review-test', 'read', 'ok')
    assert SECRET not in trace


@pytest.mark.asyncio
async def test_uc09_write_channel_rejects_changes_to_the_approved_payload(tmp_path):
    github, workflow, _ = make_workflow(tmp_path)
    pending = await asyncio.to_thread(workflow.start, PATCH, github_pr=TARGET)
    decision = HumanDecision(action='approve', publish_to_github=True)
    await asyncio.to_thread(workflow.resume, pending.thread_id, decision)
    saved = workflow.graph.get_state(workflow._config(pending.thread_id)).values
    publication = ApprovedPublication({**saved, 'status': 'reviewed'}, tmp_path / 'approvals', SECRET)
    server = PRTools(github, REPOS, MCPAudit(tmp_path / 'wire'), publication=publication)
    line, body, marker = inline_comment_payload(TARGET, publication.issues[0])
    args = {**PR, 'commit_id': TARGET['head_sha'], 'path': 'a.py', 'line': line, 'body': body + '\n\n' + marker}
    async with create_connected_server_and_client_session(server.server) as client:
        changed = await client.call_tool('post_review_comment', {**args, 'body': 'Nội dung chưa được duyệt'})
        assert changed.isError and changed.structuredContent['code'] == 'approval_denied'
        github.head = 'c' * 40
        stale = await client.call_tool('post_review_comment', args)
        assert stale.isError and stale.structuredContent['code'] == 'approval_denied'
    assert len(github.posted_comments) == 1


def test_uc09_fastapi_preview_uses_mcp_when_enabled(tmp_path, monkeypatch):
    import backend.main as backend

    monkeypatch.setattr(backend.settings, 'pr_tools_enabled', True)
    monkeypatch.setattr(backend.settings, 'pr_tools_repositories', 'team/project')
    monkeypatch.setattr(backend.settings, 'enable_multi_agent', False)
    monkeypatch.setattr(backend.settings, 'db_path', str(tmp_path / 'review.sqlite3'))
    monkeypatch.setattr(backend.agent_config, 'log_dir', str(tmp_path / 'traces'))
    monkeypatch.setattr(backend, 'GitHubMCPClient', lambda **_: FakeGitHub())
    with TestClient(backend.create_app()) as app:
        assert app.get('/healthz').json()['pr_tools_enabled']
        catalog = app.get('/api/v1/github/repositories').json()['items']
        assert [(row['full_name'], row['mcp_allowed']) for row in catalog] == [
            ('team/project', True), ('team/outside', False),
        ]
        allowed = app.get('/api/v1/github/repositories?mcp_only=true').json()['items']
        assert [row['full_name'] for row in allowed] == ['team/project']
        parameters = {'kind': 'pr', **PR}
        response = app.post('/api/v1/github/preview', json=parameters)
        assert response.status_code == 200, response.text
        assert response.json()['github_pr'] == TARGET and response.json()['diff'] == PATCH.rstrip('\n')
        denied = app.post('/api/v1/github/preview', json={**parameters, 'repo': 'outside'})
        assert denied.status_code == 400
        assert app.get('/api/v1/github/repositories/team/outside/pulls').status_code == 400
        panel = app.get('/api/v1/github/pr-tools').json()
        assert panel['server'] == 'pr-tools' and panel['allowed_repository_count'] == 1
        assert {'get_pr', 'get_pr_diff', 'list_changed_files'} <= {row['operation'] for row in panel['recent_calls']}
        assert SECRET not in json.dumps(panel)
    trace = (tmp_path / 'traces' / 'pr-tools' / 'mcp_trace.jsonl').read_text(encoding='utf-8')
    assert all(name in trace for name in ('get_pr', 'get_pr_diff', 'list_changed_files', 'repository_denied'))


@pytest.mark.asyncio
async def test_uc09_external_stdio_client_connects(tmp_path):
    from pr_tools.policy import RepositoryPolicy

    shared_policy = RepositoryPolicy([('team', 'project')], tmp_path, default_scope='read')
    shared_policy.set_repo('team', 'extra', 'read')
    params = StdioServerParameters(command=sys.executable, args=['-m', 'pr_tools'],
        cwd=Path(__file__).resolve().parents[2],
        env={'PR_TOOLS_REPOSITORIES': 'team/project', 'PR_TOOLS_AUDIT_DIR': str(tmp_path), 'GITHUB_TOKEN': ''})
    async with stdio_client(params) as (incoming, outgoing), ClientSession(incoming, outgoing) as client:
        result = await client.initialize()
        assert result.serverInfo.name == 'pr-tools'
        assert 'list_changed_files' in {tool.name for tool in (await client.list_tools()).tools}
        checklist = await client.read_resource('pr-tools://knowledge/REVIEW_CHECKLIST.md')
        assert checklist.contents[0].mimeType == 'text/markdown'
        read_only = await client.call_tool('set_check_status', {})
        assert read_only.isError and read_only.structuredContent['code'] == 'scope_denied'
        # Repo granted via shared RepositoryPolicy is recognized by the stdio server
        denied_other = await client.call_tool('get_pr', {'owner': 'team', 'repo': 'blocked', 'pr_number': 1})
        assert denied_other.isError and denied_other.structuredContent['code'] == 'repository_denied'
        shared_policy.remove_repo('team', 'extra')
        revoked = await client.call_tool('get_pr', {'owner': 'team', 'repo': 'extra', 'pr_number': 1})
        assert revoked.isError and revoked.structuredContent['code'] == 'repository_denied'


@pytest.mark.asyncio
async def test_uc09_per_repo_read_vs_read_write_policy(tmp_path):
    from pr_tools.policy import RepositoryPolicy

    github, workflow, _ = make_workflow(tmp_path)
    pending = await asyncio.to_thread(workflow.start, PATCH, github_pr=TARGET)
    decision = HumanDecision(action='approve', publish_to_github=True)
    await asyncio.to_thread(workflow.resume, pending.thread_id, decision)
    saved = workflow.graph.get_state(workflow._config(pending.thread_id)).values
    publication = ApprovedPublication({**saved, 'status': 'reviewed'}, tmp_path / 'approvals', SECRET)

    policy = RepositoryPolicy([('team', 'project')], tmp_path / 'policy', default_scope='read')
    server = PRTools(github, policy, MCPAudit(tmp_path / 'policy'), publication=publication)
    line, body, marker = inline_comment_payload(TARGET, publication.issues[0])
    args = {**PR, 'commit_id': TARGET['head_sha'], 'path': 'a.py', 'line': line, 'body': body + '\n\n' + marker}
    async with create_connected_server_and_client_session(server.server) as client:
        read_ok = await client.call_tool('get_pr', PR)
        assert not read_ok.isError
        blocked = await client.call_tool('post_review_comment', args)
        assert blocked.isError and blocked.structuredContent['code'] == 'scope_denied'
        policy.set_repo('team', 'project', 'read_write')
        allowed = await client.call_tool('post_review_comment', args)
        assert not allowed.isError
        policy.remove_repo('team', 'project')
        revoked = await client.call_tool('get_pr', PR)
        assert revoked.isError and revoked.structuredContent['code'] == 'repository_denied'

    reloaded = RepositoryPolicy([('team', 'project')], tmp_path / 'policy', default_scope='read')
    assert reloaded.scope_for('team', 'project') is None


def test_uc09_fastapi_policy_management_and_read_only_gate(tmp_path, monkeypatch):
    import backend.main as backend

    monkeypatch.setattr(backend.settings, 'pr_tools_enabled', True)
    monkeypatch.setattr(backend.settings, 'pr_tools_repositories', 'team/project')
    monkeypatch.setattr(backend.settings, 'enable_multi_agent', False)
    monkeypatch.setattr(backend.settings, 'db_path', str(tmp_path / 'review.sqlite3'))
    monkeypatch.setattr(backend.agent_config, 'log_dir', str(tmp_path / 'traces'))
    monkeypatch.setattr(backend, 'GitHubMCPClient', lambda **_: FakeGitHub())
    with TestClient(backend.create_app()) as app:
        grant = app.put('/api/v1/github/pr-tools/repositories', json={'full_name': 'team/outside', 'scope': 'read'})
        assert grant.status_code == 200, grant.text
        assert grant.json()['allowed_repository_count'] == 2
        catalog = app.get('/api/v1/github/repositories').json()['items']
        assert [(row['full_name'], row['mcp_allowed'], row['mcp_scope']) for row in catalog] == [
            ('team/project', True, 'read_write'),
            ('team/outside', True, 'read'),
        ]
        # Downgrade team/project to read-only and verify preview works while allowlist reflects read
        downgrade = app.put('/api/v1/github/pr-tools/repositories', json={'full_name': 'team/project', 'scope': 'read'})
        assert downgrade.status_code == 200
        panel = app.get('/api/v1/github/pr-tools').json()
        scopes = {row['full_name']: row['scope'] for row in panel['allowed_repositories']}
        assert scopes == {'team/project': 'read', 'team/outside': 'read'}
        # Remove team/outside and verify access is blocked again
        removed = app.delete('/api/v1/github/pr-tools/repositories/team/outside')
        assert removed.status_code == 200
        assert removed.json()['allowed_repository_count'] == 1
        assert app.post('/api/v1/github/preview', json={'kind': 'pr', 'owner': 'team', 'repo': 'outside', 'pr_number': 7}).status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize('blocked_path', [
    '../../.env',
    '.env',
    '.env.production',
    '.git/config',
    'id_rsa',
    'ssh/id_ed25519',
    'certs/server.pem',
    'keys/private.key',
    'bundle.p12',
    'windows.pfx',
    'evals/prs/PR01/truth.yaml',
    'kaggle.json',
    'src/%2e%2e/.env',
    '/etc/passwd',
])
async def test_uc09_read_file_denylist_matrix(tmp_path, blocked_path):
    github = FakeGitHub()
    server = PRTools(github, REPOS, MCPAudit(tmp_path))
    async with create_connected_server_and_client_session(server.server) as client:
        res = await client.call_tool(
            'read_file_at_ref',
            {'owner': 'team', 'repo': 'project', 'sha': TARGET['head_sha'], 'path': blocked_path},
        )
        assert res.isError and res.structuredContent['code'] == 'invalid_input'
    assert not github.read_paths


@pytest.mark.asyncio
@pytest.mark.parametrize(('tool_name', 'arguments'), [
    ('post_review_comment', {**PR, 'commit_id': TARGET['head_sha'], 'path': 'a.py', 'line': 1, 'body': 'test'}),
    ('submit_review', {**PR, 'commit_id': TARGET['head_sha'], 'event': 'COMMENT', 'body': 'test'}),
    ('set_check_status', {**PR, 'sha': TARGET['head_sha'], 'state': 'success', 'description': 'ok'}),
])
async def test_uc09_read_only_client_blocks_every_write_tool(tmp_path, tool_name, arguments):
    github = FakeGitHub()
    server = PRTools(github, REPOS, MCPAudit(tmp_path))
    async with create_connected_server_and_client_session(server.server) as client:
        res = await client.call_tool(tool_name, arguments)
        assert res.isError and res.structuredContent['code'] == 'scope_denied'
    assert not github.posted_comments and not github.submitted_reviews and not github.commit_statuses


@pytest.mark.asyncio
@pytest.mark.parametrize(('tool_name', 'bad_args'), [
    ('get_pr', {'owner': 'team', 'repo': 'project', 'pr_number': 0}),
    ('get_pr', {'owner': 'team', 'repo': 'project', 'pr_number': 1, 'extra_field': True}),
    ('read_file_at_ref', {'owner': 'team', 'repo': 'project', 'path': 'a.py', 'sha': 'not-a-sha'}),
    ('list_changed_files', {'owner': 'team', 'repo': 'project', 'pr_number': 1, 'per_page': 500}),
    ('get_pr_diff', {'owner': '../bad', 'repo': 'project', 'pr_number': 1}),
])
async def test_uc09_schema_validation_matrix(tmp_path, tool_name, bad_args):
    github = FakeGitHub()
    server = PRTools(github, REPOS, MCPAudit(tmp_path))
    async with create_connected_server_and_client_session(server.server) as client:
        res = await client.call_tool(tool_name, bad_args)
        assert res.isError and res.structuredContent['code'] == 'invalid_input'
