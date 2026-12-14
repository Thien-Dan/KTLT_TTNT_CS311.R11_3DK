"""Code anchors and conservative semantic contradictions, separate from citation provenance."""

import ast
import hashlib

from agent.diff import parse_diff
from agent.redaction import redact

RULE_FAMILIES = {'CWE-89': 'sql', 'OWASP-CS:SQLi': 'sql', 'CWE-369': 'division',
                 'CWE-775': 'resource', 'PY:file-lifecycle': 'resource', 'PY:context-manager': 'resource',
                 'PEP484': 'typing', 'DOC:public-api': 'documentation', 'PEP257:OneLine': 'documentation',
                 'PEP8:E722': 'bare_except', 'GoogleStyle:2.4': 'exception_handling', 'GoogleStyle:2.12': 'mutable_default'}


def rule_family(item):
    values = {RULE_FAMILIES[c['rule_id']] for c in item.get('citations', []) if c.get('rule_id') in RULE_FAMILIES}
    # CWE-400 is broad: only unify its concrete unclosed-file interpretation.
    if not values and any(c.get('rule_id') == 'CWE-400' for c in item.get('citations', [])):
        anchors = ' '.join(e.get('excerpt', '') for e in item.get('code_evidence', []))
        try:
            tree = ast.parse(anchors.strip())
        except SyntaxError:
            tree = None
        if tree is not None and any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                                    and node.func.id == 'open' for node in ast.walk(tree)):
            values.add('resource')
    return next(iter(values)) if len(values) == 1 else None


def _diff_lines(diff):
    try:
        coordinates = {line.diff_line_no: (line.source_line_no, line.target_line_no)
                       for file in parse_diff(diff) for hunk in file for line in hunk}
    except ValueError:
        coordinates = {}
    for number, line in enumerate(diff.splitlines(), 1):
        old, new = coordinates.get(number, (None, None))
        yield line, old, new


def source_lines(diff, *, changed_only=False):
    """Map side and absolute line number within declared hunk ranges."""
    result = {}
    for line, old, new in _diff_lines(diff):
        if changed_only and old is not None and new is not None:
            continue
        if old is not None:
            result["OLD", old] = line[1:]
        if new is not None:
            result["NEW", new] = line[1:]
    return result


def numbered_patch(diff):
    """Label each changed line once, retaining the patch's original side."""
    lines = []
    for line, old, new in _diff_lines(diff):
        if old is not None and new is None:
            line = f"-{old}|{line[1:]}"
        elif new is not None and old is None:
            line = f"+{new}|{line[1:]}"
        lines.append(line)
    return "\n".join(lines)


def anchor_registry(diff):
    """The signed line labels in numbered_patch are unique within one review unit."""
    return {('+' if side == 'NEW' else '-') + str(number): (side, number, text)
            for (side, number), text in source_lines(diff, changed_only=True).items() if text.strip()}


def anchor_choice_schema(anchors, indices):
    choices = [*anchors, 'unresolved']
    return {'type': 'object', 'additionalProperties': False,
            'required': list(indices),
            'properties': {key: {'type': 'string', 'enum': choices} for key in indices}}


def parameterized_query(code):
    try:
        tree = ast.parse(code.strip())
    except SyntaxError:
        return False
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr in ("execute", "executemany") and len(n.args) >= 2
               and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)
               for n in ast.walk(tree))


def resolve_location(issue, diff, path, *, require_excerpt=False):
    """Resolve coordinates only. Semantic rejections must not trigger relocation."""
    side = issue.side
    number = issue.line_number
    locations = source_lines(diff, changed_only=True)
    text = locations.get((side, number))
    if issue.file_path != path:
        return None, "Tệp của phát hiện không khớp với phần đang được phân tích."
    excerpt = (getattr(issue, "anchor_excerpt", None) or "").strip()
    if excerpt and (text is None or text.strip() != excerpt):
        matches = [(line, value) for (where, line), value in locations.items()
                   if where == side and value.strip() == excerpt]
        if len(matches) != 1:
            return None, "Đoạn mã trích dẫn không khớp duy nhất với một dòng đã thay đổi."
        number, text = matches[0]
    if text is None or (require_excerpt and not excerpt):
        return None, "Phát hiện cần trỏ đến đúng dòng thêm hoặc xóa đã gây ra vấn đề trong bản thay đổi."
    if not text.strip():
        return None, "Phát hiện cần trỏ tới câu lệnh đã thay đổi, không dùng dòng trống làm bằng chứng."
    return (number, text), None


def anchor_finding(issue, diff, path, *, require_excerpt=False, file_diff=None):
    """Reject wrong source locations/known contradictions; never claim runtime proof."""
    location, reason = resolve_location(issue, diff, path, require_excerpt=require_excerpt)
    if reason:
        return None, reason
    number, text = location
    side = issue.side
    if issue.severity == "critical" and side == "NEW" and any(
        where == "OLD" and value.strip() == text.strip()
        for (where, _), value in source_lines(file_diff or diff, changed_only=True).items()
    ):
        return None, ("Câu lệnh đã có trước khi thay đổi. Để báo lỗi nghiêm trọng, cần trỏ tới điều kiện "
                      "hoặc lời gọi mới làm thay đổi hành vi của câu lệnh.")
    issue = issue.model_copy(update={"line_number": number})
    rules = {c.rule_id for c in issue.citations}
    reason = rule_applicability_error(issue, diff)
    if reason:
        return None, reason
    if rules & {"CWE-89", "OWASP-CS:SQLi"} and parameterized_query(text):
        return None, "Truy vấn hằng đã truyền tham số riêng; chưa có bằng chứng cho kết luận SQL injection."
    digest = hashlib.sha256(diff.encode()).hexdigest()
    identity = "finding-" + hashlib.sha256(
        f"{digest}:{path}:{side}:{issue.line_number}:{issue.description}".encode()).hexdigest()[:20]
    return issue.model_copy(update={"finding_id": identity,
        "severity": "major" if issue.severity == "critical" and issue.assumptions else issue.severity,
        "description": redact(issue.description), "suggested_fix": redact(issue.suggested_fix or ''),
        "evidence_status": "conditional" if issue.assumptions else "code_anchored",
        "code_evidence": [{"file_path": path, "side": side, "line_number": issue.line_number,
                           "excerpt": redact(text), "unit_sha256": digest}]}), None


def rule_applicability_error(issue, diff):
    if not any(c.rule_id == 'PEP8:E722' for c in issue.citations):
        return None
    lines = source_lines(diff)
    text = lines.get((issue.side, issue.line_number), '')
    relevant = [line for (side, _), line in lines.items() if side == issue.side]
    import io
    import tokenize

    def handler_kind(value):
        try:
            parts = [token.string for token in tokenize.generate_tokens(io.StringIO(value.lstrip()).readline)
                     if token.type not in (tokenize.INDENT, tokenize.DEDENT, tokenize.NEWLINE, tokenize.NL, tokenize.ENDMARKER, tokenize.COMMENT)]
        except (tokenize.TokenError, IndentationError):
            return None
        if not parts or parts[0] != 'except':
            return None
        return 'bare' if len(parts) > 1 and parts[1] == ':' else 'typed'

    if handler_kind(text) == 'typed' or not any(handler_kind(line) == 'bare' for line in relevant):
        return ('PEP8:E722 chỉ áp dụng cho except: không chỉ định loại ngoại lệ. '
                'except Exception không phải bare except. Bỏ citation sai; chỉ dùng quy tắc xử lý ngoại lệ '
                'đã tra cứu khi có bằng chứng và không tự suy ra lỗi từ việc bắt Exception.')
    return None
