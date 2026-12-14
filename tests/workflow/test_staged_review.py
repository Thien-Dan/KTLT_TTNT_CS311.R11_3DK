"""Regressions for scan breadth, refinement and evidence use."""

import json

from langgraph.checkpoint.memory import InMemorySaver

from agent.compressor import estimate_tokens
from agent.config import AgentConfig
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_context import review_trajectory
from agent.state import StepLog, TokenUsage
from agent.workflow import ReActAnalyzer, ReviewWorkflow


def patch(path, changed='value = 1'):
    return f'diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+{changed}\n'


def final(checked_scope=()):
    return json.dumps({'final_answer': {'complete': True, 'issues': [], 'checked_scope': list(checked_scope)}})


def test_source_scheduling_is_stable_without_inferring_risk_from_names(tmp_path):
    order = []

    def analyze(state):
        from agent.workflow import AnalysisResult
        order.append(state["files"][0]["file_path"])
        return AnalysisResult()

    workflow = ReviewWorkflow(analyzer=analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    paths = ['01_demo_scripts/setup.py', 'tools/test_feature.py', '02_demo/backend/server.py']
    result = workflow.start(''.join(patch(path) for path in paths), require_human_review=False)
    assert result.status == 'completed'
    assert order == paths


def test_forty_units_are_scanned_before_specialists_get_read_and_repair_turns(tmp_path):
    calls = []
    specialist_turns = 0

    def scan(messages):
        calls.append(('scan', messages[-1]['content']))
        return final(('security', 'perf', 'style', 'test')), TokenUsage(prompt_tokens=10)

    def deep(role):
        def invoke(messages):
            nonlocal specialist_turns
            calls.append((role, messages[-1]['content']))
            if role == 'security':
                specialist_turns += 1
                if specialist_turns == 1:
                    assert 'session' in messages[-1]['content']
                    return json.dumps({'action': 'read_source', 'action_input': {'file_path': 'api/session.py'}}), TokenUsage(prompt_tokens=10)
                if specialist_turns == 2:
                    assert 'read_source' in messages[-1]['content']
                    return '{"thought":"invalid final"}', TokenUsage(prompt_tokens=10)
                assert 'validate_review_output' in messages[-1]['content']
            return final(), TokenUsage(prompt_tokens=10)
        return invoke

    roles = ('security', 'perf', 'style', 'test')
    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'logs'), max_review_model_calls=120)
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path/'review.db'),
                                  llm_engines={'scan': scan, **{role: deep(role) for role in roles}})
    diff = patch('api/session.py', 'check(session)') + ''.join(patch(f'module{i}.py') for i in range(39))
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(diff, thread_id='staged', require_human_review=False)
    state = workflow.graph.get_state(workflow._config('staged')).values
    assert len(result.completed_files) == 40 and result.status == 'completed', result.file_coverage['api/session.py']
    assert [role for role, _ in calls[:40]] == ['scan'] * 40
    assert len(calls) == 43 and state['token_usage']['total_tokens'] == 430
    assert [role for role, _ in calls[40:]] == ['security'] * 3
    assert state['file_coverage']['api/session.py']['units'][0]['roles']['scan']['coverage_status'] == 'partial'


def test_token_stop_during_refinement_keeps_already_scanned_coverage(tmp_path):
    def scan(_):
        return final(('security', 'perf', 'style', 'test')), TokenUsage(prompt_tokens=10)

    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'logs'), max_review_model_calls=12)
    orch = MultiAgentOrchestrator(config, db_path=str(tmp_path/'review.db'), llm_engines={'scan': scan})
    diff = patch('api/session.py', 'read_session()') + patch('api/payment.py', 'charge()') + ''.join(patch(f'module{i}.py') for i in range(10))
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(diff, thread_id='stop-deep', require_human_review=False)
    state = workflow.graph.get_state(workflow._config('stop-deep')).values
    assert result.status == 'incomplete' and len(result.completed_files) == 10
    assert len(state['attempted_files']) == 12 and state['model_call_count'] == 12
    assert state['budget_stop'] and not state['skipped_files']
    assert state['file_coverage']['api/payment.py']['units'][0]['execution_status'] == 'completed'


def test_trajectory_preserves_error_and_unique_evidence_under_cap():
    def page(lines):
        return json.dumps({'kind': 'source', 'file_path': 'sample.py',
                           'lines': [{'line': n, 'text': text} for n, text in lines]})

    steps = [
        StepLog(step_number=1, thought='internal wording', action='read_source',
                observation=page([(1, 'old context'), (2, 'overlapping line')])),
        StepLog(step_number=2, thought='', action='read_source',
                observation=page([(2, 'overlapping line'), (3, 'new evidence')])),
        StepLog(step_number=3, thought='', action='knowledge_retriever',
                observation=json.dumps([{'rule_id': 'RULE1', 'excerpt': 'seed rule prose'},
                                        {'rule_id': 'RULE2', 'excerpt': 'new rule prose'}])),
        StepLog(step_number=4, thought='', action='validate_review_output', observation='Repair the coverage status.'),
    ]
    text = review_trajectory(steps, seed_rules=['RULE1'])
    assert 'old context' in text and 'new evidence' in text and text.count('overlapping line') == 1
    assert 'seed rule prose' not in text and 'new rule prose' in text
    assert 'Repair the coverage status.' in text and 'internal wording' not in text
    assert estimate_tokens(text) <= 1500


def test_final_review_turn_omits_tool_schema_without_losing_evidence(tmp_path):
    prompts = []

    def engine(messages):
        prompts.append(messages)
        if len(prompts) == 1:
            return json.dumps({'action':'read_source','action_input':{'file_path':'a.py'}}), TokenUsage()
        return final(), TokenUsage()

    config = AgentConfig(api_key='', console_log=False, max_iterations=2, log_dir=str(tmp_path/'logs'))
    analyzer = ReActAnalyzer(config, llm_engine=engine)
    workflow = ReviewWorkflow(analyzer=analyzer, retriever=lambda *_: [], checkpointer=InMemorySaver())
    assert workflow.start(patch('a.py'), require_human_review=False).status == 'completed'
    assert 'Parameters Schema' in prompts[0][0]['content']
    assert 'Parameters Schema' not in prompts[1][0]['content']
    assert 'line_number_and_text' in prompts[1][1]['content']


def test_docs_and_gitignore_do_not_force_security_followup_while_ci_and_code_do():
    from agent.review_policy import requires_security_followup

    assert requires_security_followup('README.md', patch('README.md', '# Hello')) is False
    assert requires_security_followup('docs/guide.rst', patch('docs/guide.rst', 'Title')) is False
    assert requires_security_followup('.gitignore', patch('.gitignore', '*.pyc')) is False
    assert requires_security_followup('.github/workflows/ci.yml', patch('.github/workflows/ci.yml', 'on: push')) is True
    assert requires_security_followup('requirements.txt', patch('requirements.txt', 'fastapi==0.115.0')) is True
    assert requires_security_followup('app/api.py', patch('app/api.py', 'run(user_input)')) is True
