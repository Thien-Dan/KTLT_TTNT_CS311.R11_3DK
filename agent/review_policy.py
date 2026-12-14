"""Review eligibility and stable scheduling, independent of diff ordering."""

import ast
import textwrap
from pathlib import PurePosixPath

from agent.compressor import generated_path
from agent.severity import severity_rank
from rag.query import changed_code

IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.bmp', '.ico', '.avif', '.tif', '.tiff'}
SOURCE_EXTENSIONS = {'.py', '.js', '.jsx', '.ts', '.tsx', '.java', '.c', '.cpp', '.h', '.hpp', '.go', '.rs', '.sql', '.html', '.css', '.vue', '.svelte', '.sh', '.rb', '.php', '.cs', '.kt', '.swift'}


def ignored_path(path):
    p = PurePosixPath(path)
    return (p.suffix.lower() in IMAGE_EXTENSIONS
            or generated_path(path))


def display_scope(state):
    """Apply current exclusions to old checkpoints without rewriting history."""
    excluded = {item['file_path'] for item in state.get('skipped_files', []) if ignored_path(item['file_path'])}
    excluded.update(item['file_path'] for item in state.get('files', []) if ignored_path(item['file_path']))
    if not excluded:
        return state
    return dict(state,
                files=[item for item in state.get('files', []) if item['file_path'] not in excluded],
                skipped_files=[item for item in state.get('skipped_files', []) if item['file_path'] not in excluded],
                completed_files=[path for path in state.get('completed_files', []) if path not in excluded],
                attempted_files=[path for path in state.get('attempted_files', []) if path not in excluded],
                file_coverage={path: value for path, value in state.get('file_coverage', {}).items() if path not in excluded})


def review_priority(path, diff=''):
    p = PurePosixPath(path)
    if p.suffix.lower() in SOURCE_EXTENSIONS:
        return (0, -deep_review_priority(path, diff))
    if p.suffix.lower() in {'.md', '.rst', '.txt'}:
        return (3, 0)
    return (2, 0)


def unit_iteration_allowance(state, config, used_calls, *, role_count=4):
    """Share remaining model turns across uncompleted units and assigned roles."""
    from agent.review_units import unit_id
    done = {u['unit_id'] for file in state.get('file_coverage', {}).values()
            for u in file.get('units', []) if u['coverage_status'] == 'full'}
    remaining = sum(unit_id(diff) not in done for diff in state.get('file_diffs', [state['diff']])[state.get('file_index', 0):])
    calls = max(0, config.max_review_model_calls - used_calls)
    return max(1, min(config.max_iterations, calls // max(1, remaining) // role_count))


def requires_security_followup(path, diff=''):
    p = PurePosixPath(path)
    if p.suffix.casefold() in {'.md', '.rst'} or p.name.casefold() == '.gitignore':
        return False
    if p.suffix.casefold() != '.py':
        return True
    try:
        tree = ast.parse(textwrap.dedent(changed_code(diff)))
    except (SyntaxError, ValueError, RecursionError):
        return True
    return any(isinstance(node, (ast.Call, ast.Import, ast.ImportFrom)) for node in ast.walk(tree))


def deep_review_priority(path, diff):
    """Order work by dependency structure and size, without deciding semantic safety."""
    code = changed_code(diff)
    try:
        tree = ast.parse(textwrap.dedent(code))
    except (SyntaxError, ValueError, RecursionError):
        return 1 + int(len(code.splitlines()) > 30)
    dependencies = sum(isinstance(node, (ast.Import, ast.ImportFrom, ast.Call)) for node in ast.walk(tree))
    return 2 * bool(dependencies) + int(len(code.splitlines()) > 30)


def refinement_order(state):
    """Place unresolved units first, while keeping the original unit IDs and file counts."""
    unresolved = {
        u['unit_id'] for file in state.get('file_coverage', {}).values()
        for u in file['units'] if u['execution_status'] != 'deferred' and u['coverage_status'] != 'full'
        and u.get('roles', {}).get('scan', {}).get('error_code') != 'scan_protocol_failed'
    }
    from agent.review_units import unit_id
    findings_priority = {}
    for issue in state.get('issues', []):
        uid = issue.get('origin_unit_id')
        findings_priority[uid] = max(findings_priority.get(uid, 0), 4 - severity_rank(issue.get('severity', 'minor')))

    return sorted(
        ((item, diff) for item, diff in zip(state['files'], state['file_diffs'], strict=True)
         if unit_id(diff) in unresolved),
        key=lambda pair: (-findings_priority.get(unit_id(pair[1]), 0), review_priority(pair[0]['file_path'], pair[1])),
    )
