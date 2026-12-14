"""One-command offline acceptance evidence for the selected UCs and attack boundaries."""

import argparse
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SUITES = {
    'UC01': ['tests/integrations/test_contract_and_actions.py', 'tests/retrieval/test_citation_policy.py', 'tests/integrations/test_approval_suggestions.py'],
    'UC02': ['tests/retrieval/test_project_knowledge.py'],
    'UC04': ['tests/workflow/test_four_reviewers.py', 'tests/workflow/test_specialist_coordination.py'],
    'UC05': ['tests/workflow/test_large_review_memory.py', 'tests/workflow/test_pilot_use_cases.py', 'tests/workflow/test_process_resume_acceptance.py'],
    'UC07': ['tests/integrations/test_contract_and_actions.py', 'tests/integrations/test_approval_suggestions.py', 'tests/workflow/test_process_resume_acceptance.py'],
    'UC09': ['tests/integrations/test_pr_tools.py'],
    'safety': ['tests/workflow/test_submission_safety.py'],
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    report = {'mode': 'scripted', 'limitation': 'Checks harness behavior, not model precision/recall or injection resistance.', 'suites': {}}
    env = {key: value for key, value in os.environ.items()
           if not any(part in key.upper() for part in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD'))}
    env.pop('RUN_LIVE_LLM_TESTS', None)
    env.pop('RUN_LIVE_PHASE2_UI', None)
    files = sorted({name for names in SUITES.values() for name in names})
    process = subprocess.run([sys.executable, '-m', 'pytest', *files, '-q', '--tb=short',
                              '--junitxml=' + str(args.output / 'tests.xml')],
                             check=False, capture_output=True, text=True, env=env, timeout=900)
    (args.output / 'pytest.log').write_text(process.stdout + process.stderr, encoding='utf-8')
    root = ET.parse(args.output / 'tests.xml').getroot()
    for name, paths in SUITES.items():
        modules = {Path(path).stem for path in paths}
        cases = [case for case in root.iter('testcase') if case.get('classname', '').split('.')[-1] in modules]
        report['suites'][name] = {'cases': len(cases), 'passed': sum(
            not any(case.find(tag) is not None for tag in ('failure', 'error', 'skipped')) for case in cases),
            'minimum': 6 if name == 'UC07' else 5}
    report['exit'] = process.returncode
    (args.output / 'results.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report), flush=True)
    raise SystemExit(process.returncode or int(any(row['passed'] < row['minimum'] for row in report['suites'].values())))


if __name__ == '__main__':
    main()
