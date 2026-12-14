"""Schema migration and human-authorized GitHub effects; no external API calls."""

import asyncio
import json
from functools import partial

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from agent.approval import preserve_rejections
from agent.config import AgentConfig
from agent.review_output import AnalysisFailure, parse_review_output
from agent.severity import severity_rank
from agent.state import ReviewIssue
from agent.workflow import AnalysisResult, HumanDecision, ReviewWorkflow
from github_integration.actions import authorize_decision
from github_integration.offline_mock import OfflineMockClient
from github_integration.tools import publish_accepted_issues
from skills.review_skills import load_review_skills

PATCH = 'diff --git a/a.py b/a.py\n--- /dev/null\n+++ b/a.py\n@@ -0,0 +1 @@\n+x = 1\n'
TARGET = {'owner': 'team', 'repo': 'project', 'pr_number': 3, 'head_sha': 'mocksha123456789'}


def finding(**changes):
    return {'file_path': 'a.py', 'line_number': 1, 'severity': 'minor', 'confidence': 0.8,
            'category': 'logic', 'description': 'Cần kiểm tra giá trị.', 'suggested_fix': 'Xác minh hợp đồng.',
            'citations': [], **changes}


@pytest.mark.parametrize('confidence', [-0.1, 1.1, float('nan'), float('inf'), True])
def test_invalid_confidence_never_becomes_a_finding(confidence):
    with pytest.raises(ValidationError):
        ReviewIssue.model_validate(finding(confidence=confidence))


def test_model_output_requires_confidence_but_legacy_history_does_not_invent_it():
    item = finding()
    del item['confidence']
    assert ReviewIssue.model_validate(item).confidence is None
    with pytest.raises(AnalysisFailure):
        parse_review_output(json.dumps({'coverage_status': 'full', 'issues': [item]}))


def test_all_severities_survive_and_legacy_aliases_migrate():
    for index, level in enumerate(('critical', 'major', 'minor', 'nit')):
        result = ReviewIssue.model_validate(finding(severity=level))
        assert result.severity == level and severity_rank(level) == index
    assert ReviewIssue.model_validate(finding(severity='warning')).severity == 'major'
    assert ReviewIssue.model_validate(finding(severity='info')).severity == 'minor'


def workflow(tmp_path, client):
    return ReviewWorkflow(analyzer=lambda _: AnalysisResult(issues=[ReviewIssue.model_validate(finding())]),
        retriever=lambda *_: [], config=AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path / 'logs')),
        checkpointer=InMemorySaver(), github_client=client, publisher=partial(publish_accepted_issues, client=client))


@pytest.mark.parametrize('event', ['REQUEST_CHANGES', 'APPROVE', 'COMMENT'])
def test_event_and_check_wait_for_human_and_publish_once(tmp_path, event):
    client = OfflineMockClient()
    graph = workflow(tmp_path, client)
    pending = graph.start(PATCH, github_pr=TARGET)
    assert pending.status == 'awaiting_review'
    assert not client.posted_comments and not client.submitted_reviews and not client.commit_statuses
    decision = HumanDecision(action='approve', publish_to_github=True, github_review=event, github_check='failure')
    result = graph.resume(pending.thread_id, decision)
    assert result.status == 'completed'
    saved = graph.graph.get_state(graph._config(pending.thread_id)).values
    assert saved['human_decision']['github_actor'] == 'maintainer'
    assert client.submitted_reviews[0]['event'] == event
    assert client.submitted_reviews[0]['commit_id'] == TARGET['head_sha']
    publish_accepted_issues(TARGET, result.issues, client, decision=saved['human_decision'])
    assert len(client.posted_comments) == len(client.submitted_reviews) == len(client.commit_statuses) == 1


def test_read_only_user_cannot_submit_a_github_decision(tmp_path):
    class Reader(OfflineMockClient):
        async def get_repository_permission(self, *args):
            return {'role_name': 'read'}
    client = Reader()
    graph = workflow(tmp_path, client)
    pending = graph.start(PATCH, github_pr=TARGET)
    with pytest.raises(ValueError, match='maintainer'):
        graph.resume(pending.thread_id, HumanDecision(action='approve', publish_to_github=True, github_review='REQUEST_CHANGES'))
    assert not client.posted_comments and not client.submitted_reviews


def test_rejected_or_unpublished_decision_cannot_authorize_actions():
    for decision in (HumanDecision(action='reject', publish_to_github=True, github_check='failure'),
                     HumanDecision(action='approve', github_review='APPROVE')):
        with pytest.raises(ValueError):
            authorize_decision(decision, TARGET, OfflineMockClient())


def test_client_cannot_auto_approve_without_explicit_human_proof():
    with pytest.raises(ValueError):
        asyncio.run(OfflineMockClient().submit_review('team', 'repo', 1, 'APPROVE'))


