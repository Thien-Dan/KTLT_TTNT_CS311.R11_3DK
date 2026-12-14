"""Run the second evaluation cohort once; preserve failures and incomplete runs."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from evals.report import render

ORDER = ('multi', 'single', 'single', 'multi', 'multi', 'single')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--max-cost', type=float, required=True)
    args = parser.parse_args()
    if args.max_cost <= 0:
        parser.error('max-cost must be positive')
    args.output.mkdir(parents=True, exist_ok=False)
    counts, rows, runs = {'multi': 0, 'single': 0}, [], []
    for architecture in ORDER:
        counts[architecture] += 1
        name = f'{architecture}-{counts[architecture]}'
        destination = args.output / name
        process = subprocess.run([sys.executable, '-m', 'evals.run', '--all', '--mode', 'live',
                                  '--architecture', architecture, '--max-cost', str(args.max_cost / len(ORDER)),
                                  '--output', str(destination)], check=False, capture_output=True, text=True, timeout=21600)
        (args.output / f'{name}.log').write_text(process.stdout + process.stderr, encoding='utf-8')
        results = list(destination.glob('*/results.json'))
        rows.append({'name': name, 'exit': process.returncode, 'results': [str(path) for path in results]})
        for path in results:
            runs.append(json.loads(path.read_text(encoding='utf-8')) | {'name': name})
        (args.output / 'cohort.json').write_text(json.dumps(rows, indent=2), encoding='utf-8')
        print(name, process.returncode, flush=True)
    if len(runs) != len(ORDER):
        raise SystemExit('Cohort incomplete; original logs and partial results retained')
    (args.output / 'REPORT.md').write_text('# Candidate evaluation\n\n' + render(runs), encoding='utf-8')
    if any(row['exit'] for row in rows) or any(run.get('not_reviewed') for run in runs):
        raise SystemExit('Some runs failed or stopped at budget; do not average missing PRs as complete runs')


if __name__ == '__main__':
    main()
