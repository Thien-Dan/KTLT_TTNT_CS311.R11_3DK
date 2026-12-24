"""Human-authorized review events and commit checks, separate from model tools."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json

from agent.redaction import redact


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


async def maintainer(client, target):
    if client is None:
        raise ValueError('Cần kết nối GitHub của maintainer.')
    identity = await client.get_identity()
    login = identity['login']
    permission = await client.get_repository_permission(target['owner'], target['repo'], login)
    user = permission.get('user', {}).get('permissions', {})
    if permission.get('role_name') not in {'admin', 'maintain'} and not (user.get('admin') or user.get('maintain')):
        raise ValueError('Chỉ maintainer hoặc admin được gửi quyết định GitHub.')
    return login


def authorize_decision(decision, target, client):
    if not (decision.github_review or decision.github_check):
        return
    if not target or not decision.publish_to_github or decision.action == 'reject':
        raise ValueError('Hành động GitHub cần PR cụ thể và quyết định duyệt xuất bản rõ ràng.')
    decision.github_actor = _run_async(maintainer(client, target))


def decision_digest(target, decision):
    payload = json.dumps({'target': target, 'decision': decision}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


def review_body(decision, issues, marker):
    active = [row for row in issues if row.get('review_status') in {'accepted', 'edited'}]
    body = '\n'.join([decision.get('comment') or 'Quyết định đã được maintainer duyệt.',
                      *(f"- {row['file_path']}:{row['line_number']}: {row['description']}" for row in active)])
    return redact(body)[:60000] + '\n' + marker


async def publish_actions(client, target, decision, issues):
    if not (decision.get('github_review') or decision.get('github_check')):
        return []
    if not decision.get('publish_to_github') or decision.get('action') not in {'approve', 'edit'}:
        raise ValueError('Chưa duyệt hành động GitHub.')
    actor = await maintainer(client, target)
    if actor != decision.get('github_actor'):
        raise ValueError('Tài khoản xuất bản khác tài khoản đã duyệt.')
    owner, repo, number, head = (target[key] for key in ('owner', 'repo', 'pr_number', 'head_sha'))

    async def check_head():
        if (await client.get_pr_details(owner, repo, number))['head']['sha'] != head:
            raise ValueError('PR head đã đổi; cần review mới trước khi xuất bản.')

    digest = decision_digest(target, decision)
    results = []
    event = decision.get('github_review')
    if event:
        marker = f'<!-- code-review-action:{digest}:review -->'
        reviews = await client.list_reviews(owner, repo, number)
        prior = next((row for row in reviews if marker in (row.get('body') or '')
                      and row.get('user', {}).get('login') == actor and row.get('commit_id') == head), None)
        if prior is None:
            await check_head()
            prior = await client.submit_review(owner, repo, number, event, review_body(decision, issues, marker),
                                               commit_id=head, human_approved=True)
        results.append(dict(prior, kind='review'))
    conclusion = decision.get('github_check')
    if conclusion:
        description = f'Human-approved review {digest}'
        statuses = await client.list_commit_statuses(owner, repo, head)
        prior = next((row for row in statuses if row.get('context') == 'code-review-agent'
                      and row.get('state') == conclusion and row.get('description') == description
                      and row.get('creator', {}).get('login') == actor), None)
        if prior is None:
            await check_head()
            prior = await client.set_check_status(owner, repo, head, conclusion, description, human_approved=True)
        results.append(dict(prior, kind='check'))
    return results
