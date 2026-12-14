"""Reproduce thought-only finals and retain safe failures instead of approving parse errors."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.config import AgentConfig
from agent.finding_evidence import anchor_finding
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_output import AnalysisFailure, OutputIssue, parse_review_output
from agent.state import TokenUsage
from agent.workflow import ReActAnalyzer, ReviewWorkflow

DIFF = 'diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old = 1\n+new = 2\n'
VALID = {"complete": True, "issues": []}


@pytest.mark.parametrize("value", [json.dumps(VALID), '```json\n' + json.dumps(VALID) + '\n```\nSummary'])
def test_raw_and_fenced_review_objects_have_the_same_strict_contract(value):
    assert parse_review_output(value).complete


@pytest.mark.parametrize("coverage", [
    {"coverage_status": "partial"},
    {"coverage_status": "partial", "complete": True},
    {"coverage_status": "full", "complete": False},
    {"coverage_status": "full", "missing_context": ["Cần đọc caller."]},
])
def test_coverage_is_conservative_without_discarding_valid_issues(coverage):
    item = {'category': 'other', 'confidence': 0.8, "file_path": "x.py", "line_number": 1, "severity": 'major', "description": "Sai giá trị",
            "suggested_fix": "Sửa giá trị", "citations": [], "anchor_excerpt": "new = 2"}
    result = parse_review_output(json.dumps({**coverage, "issues": [item]}))
    assert result.coverage_status == "partial" and not result.complete
    assert len(result.issues) == 1


def test_numbered_excerpt_resolves_wrong_line_and_marks_assumption(tmp_path):
    from tools.rag_tools import KnowledgeRetrieverTool

    rule = KnowledgeRetrieverTool().lookup('TEST:boundary')
    candidate = {'confidence': 0.8, "file_path": "x.py", "line_number": 2, "severity": "critical",
                 "category": "logic", "description": "Sai giá trị ở biên.", "suggested_fix": "Xét lại giá trị biên.",
                 "citations": [rule["rule_id"]], "anchor_excerpt": "new = 2", "assumptions": ["Cần xác nhận đầu vào."]}
    def llm(messages):
        assert "-1|old = 1" in messages[-1]["content"] and "+1|new = 2" in messages[-1]["content"]
        return json.dumps({"final_answer": {"coverage_status": "full", "issues": [candidate]}}), TokenUsage()

    workflow = ReviewWorkflow(config=config(tmp_path), llm_engine=llm, checkpointer=InMemorySaver(),
                              retriever=lambda *_: [rule])
    result = workflow.start(DIFF, require_human_review=False)
    assert len(result.issues) == 1
    issue = result.issues[0]
    assert issue["line_number"] == 1 and issue["code_evidence"][0]["excerpt"] == "new = 2"
    assert issue["severity"] == 'major' and issue["evidence_status"] == "conditional"


@pytest.mark.parametrize(("excerpt", "number"), [("", 2), ("value = 1", 2)])
def test_anchor_cannot_guess_between_equivalent_lines_or_publish_a_blank(excerpt, number):
    patch = "diff --git a/x.py b/x.py\n--- /dev/null\n+++ b/x.py\n@@ -0,0 +1,3 @@\n+value = 1\n+\n+value = 1\n"
    issue = OutputIssue(category='other', confidence=0.8, file_path="x.py", line_number=number, severity="critical", description="Sai giá trị.",
                        suggested_fix="Sửa phép gán.", citations=[], anchor_excerpt=excerpt)
    anchored, reason = anchor_finding(issue, patch, "x.py")
    assert anchored is None and reason


def test_critical_on_moved_code_requires_new_causal_anchor_from_full_file():
    first = ("diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n"
             "@@ -5 +5 @@\n-return cache[key]\n+return lookup(cache, key)\n")
    second = ("diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n"
              "@@ -24,0 +25 @@\n+    return cache[key]\n")
    issue = OutputIssue(category='other', confidence=0.8, file_path="x.py", line_number=25, severity="critical",
                        description="Lấy giá trị không tồn tại.", suggested_fix="Kiểm tra khóa.",
                        citations=[], anchor_excerpt="return cache[key]")
    anchored, reason = anchor_finding(issue, second, "x.py", file_diff=first + second)
    assert anchored is None and "đã có trước" in reason


@pytest.mark.parametrize("value", ['{"thought":"still thinking"}', 'No issues found.', '{"issues":[]}',
                                  '{"complete":"true","issues":[]}', '{"complete":true,"issues":[{"description":"bad shape"}]}',
                                  '```json\n{"complete":true,"issues":[]}\n```\n```json\n{"issues": [broken}\n```',
                                  '```json\n{"complete":true,"issues":[]}\n```\n```json\n{"complete":false,"issues":[]}\n```'])
def test_invalid_or_ambiguous_output_never_means_a_clean_review(value):
    with pytest.raises(AnalysisFailure):
        parse_review_output(value)


def config(tmp_path, **kwargs):
    return AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path / 'traces'), **kwargs)


def test_thought_only_final_is_repaired_within_budget_and_usage_is_retained(tmp_path):
    prompts = []

    def llm(messages):
        prompts.append(messages)
        response = {"thought": "I need to finish the review"} if len(prompts) == 1 else {"final_answer": VALID}
        return json.dumps(response), TokenUsage(prompt_tokens=10, completion_tokens=5)

    workflow = ReviewWorkflow(config=config(tmp_path), llm_engine=llm, checkpointer=InMemorySaver(), retriever=lambda *args: [])
    result = workflow.start(DIFF, thread_id='repaired', task_description='Focus on style', require_human_review=False)
    state = workflow.graph.get_state(workflow._config('repaired')).values
    assert result.status == 'completed'
    assert len(prompts) == 2 and state['token_usage']['total_tokens'] == 30
    assert 'Mandatory final-output contract' in prompts[0][0]['content']
    assert 'issues' in prompts[0][0]['content'] and 'Focus on style' in prompts[0][1]['content']
    assert 'validate_review_output' in prompts[1][1]['content']


def test_invalid_style_final_keeps_partial_coverage_and_all_three_agents_usage(tmp_path):
    calls = {role: 0 for role in ('security', 'perf', 'style', 'test')}

    def engine(role):
        def llm(messages):
            calls[role] += 1
            response = {"thought": "not a final result"} if role == 'style' else {"final_answer": VALID}
            return json.dumps(response), TokenUsage(prompt_tokens=10, completion_tokens=5)
        return llm

    orchestrator = MultiAgentOrchestrator(config=config(tmp_path), db_path=str(tmp_path / 'check.db'),
        llm_engines={role: engine(role) for role in calls})
    workflow = ReviewWorkflow(analyzer=orchestrator.analyze, checkpointer=InMemorySaver(), retriever=lambda *args: [])
    result = workflow.start(DIFF, thread_id='bad-style', require_human_review=False)
    state = workflow.graph.get_state(workflow._config('bad-style')).values
    assert result.status == 'incomplete' and result.verdict == 'incomplete'
    unit = state['file_coverage']['x.py']['units'][0]
    assert unit['roles']['style']['execution_status'] == 'failed'
    assert unit['roles']['security']['coverage_status'] == 'full'
    assert 'style' in unit['missing_context'][0] and 'invalid_review_output' in unit['missing_context'][0]
    assert not result.completed_files and not state['analysis_complete']
    assert state['token_usage']['total_tokens'] == 75
    assert calls == {'security': 1, 'perf': 1, 'style': 2, 'test': 1}


def test_correction_cannot_invent_completion_when_evidence_is_missing(tmp_path):
    responses = iter([{"thought": "thinking"}, {"final_answer": {"complete": False, "issues": []}}])
    workflow = ReviewWorkflow(config=config(tmp_path), llm_engine=lambda messages: (json.dumps(next(responses)), TokenUsage()),
        checkpointer=InMemorySaver(), retriever=lambda *args: [])
    result = workflow.start(DIFF, thread_id='missing-evidence', require_human_review=False)
    assert result.status == 'incomplete' and result.verdict == 'incomplete'


def test_prompt_budget_has_a_specific_safe_diagnostic(tmp_path):
    analyzer = ReActAnalyzer(config=config(tmp_path, max_prompt_tokens=1), llm_engine=lambda _: pytest.fail('Must not call provider'))
    workflow = ReviewWorkflow(analyzer=analyzer, checkpointer=InMemorySaver(), retriever=lambda *args: [])
    result = workflow.start(DIFF, thread_id='budget', require_human_review=False)
    assert result.status == 'failed' and 'prompt_budget_exceeded' in result.error


def test_failure_diagnostics_do_not_echo_model_credentials(tmp_path):
    secret = 'github_pat_FAKE_sensitive_content'
    workflow = ReviewWorkflow(config=config(tmp_path), llm_engine=lambda _: (json.dumps({'thought': secret}), TokenUsage()),
        checkpointer=InMemorySaver(), retriever=lambda *args: [])
    result = workflow.start(DIFF, thread_id='safe-error', require_human_review=False)
    assert result.status == 'failed' and secret not in result.error and secret not in result.report


def test_last_turn_allows_one_billed_repair(tmp_path):
    calls = []

    def llm(messages):
        calls.append(messages)
        return '{"thought":"unfinished"}', TokenUsage(prompt_tokens=10, completion_tokens=5)

    workflow = ReviewWorkflow(config=config(tmp_path, max_iterations=1), llm_engine=llm,
        checkpointer=InMemorySaver(), retriever=lambda *args: [])
    result = workflow.start(DIFF, thread_id='one-turn', require_human_review=False)
    state = workflow.graph.get_state(workflow._config('one-turn')).values
    assert result.status == 'failed' and 'invalid_review_output' in result.error
    assert len(calls) == 2 and state['token_usage']['total_tokens'] == 30


def test_last_turn_repair_cannot_exceed_call_limit(tmp_path):
    calls = []

    def llm(messages):
        calls.append(messages)
        return '{"thought":"unfinished"}', TokenUsage(prompt_tokens=10, completion_tokens=5)

    analyzer = ReActAnalyzer(config(tmp_path, max_iterations=1, max_review_model_calls=1), llm_engine=llm)
    with pytest.raises(AnalysisFailure, match='review_budget_exceeded') as caught:
        analyzer({'thread_id': 'hard-limit', 'diff': DIFF, 'files': [{'file_path': 'x.py'}],
                  'task_description': 'Review'})
    assert len(calls) == 1 and caught.value.token_usage.total_tokens == 15
