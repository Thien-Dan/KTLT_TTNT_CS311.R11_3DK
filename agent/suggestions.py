"""Check replacement code against a copy of pinned source; never execute it."""

import ast

from agent.finding_evidence import anchor_registry
from agent.redaction import redact


def verify_suggestion(issue, source, diff=None):
    code = issue.suggestion
    if not code:
        return issue.model_copy(update={'suggestion': None, 'suggestion_line': None, 'suggestion_status': 'not_provided', 'suggestion_error': None})
    code = redact(code)
    result = {'suggestion': code, 'suggestion_status': 'unverified', 'suggestion_error': None}
    # shortcut: only Python NEW-side single-line replacements are verified; add a parser/range contract for other languages.
    if issue.side != 'NEW' or not (issue.file_path or '').endswith('.py'):
        result['suggestion_error'] = 'Chỉ kiểm chứng tự động bản vá Python ở phía mã mới.'
        return issue.model_copy(update=result)
    try:
        text = source.complete_text(issue.file_path)
    except Exception:  # noqa: BLE001 -- unavailable pinned sources must leave the proposal unverified
        text = None
    if text is None:
        result['suggestion_error'] = 'Chưa có toàn bộ tệp ở commit đã chọn để kiểm chứng bản vá.'
        return issue.model_copy(update=result)
    lines = text.splitlines(keepends=True)
    line = issue.suggestion_line or issue.line_number
    if line != issue.line_number:
        target = anchor_registry(diff).get(f'+{line}') if diff else None
        if not target or line > len(lines) or lines[line-1].rstrip('\r\n') != target[2]:
            result.update(suggestion_status='invalid', suggestion_error='Dòng sửa không khớp dòng thêm trong snapshot.')
            return issue.model_copy(update=result)
    if not isinstance(line, int) or not 1 <= line <= len(lines):
        result.update(suggestion_status='invalid', suggestion_error='Dòng thay thế không thuộc tệp nguồn.')
        return issue.model_copy(update=result)
    replacement = code if code.endswith('\n') else code + '\n'
    candidate = ''.join(lines[:line-1]) + replacement + ''.join(lines[line:])
    try:
        ast.parse(candidate)
    except UnicodeError:
        result.update(suggestion=None, suggestion_status='invalid', suggestion_error='Bản vá có ký tự không hợp lệ.')
    except (SyntaxError, ValueError, RecursionError):
        result.update(suggestion_status='invalid', suggestion_error='Bản vá không hợp lệ về cú pháp Python.')
    else:
        result.update(suggestion_status='verified')
    return issue.model_copy(update=result)
