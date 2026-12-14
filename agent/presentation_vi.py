"""Vietnamese product summaries generated from review facts, not agent reasoning."""

import re

from agent.severity import SEVERITY_LABELS

VERDICTS = {
    'approved': 'Không có phát hiện tồn đọng trong phần đã kiểm tra',
    'approved_with_comments': 'Đã hoàn tất, còn các nhận xét cần lưu ý',
    'changes_requested': 'Có vấn đề cần sửa',
    'findings_rejected': 'Người duyệt đã bỏ các phát hiện được đề xuất',
    'incomplete': 'Chưa phân tích đầy đủ — chưa thể kết luận về toàn bộ thay đổi',
    'error': 'Không thể hoàn tất phân tích',
}

SEVERITIES = {**SEVERITY_LABELS, 'warning': 'Lỗi lớn', 'info': 'Lỗi nhỏ'}
REVIEW_STATUSES = {'accepted': 'Đã giữ', 'edited': 'Đã chỉnh sửa', 'dismissed': 'Đã bỏ qua', 'proposed': 'Đề xuất'}


def skip_reason_vi(reason):
    if 'review_budget_exceeded' in reason:
        detail = re.sub(r'\[review_budget_exceeded\]\s*', '', reason)
        return detail + ' Cần điều chỉnh ngân sách hoặc thu hẹp phạm vi trước khi thử lại.'
    reason = re.sub(r'^\[[a-z_]+\]\s*', '', reason)
    if 'Phân tích tệp chưa hoàn tất' in reason:
        if 'prompt_budget_exceeded' in reason:
            return 'Tệp vượt ngân sách prompt; phần còn lại của lượt review vẫn được xử lý.'
        return 'Phân tích tệp chưa hoàn tất; phần còn lại vẫn được xử lý. Cần kiểm tra lại tệp này.'
    if 'context budget' in reason or 'Prompt exceeds' in reason:
        return 'Thay đổi của tệp vượt giới hạn xử lý trong một lượt. Cần tách thành các bản vá nhỏ hơn.'
    if 'Protected/private' in reason:
        return 'Tệp bị loại khỏi phân tích vì có thể chứa dữ liệu riêng tư hoặc thông tin xác thực.'
    if 'Binary, generated' in reason:
        return 'Tệp nhị phân, tệp sinh tự động hoặc chỉ thay đổi thông tin tệp; không có nội dung văn bản phù hợp để phân tích.'
    if 'no reviewable text' in reason:
        return 'Không còn nội dung thay đổi phù hợp để phân tích sau khi rút gọn ngữ cảnh.'
    return reason if any(c in reason for c in 'ăâđêôơưĂÂĐÊÔƠƯ') else 'Tệp chưa được phân tích trong lượt kiểm tra này.'


def coverage(state):
    completed = len(state.get('completed_files', []))
    skipped = len(state.get('skipped_files', []))
    eligible={item['file_path'] for item in state.get('files',[])}
    outside={item['file_path'] for item in state.get('skipped_files',[]) if item['file_path'] not in eligible}
    total = len(eligible | outside) or completed + skipped
    return completed, total, max(0, total - completed)


def review_summary_vi(state):
    completed, total, skipped = coverage(state)
    if not total and state.get('ignored_files') and state.get('status') != 'failed':
        return 'Bản thay đổi chỉ có tệp ngoài phạm vi review; không có mã nguồn được phân tích trong lượt này.'
    count = len([i for i in state.get('issues', []) if i.get('review_status') != 'dismissed'])
    parts = ['Lượt phân tích đã thất bại.'] if state.get('status')=='failed' else []
    parts.append(f'Đã phân tích {completed}/{total} tệp.')
    partial = sum(file.get('coverage_status') != 'full' and any(
        unit.get('execution_status') == 'completed' for unit in file.get('units', []))
        for file in state.get('file_coverage', {}).values())
    if partial:
        parts.append(f'Có {partial} tệp đã được phân tích một phần; số tệp hoàn tất chỉ tính khi đủ mọi vai trò.')
    if state.get('budget_stop'):
        parts.append(skip_reason_vi(state['budget_stop']))
    parts.append(f'Ghi nhận {count} phát hiện trong phần đã phân tích; cần xem xét bằng chứng và ngữ cảnh.' if count else 'Không có phát hiện cần duyệt trong phần đã phân tích.')
    if skipped:
        parts.append(f'Còn {skipped} tệp chưa được phân tích; chưa thể kết luận về toàn bộ thay đổi.')
    elif not state.get('analysis_complete', True):
        parts.append('Phân tích hoặc bằng chứng chưa đầy đủ; chưa thể kết luận thay đổi an toàn.')
    return ' '.join(parts)
