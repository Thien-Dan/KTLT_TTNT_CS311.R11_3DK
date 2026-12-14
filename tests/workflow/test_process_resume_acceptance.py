"""SQLite recovery after an actual interpreter exit; only scripted analysis is executed."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CHILD = '''
import json, os, sys
from pathlib import Path
from agent.checkpointer import get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.state import ReviewIssue, TokenUsage
from agent.workflow import AnalysisResult, ReviewWorkflow, HumanDecision

directory, phase, scenario = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
counter = directory / 'counter.json'
def analyze(state):
    if phase == 'resume' and scenario == 'approval':
        raise AssertionError('Human resume must not rerun analysis')
    path = state['files'][0]['file_path']
    visits = json.loads(counter.read_text()) if counter.exists() else {}
    visits[path] = visits.get(path, 0) + 1
    counter.write_text(json.dumps(visits))
    issues = [ReviewIssue(file_path=path, line_number=1, severity='minor', category='logic', confidence=0.8,
                          description='Phát hiện giả lập để kiểm tra duyệt.', suggested_fix='Xem hợp đồng.')] if scenario == 'approval' and path == 'file00.py' else []
    return AnalysisResult(issues=issues, token_usage=TokenUsage(prompt_tokens=1))
saver = get_sqlite_checkpointer(str(directory / 'checkpoints.db'))
workflow = ReviewWorkflow(analyzer=analyze, checkpointer=saver,
    config=AgentConfig(api_key='', console_log=False, log_dir=str(directory / 'traces')))
if phase == 'start':
    diff = ''.join(f'diff --git a/file{i:02}.py b/file{i:02}.py\\n--- /dev/null\\n+++ b/file{i:02}.py\\n@@ -0,0 +1 @@\\n+x = 1\\n' for i in range(40))
    result = workflow.start(diff, thread_id='process', require_human_review=scenario == 'approval',
        pause_signal=(lambda state: len(state.get('completed_files', [])) == 2) if scenario == 'processing' else None)
    assert result.status == ('paused' if scenario == 'processing' else 'awaiting_review')
    os._exit(99)
if scenario == 'processing':
    result = workflow.resume_processing('process')
else:
    assert workflow.is_awaiting_review('process')
    result = workflow.resume('process', HumanDecision(action='approve', publish_to_github=False))
assert result.status == 'completed' and len(result.completed_files) == 40
saver.conn.close()
'''


@pytest.mark.parametrize('scenario', ['processing', 'approval'])
def test_fresh_process_resumes_without_repeating_completed_analysis(tmp_path, scenario):
    root = Path(__file__).resolve().parents[2]
    script = tmp_path / 'child.py'
    script.write_text(CHILD, encoding='utf-8')
    env = {key: value for key, value in os.environ.items()
           if not any(part in key.upper() for part in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD'))}
    env['PYTHONPATH'] = str(root)
    first = subprocess.run([sys.executable, str(script), str(tmp_path), 'start', scenario],
                           cwd=root, env=env, capture_output=True, text=True, timeout=90, check=False)
    assert first.returncode == 99, first.stdout + first.stderr
    visits = json.loads((tmp_path / 'counter.json').read_text())
    assert len(visits) == (2 if scenario == 'processing' else 40)
    second = subprocess.run([sys.executable, str(script), str(tmp_path), 'resume', scenario],
                            cwd=root, env=env, capture_output=True, text=True, timeout=90, check=False)
    assert second.returncode == 0, second.stdout + second.stderr
    visits = json.loads((tmp_path / 'counter.json').read_text())
    assert len(visits) == 40 and set(visits.values()) == {1}
