"""Lossless review units with original unified-diff coordinates."""

import hashlib

from agent.compressor import compress_prompt_context
from agent.diff import file_header, hunk_fragment, single_file


def unit_id(diff):
    return hashlib.sha256(diff.encode()).hexdigest()[:20]


def compact_review_memory(state):
    """Bound the prompt summary while retaining the complete ledger in checkpoints."""
    done = [{'file_path': path, 'unit_id': unit['unit_id']}
            for path, file in state.get('file_coverage', {}).items() for unit in file['units']
            if unit['coverage_status'] in ('full', 'not_applicable')]
    risks = [reason for file in state.get('file_coverage', {}).values() for reason in file.get('missing_context', [])]
    work = {item['task_id']: item for file in state.get('file_coverage', {}).values()
            for unit in file.get('units', []) for role in unit.get('roles', {}).values()
            for item in role.get('work', [])}
    index = state.get('file_index', 0)
    files, diffs = state.get('files', []), state.get('file_diffs', [])
    following = {'file_path': files[index]['file_path'], 'unit_id': unit_id(diffs[index])} if index < len(files) else None
    return {
        'goal': state.get('task_description', 'Review the changed code.').split('. ', 1)[0][:500],
        'constraints': {'read_only_tools': True, 'catalog_fingerprint': state.get('catalog_fingerprint'),
                        'review_roles': state.get('review_roles', []), 'publish_requires_human': True,
                        'rejected_findings': state.get('rejected_findings', [])[-6:]},
        'completed_chunks': {'count': len(done), 'recent': done[-6:], 'full_ledger': 'file_coverage'},
        'cross_chunk_findings': [{key: issue.get(key) for key in ('finding_id', 'file_path', 'line_number', 'category')}
            | {'description': issue.get('description', '')[:200]}
            for issue in state.get('issues', [])[-8:] if issue.get('review_status') != 'dismissed'],
        'open_risks_and_next': {'risks': [reason[:200] for reason in risks[-6:]], 'next_chunk': following,
                               'pending_work': [{key: item[key] for key in ('task_id', 'reviewer')}
                                                | {'question': item['question'][:200]}
                                                for item in list(work.values()) if item['status'] == 'pending'][:6]},
    }


def plan_review_units(diff, max_chars=16000, _payload_limit=None):
    if len(compress_prompt_context(diff, max_context_lines=2)) <= max_chars:
        return [diff]
    patched = single_file(diff)
    if not patched:
        return [diff]
    prefix = file_header(diff)
    budget = min(max_chars - len(prefix) - 150, _payload_limit or max_chars)
    if budget < 1000:
        raise ValueError('Đường dẫn hoặc metadata quá lớn để chia bản vá.')
    pieces = []
    for hunk in patched:
        start, size = 0, 0
        for i, line in enumerate(hunk):
            length = len(str(line))
            if length > budget:
                raise ValueError('Một dòng thay đổi vượt giới hạn; cần ngữ cảnh nhỏ hơn.')
            if i > start and size + length > budget and line.line_type != '\\':
                if any(row.is_added or row.is_removed for row in hunk[start:i]):
                    pieces.append(hunk_fragment(hunk, start, i))
                start, size = i, 0
            size += length
        if any(row.is_added or row.is_removed for row in hunk[start:]):
            pieces.append(hunk_fragment(hunk, start, len(hunk)))
    units, pending = [], prefix
    for piece in pieces:
        if len(pending) + len(piece) > max_chars and pending != prefix:
            units.append(pending)
            pending = prefix
        pending += piece
    if pending != prefix:
        units.append(pending)
    if any(len(compress_prompt_context(unit, max_context_lines=2)) > max_chars for unit in units):
        if budget <= 1000:
            raise ValueError('Không thể đóng gói thay đổi trong ngân sách mà giữ đủ các dòng mã.')
        return plan_review_units(diff, max_chars, _payload_limit=max(1000, budget // 2))
    return units or [diff]


def record_unit(state, *, path, diff, complete, missing_context=(), execution="completed", roles=None,
                token_usage=None, model_calls=0, unsupported_count=0, processing_ms=0):
    """Copy-on-write coverage ledger; checkpoints stay JSON serializable."""
    ledger = dict(state.get("file_coverage", {}))
    current = dict(ledger.get(path, {}))
    units = list(current.get("units", []))
    uid = unit_id(diff)
    units = [unit for unit in units if unit["unit_id"] != uid]
    missing = list(missing_context)
    if not complete and not missing:
        missing = ["Kết quả cũ chưa mô tả rõ phần ngữ cảnh hoặc bằng chứng còn thiếu."]
    units.append({"unit_id": uid, "execution_status": execution,
                  "coverage_status": "full" if complete else "partial", "missing_context": missing,
                  "roles": roles or {}, "token_usage": token_usage or {}, "model_calls": model_calls,
                  "unsupported_count": unsupported_count, "processing_ms": processing_ms})
    expected = current.get('planned_units') or sum(item["file_path"] == path for item in state.get("files", [])) or 1
    full = len(units) == expected and all(u["coverage_status"] in ("full", "not_applicable") for u in units)
    ledger[path] = {"coverage_status": "full" if full else "partial", "planned_units": expected,
                    "units": units, "missing_context": list(dict.fromkeys(m for u in units for m in u["missing_context"]))}
    attempted = list(dict.fromkeys([*state.get("attempted_files", []), *([] if execution == "deferred" else [path])]))
    completed = [p for p in state.get("completed_files", []) if p != path]
    if full:
        completed.append(path)
    return {"file_coverage": ledger, "attempted_files": attempted, "completed_files": completed}
