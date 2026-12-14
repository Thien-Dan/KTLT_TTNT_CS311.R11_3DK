"""Generated source-discovery invariants; synthetic source is never executed."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent.conversation import SnapshotIndex
from agent.source_context import SnapshotSource, SourceTreeSearchArgs


class Client:
    def __init__(self, count, token, truncated=False):
        self.files = {f'app/f{i:02}.py': f'value = {token}\n' for i in range(count)}
        self.calls = []
        self.truncated = truncated

    def get_tree(self, owner, repo, sha):
        self.calls.append(('tree', sha))
        return {'tree': [{'path': path, 'type': 'blob'} for path in [*self.files, '.env']],
                'truncated': self.truncated}

    def get_file_content(self, owner, repo, path, sha):
        assert path != '.env'
        self.calls.append((path, sha))
        return self.files[path]


def source(client):
    return SnapshotSource(SnapshotIndex(''), 'snapshot',
                          target={'owner': 'test', 'repo': 'synthetic', 'head_sha': 'a' * 40}, client=client)


@settings(max_examples=40, deadline=None)
@given(count=st.integers(min_value=0, max_value=15),
       token=st.text(alphabet='abcdefghijk', min_size=1, max_size=15))
def test_discovery_pages_cover_pinned_files_without_reading_private_paths(count, token):
    client = Client(count, token)
    reader = source(client)
    offset, visited, hits = 0, [], []
    while True:
        result = reader.search_tree(token, offset=offset)
        assert result['revision'] == 'a' * 40
        assert not result['tree_truncated']
        assert not result['truncated']
        assert len(result['searched_files']) <= 3
        visited.extend(result['searched_files'])
        hits.extend(page['file_path'] for page in result['pages'])
        following = result['next_offset']
        if following is None:
            break
        assert following > offset
        offset = following
    assert visited == sorted(client.files)
    assert sorted(hits) == sorted(client.files)
    assert all(sha == 'a' * 40 for _, sha in client.calls)


@given(truncated=st.booleans())
def test_tree_completeness_is_never_invented(truncated):
    result = source(Client(1, 'symbol', truncated)).search_tree('symbol')
    assert result['tree_truncated'] is truncated


def test_patch_only_cannot_claim_repository_search():
    with pytest.raises(ValueError, match='commit'):
        SnapshotSource(SnapshotIndex(''), 'snapshot').search_tree('symbol')


@pytest.mark.parametrize('args', [{'query': ''}, {'query': 'x', 'offset': -1},
                                 {'query': 'x', 'unknown': True}])
def test_search_schema_rejects_invalid_requests(args):
    with pytest.raises(ValueError):
        SourceTreeSearchArgs.model_validate(args)


@given(prefix=st.sampled_from(['../', '/absolute', 'app/../']))
def test_invalid_prefix_never_reads_source(prefix):
    client = Client(1, 'symbol')
    with pytest.raises(ValueError):
        source(client).search_tree('symbol', prefix=prefix)
    assert client.calls == []


def test_capped_matches_do_not_skip_unsearched_files():
    client = Client(5, 'symbol')
    client.files['app/f00.py'] = 'symbol\n' * 20
    result = source(client).search_tree('symbol')
    assert result['truncated']
    assert result['searched_files'] == ['app/f00.py']
    assert result['next_offset'] == 1


def test_review_dispatches_discovery_tool_at_the_pinned_commit(tmp_path):
    import json

    from langgraph.checkpoint.memory import InMemorySaver

    from agent.config import AgentConfig
    from agent.state import TokenUsage
    from agent.workflow import ReActAnalyzer, ReviewWorkflow

    client = Client(1, 'symbol')
    prompts = []

    def engine(messages):
        prompts.append(messages)
        if len(prompts) == 1:
            assert 'search_source_tree' in messages[0]['content']
            return json.dumps({'action': 'search_source_tree',
                               'action_input': {'query': 'symbol', 'prefix': 'app/'}}), TokenUsage()
        assert 'app/f00.py' in messages[1]['content']
        assert 'a' * 40 in messages[1]['content']
        return '{"final_answer":{"coverage_status":"full","issues":[]}}', TokenUsage()

    config = AgentConfig(api_key='', console_log=False, max_iterations=2, log_dir=str(tmp_path / 'logs'))
    analyzer = ReActAnalyzer(config, llm_engine=engine, github_client=client)
    workflow = ReviewWorkflow(analyzer=analyzer, retriever=lambda *_: [], checkpointer=InMemorySaver())
    diff = 'diff --git a/change.py b/change.py\n--- /dev/null\n+++ b/change.py\n@@ -0,0 +1 @@\n+value = 1\n'
    result = workflow.start(diff, require_human_review=False,
                            review_source={'github_context': {'owner': 'test', 'repo': 'synthetic', 'head_sha': 'a' * 40}})
    assert result.status == 'completed'
    assert len(prompts) == 2


def test_broader_page_finds_distant_usage_with_compact_evidence():
    client = Client(15, 'other')
    client.files['app/f14.py'] = 'before = 1\nresult = needle(1)\nafter = 2\n'
    result = source(client).search_tree('needle', prefix='app/', limit=20)
    assert result['searched_files'] == sorted(client.files)
    assert result['next_offset'] is None and not result['truncated']
    assert len(result['pages']) == 1
    assert result['pages'][0]['file_path'] == 'app/f14.py'
    assert result['pages'][0]['lines'] == [{'line': 2, 'text': 'result = needle(1)'}]


def test_match_cap_continues_at_first_unsearched_file():
    reader = source(Client(20, 'needle'))
    first = reader.search_tree('needle', limit=20)
    assert first['truncated'] and first['next_offset'] == 8
    assert first['searched_files'] == [f'app/f{i:02}.py' for i in range(8)]
    assert len(first['pages']) == 8
    second = reader.search_tree('needle', offset=first['next_offset'], limit=20)
    assert second['searched_files'][0] == 'app/f08.py'


@pytest.mark.parametrize('limit', [0, 21])
def test_bad_search_limit_does_not_read_sources(limit):
    client = Client(1, 'needle')
    with pytest.raises(ValueError):
        source(client).search_tree('needle', limit=limit)
    assert client.calls == []
