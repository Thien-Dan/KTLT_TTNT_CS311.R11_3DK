"""Task findings survive unrelated responses, budget stops and process recreation."""
import pytest

from agent.config import AgentConfig
from agent.multi_graph import MultiAgentOrchestrator
from agent.review_output import AnalysisFailure
from agent.review_work import WorkDecision
from agent.state import ReviewIssue
from agent.workflow import AnalysisResult

PATCH = 'diff --git a/a.py b/a.py\n--- /dev/null\n+++ b/a.py\n@@ -0,0 +1 @@\n+value = 1\n'


@pytest.mark.parametrize('stop', ['empty', 'budget'])
def test_confirmed_finding_survives_next_task_and_recreation(tmp_path, monkeypatch, stop):
    calls = []

    class Perf:
        def __init__(self, **kwargs):
            pass

        def __call__(self, state):
            work = state['_review_work']
            if not work:
                return AnalysisResult()
            item = work[0]
            calls.append(item['question'])
            if item['question'] == 'first':
                issue = ReviewIssue(file_path='a.py', line_number=1, side='NEW', category='logic',
                                    severity='major', confidence=0.9, description='Sai giá trị.',
                                    suggested_fix='Sửa giá trị.', citations=[])
                return AnalysisResult(issues=[issue], work_decisions=[WorkDecision(
                    task_id=item['task_id'], outcome='confirmed', reason='Đã xác minh.', evidence_ids=['diff:read'])])
            if stop == 'budget':
                raise AnalysisFailure('review_budget_exceeded', 'Synthetic budget stop')
            return AnalysisResult(work_decisions=[WorkDecision(task_id=item['task_id'], outcome='rejected',
                                                               reason='Không có lỗi.', evidence_ids=['diff:read'])])

    class Other:
        def __init__(self, **kwargs):
            pass

        def __call__(self, state):
            return AnalysisResult()

    monkeypatch.setattr('agent.multi_graph.SPECIALIST_CLASSES', {'perf': Perf, 'security': Other, 'style': Other, 'test': Other})
    cfg = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path))
    args = {'config': cfg, 'db_path': str(tmp_path / 'memory.db'), 'llm_engines': {'perf': lambda _: pytest.fail('Provider')}}
    state = {'thread_id': 'one', 'diff': PATCH, 'files': [{'file_path': 'a.py'}], 'task_description': 'Review',
             'review_pass': 'deep', '_previous_unit_cost': {'roles': {'scan': {'checked_scope': ['perf', 'security', 'style', 'test']}}},
             '_planned_questions': [{'reviewer': 'perf', 'question': q} for q in ['first', 'second']]}
    first = MultiAgentOrchestrator(**args).analyze(state)
    assert len(first.issues) == 1
    assert first.complete == (stop == 'empty')
    second = MultiAgentOrchestrator(**args).analyze(state)
    assert len(second.issues) == 1
    assert calls.count('first') == 1
    assert second.complete == (stop == 'empty')
