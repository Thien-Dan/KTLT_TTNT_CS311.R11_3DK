"""Regression checks for shared, pinned review searches. Synthetic source is data only."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent.config import AgentConfig
from agent.conversation import SnapshotIndex
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_units import unit_id
from agent.review_work import verification_work
from agent.source_context import SnapshotSource
from agent.specialist_cache import SpecialistCache
from agent.specialists import SecuritySpecialist
from agent.state import TokenUsage
from agent.workflow import ReActAnalyzer

PATCH = 'diff --git a/view.py b/view.py\n--- /dev/null\n+++ b/view.py\n@@ -0,0 +1 @@\n+value = 1\n'
TARGET = {'owner': 'o', 'repo': 'r', 'head_sha': 'a' * 40}


class Client:
    def __init__(self, count=0, truncated=False):
        self.files = {f'src/f{i:03}.py': 'other' for i in range(count)}
        self.calls = []
        self.truncated = truncated

    def get_tree(self, owner, repo, sha):
        return {'tree': [{'type': 'blob', 'path': p} for p in [*self.files, '.env']], 'truncated': self.truncated}

    def get_file_content(self, owner, repo, path, sha):
        self.calls.append(path)
        return self.files[path]


def reader(client, cache=None, thread='one', target=TARGET):
    return SnapshotSource(SnapshotIndex(''), 'snapshot', client=client, progress_cache=cache,
                          thread_id=thread, target=target)


def test_narrow_search_reuses_only_complete_results():
    client = Client(25)
    client.files['src/f000.py'] = 'needle(1)'
    client.files['src/f024.py'] = 'needle(2)'
    source = reader(client)
    first = source.review_search('needle', limit=20, goal='example')
    assert not first['search_complete']
    assert source.review_search('needle', goal='example')['replayed']
    assert 'replayed' not in source.review_search('needle(2)', limit=1)
    assert source.review_search('needle', limit=20)['search_complete']
    reads = len(client.calls)
    hits = source.review_search('needle(2)', prefix='src/f02')
    assert hits['replayed'] and hits['search_complete'] and len(client.calls) == reads
    assert [page['file_path'] for page in hits['pages']] == ['src/f024.py']


def test_resume_after_five_pages_keeps_evidence_and_isolates_snapshots(tmp_path):
    client = Client(121)
    client.files['src/f002.py'] = 'needle(2)'
    client.files['src/f114.py'] = 'needle(114)'
    cache = SpecialistCache(tmp_path / 'cache.db')
    source = reader(client, cache)
    for offset in range(0, 100, 20):
        page = source.review_search('needle', offset=offset, limit=20)
        assert not page['search_complete'] and page['next_offset'] == offset + 20
    restored = reader(client, cache)
    page = restored.review_search('NEEDLE', limit=20)
    assert page['offset'] == 100 and page['next_offset'] == 120
    assert {p['file_path'] for p in page['pages']} == {'src/f002.py', 'src/f114.py'}
    assert restored.review_search('needle', offset=400)['search_complete']
    assert reader(client, cache).review_search('needle')['replayed']
    assert len(client.calls) == 121
    assert reader(client, cache, 'two').review_search('needle')['offset'] == 0
    assert reader(client, cache, target=dict(TARGET, head_sha='b' * 40)).review_search('needle')['offset'] == 0
    assert restored.review_search('needle', prefix='src/')['offset'] == 0
    assert restored.review_search('different')['offset'] == 0
    cache.delete_thread('one')
    assert reader(client, cache).review_search('needle')['offset'] == 0


@settings(max_examples=20, deadline=None)
@given(count=st.integers(1, 55), limit=st.integers(1, 20))
def test_stale_offsets_never_skip_or_repeat_files(count, limit):
    client = Client(count)
    source = reader(client)
    seen = []
    for _ in range(count):
        page = source.review_search('needle', offset=0, limit=limit)
        seen.extend(page['searched_files'])
        if page['search_complete']:
            break
    assert seen == sorted(client.files)
    assert page['next_offset'] is None


def test_parallel_reviewers_advance_distinct_pages():
    source = reader(Client(12))
    with ThreadPoolExecutor(max_workers=4) as pool:
        pages = list(pool.map(lambda _: source.review_search('needle'), range(4)))
    assert sorted(p['offset'] for p in pages) == [0, 3, 6, 9]
    assert len({f for p in pages for f in p['searched_files']}) == 12
    assert sum(p['search_complete'] for p in pages) == 1


@pytest.mark.parametrize('truncated', [True, False])
def test_exhausted_search_cannot_hide_tree_or_match_loss(truncated):
    source = reader(Client(12, truncated))
    query = 'needle' if truncated else 'other'
    page = source.review_search(query, limit=20)
    while page['next_offset'] is not None:
        page = source.review_search(query, limit=20)
    assert not page['search_complete']
    assert page['tree_truncated'] or page['matches_omitted']
    assert not source.review_search(query)['search_complete']


def test_priority_keeps_ordinary_listing_stable():
    client = Client()
    client.files = dict.fromkeys(['a.md', 'a.py', 'z/a.py', 'z/b.py'], 'value')
    source = reader(client)
    source.index.blocks['z/b.py'] = ['+value']
    assert source.list_files()['files'] == sorted(client.files)
    assert source.review_search('value', limit=4)['searched_files'] == ['z/b.py', 'z/a.py', 'a.py', 'a.md']


@pytest.mark.parametrize('module', ['.deps', 'app.deps'])
def test_pinned_definition_follows_alias_without_execution(module):
    client = Client()
    client.files = {'app/view.py': f'from {module} import authorize as guard',
                    'app/deps.py': 'raise RuntimeError()\nasync def authorize():\n    return 1'}
    source = reader(client)
    page = source.lookup_definition('app/view.py', 'guard')
    assert page['file_path'] == 'app/deps.py' and page['start_line'] == 2
    assert page['revision'] == 'a' * 40
    with pytest.raises(ValueError):
        source.lookup_definition('app/view.py', 'missing')
    with pytest.raises(ValueError):
        source.lookup_definition('.env', 'guard')


def test_static_reexports_stop_at_ambiguous_cycles_and_report_truncation():
    client = Client()
    client.files = {'a.py': 'from b import check as guard', 'b.py': 'from c import check',
                    'c.py': 'from d import check', 'd.py': '@decorator\ndef check():\n' + '    pass\n' * 110}
    page = reader(client).lookup_definition('a.py', 'guard')
    assert page['file_path'] == 'd.py' and page['start_line'] == 1
    assert not page['definition_complete'] and page['definition_end'] == 112
    for value in ('from a import guard as check', 'def check(): pass\ndef check(): pass'):
        client.files['c.py'] = value
        with pytest.raises(ValueError):
            reader(client).lookup_definition('a.py', 'guard')


@pytest.mark.parametrize('goal', ['all', 'absence', 'example'])
def test_cited_definition_only_settles_matching_example(tmp_path, goal):
    client = Client(24)
    client.files.update({'caller.py': 'from dep import guard', 'dep.py': 'def guard():\n    return True'})
    page = reader(client).lookup_definition('caller.py', 'guard')
    final = json.loads(answer('rejected')[0])
    final['final_answer']['verification']['evidence_ids'] = [page['citation_id']]
    replies = iter([{'action': 'search_source_tree', 'action_input': {'query': 'guard', 'goal': goal, 'limit': 1}},
                    {'action': 'lookup_definition', 'action_input': {'symbol': 'guard', 'file_path': 'caller.py'}}, final])
    cfg = AgentConfig(api_key='', max_iterations=3, log_dir=str(tmp_path))
    work = verification_work([{'reviewer': 'perf', 'question': 'Check guard'}], unit_id(PATCH), TARGET_ROLES)
    analyzer = ReActAnalyzer(cfg, llm_engine=lambda _: (json.dumps(next(replies)), TokenUsage()), github_client=client)
    result = analyzer(dict(state(), _review_work=work))
    assert result.complete == (goal == 'example')
    assert bool(result.open_searches) == (goal != 'example')


def test_equivalent_handoffs_merge_evidence_but_keep_distinct_targets():
    first = {'reviewer': 'perf', 'question': 'NEW L1: Verify consumer?', 'evidence_ids': ['one']}
    work = verification_work([first, dict(first, question='NEW L1: Verify consumer', evidence_ids=['two']),
                              dict(first, question='NEW L2: Verify consumer?'), dict(first, reviewer='test')], 'unit', TARGET_ROLES)
    assert len(work) == 3
    assert work[0]['evidence_ids'] == ['one', 'two']
    assert work[0]['task_id'] == verification_work([first], 'unit', TARGET_ROLES)[0]['task_id']


TARGET_ROLES = ['security', 'perf', 'style', 'test']


def state():
    return {'thread_id': 'demo', 'diff': PATCH, 'files': [{'file_path': 'view.py'}],
            'task_description': 'Review', 'review_source': {'github_context': TARGET}}


def search():
    return json.dumps({'action': 'search_source_tree', 'action_input': {'query': 'needle', 'limit': 20}}), TokenUsage()


def answer(outcome):
    result = {'coverage_status': 'full', 'issues': [], 'checked_scope': ['perf'],
              'verification': {'outcome': outcome, 'reason': 'Checked', 'evidence_ids': ['diff:' + unit_id(PATCH)]}}
    if outcome == 'confirmed':
        result['issues'] = [{'file_path': 'view.py', 'side': 'NEW', 'line_number': 1, 'anchor_excerpt': 'value = 1',
                             'category': 'logic', 'severity': 'major', 'confidence': 0.8, 'description': 'Sai giá trị.',
                             'suggested_fix': 'Sửa giá trị.', 'citations': []}]
    return json.dumps({'final_answer': result}), TokenUsage()


@pytest.mark.parametrize('outcome', ['confirmed', 'rejected'])
def test_partial_search_blocks_negative_but_keeps_supported_finding(tmp_path, outcome):
    calls = iter([search(), answer(outcome)])
    cfg = AgentConfig(api_key='', log_dir=str(tmp_path), max_iterations=2, console_log=False)
    analyzer = ReActAnalyzer(cfg, llm_engine=lambda _: next(calls), github_client=Client(21))
    work = verification_work([{'reviewer': 'perf', 'question': 'Check'}], unit_id(PATCH), TARGET_ROLES)
    result = analyzer(dict(state(), _review_work=work))
    assert result.complete == (outcome == 'confirmed')
    assert result.work_decisions[0].outcome == ('confirmed' if result.complete else 'unresolved')
    assert result.open_searches[0]['next_offset'] == 20


def test_pending_work_resumes_in_next_round_without_duplicate_search(tmp_path):
    client = Client(31)
    calls = []

    def perf(messages):
        calls.append(messages[1]['content'])
        return search() if len(calls) % 2 else answer('rejected')

    cfg = AgentConfig(api_key='', log_dir=str(tmp_path), max_iterations=2, console_log=False)
    orch = MultiAgentOrchestrator(cfg, db_path=str(tmp_path / 'cache.db'), llm_engines={'perf': perf}, github_client=client)
    result = orch.analyze(dict(state(), review_pass='deep', _planned_questions=[{'reviewer': 'perf', 'question': 'Verify'}],
                               _previous_unit_cost={'roles': {'scan': {'checked_scope': TARGET_ROLES}}}))
    assert result.complete and len(calls) == 4
    assert 'next_offset' in calls[2] and len(client.calls) == len(set(client.calls)) == 31
    assert result.role_coverage['perf']['work'][0]['status'] == 'rejected'


def test_cross_role_convention_is_context_only_and_path_scoped(tmp_path):
    def check(path):
        calls = []

        def model(messages):
            calls.append(messages[1]['content'])
            if len(calls) == 1:
                return json.dumps({'action': 'knowledge_retriever', 'action_input': {
                    'query': 'audit log_admin_action CONV-019', 'top_k': 1}}), TokenUsage()
            return '{"final_answer":{"coverage_status":"full","issues":[]}}', TokenUsage()

        cfg = AgentConfig(api_key='', log_dir=str(tmp_path), max_iterations=2, console_log=False)
        security = SecuritySpecialist(cfg, llm_engine=model, memory_db_path=str(tmp_path / 'mem.db'))
        result = security(dict(state(), files=[{'file_path': path}], diff=PATCH.replace('view.py', path)))
        assert not any(r['rule_id'] == 'CONV-019' for r in result.knowledge)
        return calls[-1]

    relevant = check('app/services/view.py')
    assert 'CONV-019' in relevant and '"context_only":true' in relevant and 'log_admin_action' in relevant
    assert '"rule_id":"CONV-019"' not in check('scripts/view.py')
