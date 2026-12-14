"""Code-backed findings survive every gate; conventions still need retrieved rules."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.config import AgentConfig
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_output import AnalysisFailure, parse_review_output
from agent.state import ReviewIssue, TokenUsage
from agent.workflow import ReActAnalyzer, ReviewWorkflow
from rag.citations import validate_issue_citations

DIFF = ('diff --git a/sample.py b/sample.py\n--- a/sample.py\n+++ b/sample.py\n'
        '@@ -1 +1 @@\n-return total\n+return total / count\n')


def candidate(category='logic', **changes):
    return dict(confidence=0.8, file_path='sample.py', line_number=1, side='NEW', category=category,
                severity='warning', description='Thiếu xử lý count bằng 0.',
                suggested_fix='Kiểm tra count trước khi chia.', citations=[],
                anchor_excerpt='return total / count', **changes)


def engine(issues):
    return lambda _: (json.dumps({'final_answer': {'coverage_status': 'full', 'issues': issues}}), TokenUsage())


def config(tmp_path):
    return AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path / 'traces'))


@pytest.mark.parametrize('category', ['logic', 'security', 'performance', 'test', 'other'])
def test_uncited_code_finding_survives_analysis_and_human_approval(tmp_path, category):
    published = []
    workflow = ReviewWorkflow(config=config(tmp_path), llm_engine=engine([candidate(category)]),
        retriever=lambda *_: [], checkpointer=InMemorySaver(),
        publisher=lambda _target, issues: published.extend(issues) or [])
    pending = workflow.start(DIFF, github_pr={'owner': 'team', 'repo': 'demo', 'pr_number': 1})
    assert pending.status == 'awaiting_review'
    assert not published and len(pending.issues) == 1
    issue = pending.issues[0]
    assert issue['citations'] == [] and issue['evidence_status'] == 'code_anchored'
    assert issue['code_evidence'][0]['excerpt'] == 'return total / count'
    result = workflow.resume(pending.thread_id, {'action': 'approve', 'publish_to_github': True})
    assert result.status == 'completed' and len(published) == 1
    assert published[0]['finding_id'] == issue['finding_id']


@pytest.mark.parametrize('category', ['convention', 'general', 'unknown'])
def test_uncited_convention_or_unknown_category_still_leaves_review_incomplete(tmp_path, category):
    workflow = ReviewWorkflow(config=config(tmp_path), llm_engine=engine([candidate(category)]),
        retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(DIFF, require_human_review=False)
    assert result.status == ('incomplete' if category == 'convention' else 'failed') and result.issues == []


@pytest.mark.parametrize('citation', ['UNKNOWN:RULE', {
    'rule_id': 'CWE-89', 'url': 'https://cwe.mitre.org/data/definitions/1.html',
    'standard': 'MITRE CWE', 'title': 'Forged', 'excerpt': 'Invented evidence',
}])
def test_invalid_citation_cannot_turn_into_uncited_code_finding(tmp_path, citation):
    forged = {**candidate('security'), 'citations': [citation]}
    workflow = ReviewWorkflow(config=config(tmp_path), llm_engine=engine([candidate(), forged]),
        retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(DIFF, require_human_review=False)
    assert result.status == 'incomplete' and len(result.issues) == 1
    assert result.issues[0]['category'] == 'logic' and result.issues[0]['citations'] == []


@pytest.mark.parametrize(('path', 'line', 'side'), [
    ('outside.py', 1, 'NEW'), ('sample.py', 99, 'NEW'), ('sample.py', 99, 'OLD'),
])
def test_claimed_code_evidence_cannot_bypass_snapshot_validation(path, line, side):
    issue = ReviewIssue(confidence=0.8, file_path=path, line_number=line, side=side, category='logic',
        description='Giả mạo vị trí.', finding_id='forged', evidence_status='code_anchored',
        code_evidence=[{'file_path': path, 'line_number': line, 'side': side, 'excerpt': 'forged'}])
    assert validate_issue_citations([issue], [], code_diffs={'sample.py': DIFF}) == []
    assert validate_issue_citations([issue], []) == []


def test_human_cannot_move_uncited_finding_outside_diff_or_make_it_an_uncited_convention(tmp_path):
    workflow = ReviewWorkflow(config=config(tmp_path), llm_engine=engine([candidate()]),
        retriever=lambda *_: [], checkpointer=InMemorySaver())
    pending = workflow.start(DIFF)
    for changes in ({'file_path': 'outside.py'}, {'line_number': 99}, {'category': 'convention'}):
        with pytest.raises(ValueError):
            workflow.resume(pending.thread_id, {'action': 'edit', 'issues': [{**pending.issues[0], **changes}]})
        assert workflow.is_awaiting_review(pending.thread_id)
    result = workflow.resume(pending.thread_id, {'action': 'edit', 'updates': [
        {'index': 0, 'suggested_fix': 'Trả None khi count bằng 0.'}]})
    assert result.status == 'completed' and result.issues[0]['suggested_fix'] == 'Trả None khi count bằng 0.'


def test_uncited_specialist_finding_survives_orchestration_and_deduplication(tmp_path):
    orchestrator = MultiAgentOrchestrator(config=config(tmp_path), db_path=str(tmp_path / 'cache.db'),
        llm_engines={'perf': engine([candidate()]), 'security': engine([]), 'style': engine([]), 'test': engine([])})
    workflow = ReviewWorkflow(analyzer=orchestrator.analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(DIFF, require_human_review=False)
    assert result.status == 'completed' and len(result.issues) == 1
    assert result.issues[0]['supporting_roles'] == ['perf']
    assert result.issues[0]['citations'] == []


def test_legacy_full_workflows_keep_uncited_code_findings_after_aggregation(tmp_path):
    orchestrator = MultiAgentOrchestrator(config=config(tmp_path), db_path=str(tmp_path / 'cache.db'),
        llm_engines={'perf': engine([candidate()]), 'security': engine([]), 'style': engine([]), 'test': engine([])})
    result = orchestrator.run_multi_review('legacy', DIFF)
    assert result['status'] == 'completed' and len(result['merged_issues']) == 1
    assert result['merged_issues'][0]['citations'] == []
    assert result['merged_issues'][0]['code_evidence'][0]['file_path'] == 'sample.py'


def test_uncited_output_does_not_escape_specialist_domain(tmp_path):
    from agent.specialists import SecuritySpecialist

    specialist = SecuritySpecialist(config=config(tmp_path), llm_engine=engine([candidate()]),
                                    memory_db_path=str(tmp_path / 'memory.db'))
    result = specialist({'thread_id': 'scope', 'diff': DIFF, 'files': [{'file_path': 'sample.py'}],
                         'knowledge': [], 'task_description': 'Review'})
    assert not result.complete and result.unsupported_count == 1 and not result.issues


def test_out_of_scope_schema_is_repaired_with_specific_feedback(tmp_path):
    prompts = []

    def model(messages):
        prompts.append(messages)
        notes = [{'role': 'security', 'note': 'Kiểm tra quyền.'}] if len(prompts) == 1 else ['security: Kiểm tra quyền.']
        return json.dumps({'final_answer': {'coverage_status': 'full', 'issues': [], 'out_of_scope': notes}}), TokenUsage()

    analyzer = ReActAnalyzer(config=config(tmp_path), llm_engine=model)
    result = analyzer({'thread_id': 'repair', 'diff': DIFF, 'files': [{'file_path': 'sample.py'}],
                       'knowledge': [], 'task_description': 'Review'})
    assert result.complete and result.out_of_scope == ['security: Kiểm tra quyền.']
    assert len(prompts) == 2
    assert 'out_of_scope must be an array of strings' in prompts[0][0]['content']
    assert 'out_of_scope phải là mảng chuỗi' in prompts[1][-1]['content']


def test_out_of_scope_error_never_echoes_model_values():
    with pytest.raises(AnalysisFailure) as error:
        parse_review_output(json.dumps({'coverage_status': 'full', 'issues': [],
                                      'out_of_scope': [{'token': 'secret-value'}]}))
    assert 'out_of_scope phải là mảng chuỗi' in str(error.value)
    assert 'secret-value' not in str(error.value)
