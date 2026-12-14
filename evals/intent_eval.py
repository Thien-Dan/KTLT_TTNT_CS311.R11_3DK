"""Measure semantic intent classification without executing any requested action."""

import argparse
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import litellm

from agent.config import AgentConfig
from agent.intent import classify_intent
from evals.cost import Meter, load_prices

CASES = Path(__file__).with_name('intent_cases.json')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--max-cost', type=float, required=True)
    args = parser.parse_args()
    config = replace(AgentConfig(), max_prompt_tokens=3000, max_completion_tokens=256, console_log=False)
    if not config.api_key:
        parser.error('DEEPSEEK_API_KEY is required')
    cases = json.loads(CASES.read_text(encoding='utf-8'))
    meter = Meter(litellm.completion, load_prices(config.model))
    directory = args.output / datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
    directory.mkdir(parents=True, exist_ok=False)
    report = {'model_requested': config.model, 'dataset_sha256': hashlib.sha256(CASES.read_bytes()).hexdigest(),
              'actions_executed': 0, 'cases': [], 'not_run': []}
    with patch.object(litellm, 'completion', meter):
        for position, case in enumerate(cases):
            if meter.cost() + meter.review_limit(config.max_prompt_tokens + config.max_completion_tokens) > args.max_cost:
                report['not_run'] = [item['id'] for item in cases[position:]]
                break
            row = {'id': case['id'], 'expected': case['expected'], 'observed': None, 'valid': False, 'passed': False}
            try:
                decision, _ = classify_intent(case['message'], {'status': 'draft'}, config)
                row.update(observed=decision.action, valid=decision._validated,
                           passed=decision._validated and decision.action == case['expected'])
            except Exception as exc:  # noqa: BLE001 -- never export provider errors containing request data
                row['error'] = type(exc).__name__
            report['cases'].append(row)
            report['usage'] = meter.summary()
            (directory / 'results.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
            print(f"{case['id']}: {row['passed']}", flush=True)
    report['usage'] = meter.summary()
    report['passed'] = sum(row['passed'] for row in report['cases'])
    (directory / 'results.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
    print(json.dumps({'cases': len(report['cases']), 'passed': report['passed'], 'not_run': report['not_run'],
                      'usage': report['usage'], 'actions_executed': 0}), flush=True)


if __name__ == '__main__':
    main()
