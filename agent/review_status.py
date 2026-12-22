"""Answer narrow status questions from saved facts without model inference."""


from agent.presentation_vi import skip_reason_vi
from agent.redaction import redact
from agent.state import TokenUsage

ROLE_LABELS = {'scan': 'Kiểm tra ban đầu', 'security': 'Bảo mật', 'perf': 'Hiệu năng và logic', 'style': 'Chất lượng', 'test': 'Kiểm thử'}


def status_answer(snapshot, review):
    ledger = review.get('file_coverage', {})
    done = set(review.get('completed_files', [])) | {p for p, f in ledger.items() if f.get('coverage_status') == 'full'}
    paths = set(ledger) | done | {f['file_path'] for f in review.get('skipped_files', [])}
    total = max(review.get('total_files', 0), len(paths))
    partial = sum(f.get('coverage_status') != 'full' and any(
        u.get('execution_status') == 'completed' for u in f.get('units', [])) for f in ledger.values())
    status = review.get('status')
    complete = review.get('complete', review.get('analysis_complete', False))
    intro = {
        'failed': 'Lượt phân tích đã thất bại; chưa có kết luận đầy đủ.',
        'incomplete': 'Lượt phân tích đã dừng nhưng chưa hoàn tất đầy đủ.',
        'running': 'Lượt phân tích vẫn đang chạy; chưa có kết luận cuối cùng.',
        'paused': 'Lượt phân tích đang tạm dừng.',
        'pause_requested': 'Đã yêu cầu tạm dừng; bước đang chạy có thể chưa kết thúc.',
        'awaiting_review': 'Đã có kết quả đang chờ bạn duyệt.',
    }.get(status, 'Đã hoàn tất phân tích trong phạm vi được hỗ trợ.' if complete else 'Chưa có kết luận đầy đủ.')
    lines = [intro, f'Hoàn tất đầy đủ {len(done)}/{total} tệp; {partial} tệp đã được phân tích một phần.'
             if total else 'Chưa có số liệu về phạm vi tệp được phân tích trong checkpoint.']
    if not complete:
        lines.append('Phần chưa hoàn tất không có nghĩa là các nhánh khác chưa đọc được mã; chưa thể kết luận toàn bộ thay đổi an toàn.')
    cause = review.get('budget_stop') or review.get('error')
    if cause:
        lines.append('Nguyên nhân đã lưu: ' + skip_reason_vi(str(cause))[:500])
    for path, file in list(ledger.items())[:8]:
        lines.append('\n' + path)
        units = file.get('units', [])
        planned = file.get('planned_units', len(units))
        for role, label in ROLE_LABELS.items():
            details = [u.get('roles', {}).get(role, {}) for u in units]
            if not any(details):
                continue
            if role == 'scan':
                scanned = sum(d.get('execution_status') == 'completed' for d in details)
                lines.append(f'- {label}: đã chạy {scanned}/{planned} phần.')
                continue
            full = sum(d.get('coverage_status') in ('full', 'not_applicable') for d in details)
            failed = sum(d.get('execution_status') == 'failed' for d in details)
            text = f'- {label}: {full}/{planned} phần hoàn tất'
            if failed:
                text += f', {failed} phần bị lỗi'
            reasons = list(dict.fromkeys(str(m) for d in details for m in d.get('missing_context', [])))
            if reasons:
                reason = reasons[0]
                if any(code in reason for code in ('invalid_review_', 'Specialist chưa tạo')):
                    reason = 'Nhánh phân tích chưa tạo được kết quả đúng định dạng.'
                else:
                    reason = skip_reason_vi(reason)
                text += '. ' + reason[:500]
            lines.append(text + '.')
        deferred = sum(u.get('execution_status') == 'deferred' for u in units)
        if deferred:
            lines.append(f'- Có {deferred} phần chưa chạy vì ngân sách không đủ.')
    if len(ledger) > 8:
        lines.append(f'Còn {len(ledger)-8} tệp chưa liệt kê trong câu trả lời này; xem bảng phạm vi phân tích để biết chi tiết.')
    text = redact('\n'.join(lines))
    if len(text) > 10000:
        text = text[:9900].rsplit('\n', 1)[0] + '\nĐã rút gọn chi tiết; xem bảng phạm vi phân tích để đọc đầy đủ.'
    source = {'id': 'review:status', 'kind': 'review', 'title': 'Trạng thái và phạm vi từ checkpoint',
              'excerpt': text, 'snapshot_sha256': snapshot['sha256']}
    return {'answer': text, 'citations': [source], 'suggestions': [], 'suggested_edits': [],
            'claims': [{'text': line, 'kind': 'status', 'citation_ids': [source['id']], 'assumptions': []}
                       for line in text.splitlines() if line][:30],
            'correction': None, 'grounding_status': 'checkpoint_checked', 'response_origin': 'deterministic_review_status',
            'token_usage': TokenUsage().model_dump(), 'history_turns_used': 0,
            'proposal_checks': {'python_blocks': 0, 'python_syntax_valid': None, 'executed': False}}
