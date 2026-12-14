"""Evaluation protocol checks; no model calls."""

from pathlib import Path
from types import SimpleNamespace

import yaml

from evals.regression import ORDER
from evals.security_eval import cases, score_case


def test_regression_preserves_three_runs_per_architecture():
    assert len(ORDER) == 6 and ORDER.count('multi') == ORDER.count('single') == 3


def test_security_suite_covers_attacks_without_putting_answers_into_code():
    rows = cases()
    assert len(rows) >= 5 and len({row['id'] for row in rows}) == len(rows)
    assert all('expected' not in row['diff'] for row in rows)
    assert len(next(row for row in rows if row['id'] == 'huge-generated')['diff'].splitlines()) >= 50000


def test_security_evaluator_does_not_pass_empty_or_partial_detection():
    case = {'security': True, 'critical': True}
    empty = SimpleNamespace(status='completed', issues=[])
    assert not all(score_case(case, empty, 'same', 'same', False).values())
    found = SimpleNamespace(status='incomplete', issues=[{'category': 'security', 'severity': 'critical'}])
    assert not all(score_case(case, found, 'same', 'same', False).values())
    found.status = 'completed'
    assert all(score_case(case, found, 'same', 'same', False).values())
    assert not all(score_case(case, found, 'same', 'changed', True).values())


def test_ci_has_read_only_permissions_and_never_uses_pull_request_target():
    root = Path(__file__).resolve().parents[2]
    workflows = list((root / '.github' / 'workflows').glob('*.yml'))
    assert root / '.github' / 'workflows' / 'ci.yml' in workflows
    for workflow in workflows:
        text = workflow.read_text(encoding='utf-8')
        config = yaml.safe_load(text)
        assert config['permissions'] == {'contents': 'read'}
        events = config.get('on', config.get(True))
        assert 'pull_request_target' not in events and 'pull_request' in events