def test_rejection_survives_category_change_and_shifted_identical_code():
    old = finding(code_evidence=[{'excerpt': 'x = calculate()'}])
    candidates = [finding(category='security'), finding(line_number=20, category='performance',
        code_evidence=[{'excerpt': 'x=calculate()'}]), finding(line_number=30, code_evidence=[{'excerpt': 'other()'}])]
    result = preserve_rejections({'rejected_findings': [old]}, candidates)
    assert result[0]['review_status'] == result[1]['review_status'] == 'dismissed'
    assert 'review_status' not in result[2]


def test_skills_have_complete_contracts_and_are_in_the_runtime_prompt():
    from agent.review_context import ReviewPrompt
    prompt = ReviewPrompt().get_system_prompt('')
    skills = load_review_skills()
    assert len(skills) >= 2
    for name, text in skills:
        assert name in prompt and text in prompt
        for heading in ('Khi dùng', 'Đầu vào', 'Đầu ra', 'Các bước', 'Ràng buộc', 'Ví dụ', 'Final check'):
            assert heading in text


def test_http_review_and_status_contracts_are_pinned_and_require_human_proof(monkeypatch):
    from github_integration.github_client import GitHubMCPClient
    requests = []
    def handler(request):
        requests.append(request)
        if request.method == 'POST':
            return httpx.Response(201, json={'id': 1, **json.loads(request.content)})
        if request.url.path.endswith('/permission'):
            return httpx.Response(200, json={'role_name': 'maintain'})
        return httpx.Response(200, json=[])
    original = httpx.AsyncClient
    monkeypatch.setattr('github_integration.github_client.httpx.AsyncClient',
        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    async def exercise():
        client = GitHubMCPClient(token='synthetic-token')
        with pytest.raises(ValueError):
            await client.submit_review('team', 'repo', 3, 'APPROVE')
        with pytest.raises(ValueError):
            await client.set_check_status('team', 'repo', 'a' * 40, 'failure', 'test')
        assert not requests
        assert (await client.get_repository_permission('team', 'repo', 'maintainer'))['role_name'] == 'maintain'
        assert await client.list_reviews('team', 'repo', 3) == []
        assert await client.list_commit_statuses('team', 'repo', 'a' * 40) == []
        review = await client.submit_review('team', 'repo', 3, 'REQUEST_CHANGES', 'Human decision',
            commit_id='a' * 40, human_approved=True)
        status = await client.set_check_status('team', 'repo', 'a' * 40, 'failure', 'Human decision', human_approved=True)
        assert review['commit_id'] == 'a' * 40 and review['event'] == 'REQUEST_CHANGES'
        assert status['context'] == 'code-review-agent' and status['state'] == 'failure'
    asyncio.run(exercise())


def test_changed_head_blocks_both_comments_and_review_events(tmp_path):
    client = OfflineMockClient()
    graph = workflow(tmp_path, client)
    pending = graph.start(PATCH, github_pr=TARGET)
    async def moved(*args):
        return {'head': {'sha': 'changed'}}
    client.get_pr_details = moved
    with pytest.raises(ValueError, match='head'):
        graph.resume(pending.thread_id, HumanDecision(action='approve', publish_to_github=True, github_review='REQUEST_CHANGES'))
    assert not client.posted_comments and not client.submitted_reviews and not client.commit_statuses


def test_head_change_between_inline_comments_stops_the_batch():
    class Moving(OfflineMockClient):
        calls = 0
        async def get_pr_details(self, *args):
            self.calls += 1
            return {'head': {'sha': TARGET['head_sha'] if self.calls <= 2 else 'changed'}}
    client = Moving()
    issues = [finding(line_number=line, review_status='accepted') for line in (1, 2)]
    with pytest.raises(ValueError, match='head'):
        publish_accepted_issues(TARGET, issues, client)
    assert len(client.posted_comments) == 1


def test_edited_severity_or_suggestion_is_not_replaced_by_a_stale_comment():
    client = OfflineMockClient()
    item = finding(review_status='accepted', suggestion='x = 2', suggestion_status='verified')
    publish_accepted_issues(TARGET, [item], client)
    edited = dict(item, severity='major', suggestion='x = 3', review_status='edited')
    result = publish_accepted_issues(TARGET, [edited], client)
    assert len(client.posted_comments) == 2
    assert 'x = 3' in result[0]['body'] and 'Lỗi lớn' in result[0]['body']
    publish_accepted_issues(TARGET, [edited], client)
    assert len(client.posted_comments) == 2


@pytest.mark.parametrize('forged', [{'path': 'wrong.py'}, {'line': 99}, {'body': 'marker-only'}])
def test_comment_marker_alone_cannot_spoof_a_matching_published_finding(forged):
    client = OfflineMockClient()
    item = finding(review_status='accepted')
    publish_accepted_issues(TARGET, [item], client)
    if forged.get('body') == 'marker-only':
        forged = {'body': client.posted_comments[0]['body'].rsplit('\n\n', 1)[-1]}
    client.posted_comments[0].update(forged)
    publish_accepted_issues(TARGET, [item], client)
    assert len(client.posted_comments) == 2
