import type { Session } from './api';

export const severityNames: Record<string, string> = {
  critical: 'Nghiêm trọng',
  major: 'Lỗi lớn',
  minor: 'Lỗi nhỏ',
  nit: 'Góp ý nhỏ',
  warning: 'Lỗi lớn',
  info: 'Lỗi nhỏ',
};
export const canonicalSeverity = (value: string) =>
  (({ warning: 'major', info: 'minor' }) as Record<string, string>)[value] || value;
export const roleNames: Record<string, string> = {
  security: 'Bảo mật',
  perf: 'Hiệu năng và logic',
  style: 'Chất lượng mã',
  test: 'Kiểm thử',
};
export const verdictNames: Record<string, string> = {
  approved: 'Không có phát hiện tồn đọng trong phần đã kiểm tra',
  approved_with_comments: 'Đã hoàn tất, còn nhận xét cần lưu ý',
  changes_requested: 'Có vấn đề cần sửa',
  findings_rejected: 'Người duyệt đã bỏ các phát hiện đề xuất',
  incomplete: 'Chưa thể kết luận về toàn bộ thay đổi',
  error: 'Không thể hoàn tất phân tích',
};
export const reviewStatusNames: Record<string, string> = {
  proposed: 'Đề xuất',
  accepted: 'Đã giữ',
  edited: 'Đã chỉnh sửa',
  dismissed: 'Đã bỏ qua',
};
export const actionNames: Record<string, string> = {
  knowledge_retriever: 'Đối chiếu tiêu chuẩn',
  codebase_search: 'Tìm ngữ cảnh mã nguồn',
  git_diff_extractor: 'Đọc phần mã thay đổi',
  github_get_file: 'Đọc tệp trên GitHub',
  github_get_pr_diff: 'Đọc thay đổi của yêu cầu hợp nhất',
  memory_retriever: 'Đọc lại ngữ cảnh',
  validate_review_output: 'Kiểm tra định dạng kết quả',
  read_source: 'Đọc mã ở commit đã chọn',
  lookup_definition: 'Tra cứu định nghĩa hàm/lớp',
  search_source_tree: 'Tìm kiếm toàn cây mã nguồn',
  search_source: 'Tìm kiếm trong tệp mã nguồn',
  list_source_files: 'Liệt kê cây tệp nguồn',
};
export const nodeNames: Record<string, string> = {
  'skill:diff-review': 'Đọc quy trình review diff',
  'skill:convention-check': 'Đọc quy trình đối chiếu quy ước',
  prepare_human_review: 'Chuẩn bị chờ người duyệt',
  prepare_deep_review: 'Chuẩn bị phân tích chuyên sâu',
  extract_diff: 'Đọc và chia bản thay đổi',
  plan_review: 'Lập kế hoạch kiểm chứng ảnh hưởng',
  compress_context: 'Chuẩn bị ngữ cảnh',
  rag_lookup: 'Tra cứu tiêu chuẩn',
  analyze_code: 'Phân tích mã',
  human_review: 'Duyệt phát hiện',
  mcp_publisher: 'Đăng nhận xét đã được cho phép',
  generate_report: 'Tạo báo cáo',
  source_progress: 'Đọc cây mã nguồn ghim',
  verification_round: 'Vòng kiểm chứng chéo',
  verification_input: 'Nhận tác vụ kiểm chứng',
  arbitration: 'Hợp nhất & khử trùng lặp',
};
export function safeReference(url?: string) {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    const project =
      parsed.hostname === 'github.com' &&
      parsed.pathname.startsWith('/se373agenticengineering/nhom-52/blob/main/knowledge/') &&
      parsed.pathname.endsWith('.md');
    return (
      parsed.protocol === 'https:' &&
      !parsed.username &&
      !parsed.password &&
      (project ||
        [
          'cwe.mitre.org',
          'owasp.org',
          'cheatsheetseries.owasp.org',
          'peps.python.org',
          'docs.python.org',
          'google.github.io',
          'www.typescriptlang.org',
        ].includes(parsed.hostname))
    );
  } catch {
    return false;
  }
}
export function needsVietnamese(text: string) {
  return (
    !!text.trim() &&
    !(/[đĐ]/.test(text) || /\p{Mark}/u.test(text.normalize('NFD'))) &&
    !/^`[^`]+`$/.test(text.trim())
  );
}
export function reasonVi(reason: string) {
  if (reason.includes('review_budget_exceeded'))
    return `${reason.replace(/\[review_budget_exceeded\]\s*/g, '')} Cần điều chỉnh ngân sách hoặc thu hẹp phạm vi trước khi thử lại.`;
  reason = reason.replace(/^\[[a-z_]+\]\s*/, '');
  if (reason.includes('Phân tích tệp chưa hoàn tất'))
    return reason.includes('prompt_budget_exceeded')
      ? 'Tệp vượt ngân sách xử lý; các tệp còn lại vẫn được phân tích. Cần kiểm tra lại tệp này.'
      : 'Phân tích tệp chưa hoàn tất; các tệp còn lại vẫn được xử lý. Cần kiểm tra lại tệp này.';
  if (/context budget|Prompt exceeds/.test(reason))
    return 'Thay đổi của tệp vượt giới hạn xử lý trong một lượt. Cần tách thành các bản vá nhỏ hơn.';
  if (reason.includes('Protected/private'))
    return 'Tệp có thể chứa dữ liệu riêng tư hoặc thông tin xác thực nên không được phân tích.';
  if (reason.includes('Binary, generated'))
    return 'Tệp nhị phân, tệp sinh tự động hoặc chỉ thay đổi thông tin tệp; không có nội dung văn bản phù hợp để phân tích.';
  if (reason.includes('no reviewable text'))
    return 'Không còn nội dung thay đổi phù hợp để phân tích sau khi rút gọn ngữ cảnh.';
  return /[ăâđêôơưáàảãạéèẻẽẹíìỉĩịóòỏõọúùủũụ]/i.test(reason)
    ? reason
    : 'Tệp chưa được phân tích trong lượt kiểm tra này.';
}
export function errorVi(message: string) {
  if (message.includes('review_budget_exceeded'))
    return 'Đã hết ngân sách xử lý của lượt phân tích; kết quả đã có được giữ lại.';
  if (/Prompt exceeds|prompt_budget_exceeded/.test(message))
    return 'Nội dung vượt giới hạn xử lý của mô hình. Phần này chưa được phân tích.';
  if (/invalid_review_|specialist_failed/.test(message))
    return 'Một trợ lý chưa tạo được kết quả đúng định dạng. Phiên chưa được xác nhận an toàn. Hãy kiểm tra lại phạm vi thay đổi hoặc thử một lượt kiểm tra mới.';
  if (/Analysis failed/.test(message))
    return 'Không thể hoàn tất phân tích. Hãy kiểm tra cấu hình mô hình và dữ liệu đầu vào.';
  if (/Failed to fetch|NetworkError|fetch failed/.test(message))
    return 'Không kết nối được máy chủ. Vui lòng thử lại.';
  return /[ăâđêôơưáàảãạéèẻẽẹíìỉĩịóòỏõọúùủũụ]/i.test(message)
    ? message
    : 'Không thể xử lý yêu cầu. Vui lòng kiểm tra kết nối và thử lại.';
}
export function reviewFacts(view: Session) {
  const done = view.completed_files.length;
  const total = view.total_files;
  const skipped = Math.max(0, total - done);
  const active = view.issues.filter((issue) => issue.review_status !== 'dismissed');
  const full = view.complete && skipped === 0;
  return { done, skipped, total, active, full };
}
export function summaryVi(view: Session) {
  const { done, total, active, skipped, full } = reviewFacts(view);
  const partial = Object.values(view.file_coverage || {}).filter(
    (file) =>
      file.coverage_status !== 'full' &&
      file.units.some((unit) => unit.execution_status === 'completed'),
  ).length;
  const partialText = partial
    ? ` ${partial} tệp đã được phân tích một phần; còn nhánh chưa hoàn tất.`
    : '';
  if (view.status === 'running' || view.status === 'pause_requested')
    return `Đang phân tích thay đổi. Đã xử lý ${done}/${total} tệp; hiện ghi nhận ${active.length} phát hiện. Chưa có kết luận cuối cùng.`;
  if (view.status === 'paused')
    return `Đã tạm dừng sau ${done}/${total} tệp. Tiếp tục kiểm tra để hoàn tất phần còn lại.`;
  if (view.status === 'failed')
    return `Lượt kiểm tra đã thất bại. Đã phân tích ${done}/${total} tệp; các nhận xét đã lưu chỉ áp dụng cho phần này và chưa phải kết luận về toàn bộ thay đổi.`;
  return `Đã phân tích ${done}/${total} tệp.${partialText} ${active.length ? `Ghi nhận ${active.length} phát hiện cần xem xét bằng chứng và ngữ cảnh.` : 'Không có phát hiện cần duyệt trong phần đã phân tích.'}${view.budget_stop ? ` ${reasonVi(view.budget_stop)}` : ''}${skipped ? ` Còn ${skipped} tệp chưa được phân tích đầy đủ; chưa thể kết luận về toàn bộ thay đổi.` : !full ? ' Phân tích hoặc bằng chứng chưa đầy đủ.' : ''}`;
}
export function nextStepsVi(view: Session) {
  const { skipped, active, full } = reviewFacts(view);
  if (view.budget_stop)
    return [
      reasonVi(view.budget_stop),
      'Các kết quả và chi phí đã dùng được giữ lại; chạy lại phần thiếu không đặt lại ngân sách.',
    ];
  if (view.status === 'failed')
    return ['Kiểm tra thông báo lỗi trước khi chạy lại một lượt phân tích mới.'];
  if (skipped)
    return [
      'Tách phần thay đổi của các tệp chưa phân tích thành bản vá nhỏ hơn và gửi lại.',
      'Kết quả hiện tại chỉ áp dụng cho phần đã phân tích.',
    ];
  if (!full) return ['Bổ sung ngữ cảnh hoặc bằng chứng trước khi kết luận về toàn bộ thay đổi.'];
  if (active.length && view.status === 'awaiting_review')
    return ['Xem từng phát hiện và quyết định giữ, chỉnh sửa hoặc bỏ qua.'];
  if (active.length)
    return ['Dùng các nhận xét đã giữ để chỉnh sửa mã nguồn; có thể kiểm tra lại sau khi sửa.'];
  return ['Không có phát hiện cần duyệt. Bạn có thể tải báo cáo và tiếp tục công việc.'];
}
export function reportVi(view: Session) {
  const { active, done, total } = reviewFacts(view);
  const lines = [
    '# Báo cáo kiểm tra mã nguồn',
    '',
    `**Phạm vi:** ${view.review_source?.label || 'Bản vá đã gửi'}`,
    '',
    `**Kết luận:** ${verdictNames[view.verdict || ''] || (view.status === 'awaiting_review' ? 'Có phát hiện cần người duyệt xem xét' : 'Chưa có kết luận')}`,
    '',
    '## Tóm tắt',
    summaryVi(view),
    '',
    `- Tệp đã phân tích: ${done}/${total}`,
    `- Phát hiện được giữ: ${active.length}`,
    `- Token đã dùng: ${(view.token_usage.total_tokens || 0).toLocaleString('vi-VN')}`,
    '',
    '## Việc cần làm tiếp theo',
    ...nextStepsVi(view).map((item) => `- ${item}`),
  ];
  if (view.skipped_files?.length)
    lines.push(
      '',
      '## Tệp chưa phân tích',
      ...view.skipped_files.map((item) => `- ${item.file_path}: ${reasonVi(item.reason)}`),
    );
  active.forEach((issue, index) =>
    lines.push(
      '',
      `## Phát hiện ${index + 1}`,
      `- Vị trí: ${issue.file_path}:${issue.line_number}`,
      `- Mức độ: ${severityNames[issue.severity] || 'Tham khảo'}`,
      `- Nội dung: ${issue.description}`,
      `- Gợi ý sửa: ${issue.suggested_fix}`,
      `- Trạng thái: ${reviewStatusNames[issue.review_status || 'proposed'] || 'Đề xuất'}`,
    ),
  );
  const citations = [
    ...new Map(
      active.flatMap((issue) => issue.citations || []).map((item) => [item.rule_id, item]),
    ).values(),
  ];
  if (citations.length)
    lines.push(
      '',
      '## Nguồn đối chiếu',
      ...citations.map((item) => `- ${item.rule_id}: ${item.url}`),
    );
  return lines.join('\n');
}
