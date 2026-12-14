"""Exercise the TSX quality path with a pinned source and short citations."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.config import AgentConfig
from agent.multi_graph import MultiAgentOrchestrator
from agent.state import TokenUsage
from agent.workflow import ReviewWorkflow

PATH = 'ui/Menu.tsx'
HEAD = 'a' * 40
RULE = 'TS:noUnusedLocals'
DIFF = f"""diff --git a/{PATH} b/{PATH}
--- a/{PATH}
+++ b/{PATH}
@@ -3,2 +3,1 @@
-const oldItem = {{ icon: ImportIcon }};
 export const items = [];
"""


def response(issues=()):
    return json.dumps({'final_answer': {'complete': True, 'issues': list(issues)}}), TokenUsage(prompt_tokens=10)


def finding(citations):
    return {'category': 'other', 'confidence': 0.8, 'file_path': PATH, 'line_number': 3, 'side': 'OLD', 'severity': 'minor',
            'description': 'Xóa tham chiếu cuối khiến ImportIcon không còn được dùng.',
            'suggested_fix': 'Gỡ ImportIcon sau khi kiểm tra không còn tham chiếu.', 'citations': citations}


@pytest.mark.parametrize('extra_citations', [None, [{'file_path': PATH, 'line_number': 1}], ['UNKNOWN:RULE']])
def test_tsx_style_preserves_verified_finding_and_reports_missing_evidence(tmp_path, extra_citations):
    calls = []

    class GitHub:
        def get_file_content(self, owner, repo, path, ref):
            assert (owner, repo, path, ref) == ('demo', 'review', PATH, HEAD)
            return 'import { ImportIcon } from "./icons";\n\nexport const items = [];\n'

    def style(messages):
        calls.append(messages)
        if len(calls) == 1:
            assert '"file_paths": {"items":' in messages[0]['content']
            assert '"type": "array"' in messages[0]['content']
            return json.dumps({'action': 'search_source',
                               'action_input': {'query': 'ImportIcon', 'file_paths': [PATH]}}), TokenUsage(prompt_tokens=10)
        assert 'import { ImportIcon }' in messages[-1]['content']
        if len(calls) == 2:
            return json.dumps({'action': 'knowledge_retriever', 'action_input': {
                'query': 'TypeScript unused local import binding declaration', 'top_k': 3}}), TokenUsage(prompt_tokens=10)
        assert RULE in messages[-1]['content']
        issues = [finding([RULE])]
        if extra_citations:
            issues.append(finding(extra_citations))
        return response(issues)

    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'logs'))
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path/'review.db'), github_client=GitHub(),
                                  llm_engines={'style': style, 'security': lambda _: response(),
                                               'perf': lambda _: response(), 'test': lambda _: response()})
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=orch.retriever, checkpointer=InMemorySaver())
    result = workflow.start(DIFF, require_human_review=False,
        review_source={'github_context': {'owner': 'demo', 'repo': 'review', 'head_sha': HEAD}})
    roles = result.file_coverage[PATH]['units'][0]['roles']
    assert len(calls) == 3
    assert roles['style']['execution_status'] == 'completed'
    assert roles['style']['coverage_status'] == ('partial' if extra_citations else 'full')
    assert result.status == ('incomplete' if extra_citations else 'completed')
    assert len(result.issues) == 1 and result.issues[0]['side'] == 'OLD'
    assert result.issues[0]['citations'][0]['url'] == 'https://www.typescriptlang.org/tsconfig/#noUnusedLocals'
