import { useEffect, useImperativeHandle, useRef, useState } from 'react';
import {
  Activity,
  ArrowDownToLine,
  ArrowUpRight,
  Check,
  ChevronDown,
  CircleAlert,
  Code2,
  FileCheck2,
  FileText,
  GitPullRequest,
  MessageSquareText,
  Pause,
  Pencil,
  Play,
  ShieldCheck,
  X,
  Zap,
} from 'lucide-react';
import type { FormEvent, Ref } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { api, download, isBusy, statusLabel } from './api';
import type { Citation, FindingEdit, Issue, Session, Trace } from './api';
import { Alert, Spinner } from './components';
import {
  actionNames,
  nodeNames,
  errorVi,
  needsVietnamese,
  nextStepsVi,
  reasonVi,
  reportVi,
  reviewFacts,
  reviewStatusNames,
  severityNames,
  canonicalSeverity,
  summaryVi,
  verdictNames,
} from './presentation';

const roles = [
  { id: 'security', label: 'Bảo mật', detail: 'Bảo mật & phân quyền', icon: ShieldCheck },
  {
    id: 'perf',
    label: 'Hiệu năng và logic',
    detail: 'Hợp đồng dữ liệu, hiệu năng & tài nguyên',
    icon: Zap,
  },
  { id: 'style', label: 'Chất lượng mã', detail: 'Quy chuẩn & chất lượng', icon: Code2 },
  { id: 'test', label: 'Kiểm thử', detail: 'Độ phủ & chất lượng test', icon: FileCheck2 },
];
type Draft = {
  choice: 'accept' | 'edit' | 'dismiss';
  severity?: string;
  description?: string;
  suggested_fix?: string;
  suggestion?: string;
};
const reviewActions = [
  { value: 'local', label: 'Chỉ lưu báo cáo', detail: 'Giữ kết quả trong Reviewdesk.' },
  { value: 'inline', label: 'Đăng comment inline', detail: 'Gắn nhận xét vào từng dòng code.' },
  { value: 'COMMENT', label: 'Gửi nhận xét tổng', detail: 'Gửi nhận xét cho cả PR.' },
  { value: 'REQUEST_CHANGES', label: 'Yêu cầu sửa đổi', detail: 'Gửi review Request changes.' },
  { value: 'APPROVE', label: 'Phê duyệt PR', detail: 'Gửi review Approve lên GitHub.' },
] as const;
type ReviewAction = (typeof reviewActions)[number]['value'];
export type ReviewPanelHandle = { openDecision: () => void };
const maxInlineComments = 10;
const severityOrder = ['critical', 'major', 'minor', 'nit'];
function focusDecision(form: HTMLFormElement | null) {
  form?.focus({ preventScroll: true });
  form?.scrollIntoView({ block: 'start', behavior: 'instant' });
}
function safeReference(url: string) {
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
function References({ items }: { items: Citation[] }) {
  return (
    <div className="references">
      {items.map((source, i) => (
        <details key={`${source.rule_id}-${i}`}>
          <summary>
            <FileText size={14} />
            <span>
              {source.rule_id} <small>Nguồn đối chiếu</small>
            </span>
            <ChevronDown size={14} />
          </summary>
          <p>
            Phát hiện được đối chiếu với tiêu chuẩn {source.rule_id}. Xem tài liệu gốc để kiểm
            chứng.
          </p>
          {safeReference(source.url) && (
            <a href={source.url} target="_blank" rel="noreferrer">
              Đọc tiêu chuẩn gốc
              <ArrowUpRight size={13} />
            </a>
          )}
        </details>
      ))}
    </div>
  );
}
export default function ReviewPanel({
  view: originalView,
  events,
  streamError,
  refresh,
  note,
  setNote,
  login,
  draftEdit,
  ref,
}: {
  view: Session;
  events: Trace[];
  streamError: boolean;
  refresh: (resumed?: boolean) => void;
  note: string;
  setNote: (value: string) => void;
  login?: string;
  draftEdit?: { edit: FindingEdit; key: number } | null;
  ref?: Ref<ReviewPanelHandle>;
}) {
  const [tab, setTab] = useState('findings'),
    [filter, setFilter] = useState('all');
  const [drafts, setDrafts] = useState<Record<number, Draft>>({});
  const [reviewer, setReviewer] = useState(login || 'Người duyệt'),
    [policy, setPolicy] = useState('auto');
  const [reviewAction, setReviewAction] = useState<ReviewAction>('local'),
    [checkEvent, setCheckEvent] = useState('none');
  const [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  const [translations, setTranslations] = useState<
    Record<
      number,
      { description: string; suggested_fix: string; sourceDescription: string; sourceFix: string }
    >
  >({});
  const [translating, setTranslating] = useState(false);
  const [translationTokens, setTranslationTokens] = useState(0);
  const view: Session = {
    ...originalView,
    issues: originalView.issues.map((stored, index) => {
      const issue = { ...stored, severity: canonicalSeverity(stored.severity) };
      const translated = translations[index];
      return translated &&
        translated.sourceDescription === issue.description &&
        translated.sourceFix === (issue.suggested_fix || '')
        ? { ...issue, description: translated.description, suggested_fix: translated.suggested_fix }
        : issue;
    }),
  };
  const needsTranslation = view.issues.some(
    (issue) => needsVietnamese(issue.description) || needsVietnamese(issue.suggested_fix || ''),
  );
  async function translateExisting() {
    setTranslating(true);
    setError('');
    try {
      const response = (await api.action(view.thread_id, 'vietnamese')) as {
        translations: { index: number; description: string; suggested_fix: string }[];
        token_usage?: { total_tokens: number };
      };
      setTranslations(
        Object.fromEntries(
          response.translations.map((item) => [
            item.index,
            {
              ...item,
              sourceDescription: originalView.issues[item.index].description,
              sourceFix: originalView.issues[item.index].suggested_fix || '',
            },
          ]),
        ),
      );
      setTranslationTokens(response.token_usage?.total_tokens || 0);
    } catch (e) {
      setError(errorVi((e as Error).message));
    } finally {
      setTranslating(false);
    }
  }
  const editable =
    view.status === 'awaiting_review' && (view.issues.length > 0 || !!view.github_pr);
  const canRetryIncomplete =
    !view.complete &&
    ['incomplete', 'awaiting_review', 'failed'].includes(view.status) &&
    Object.values(view.file_coverage ?? {}).some((file) => file.coverage_status !== 'full');
  const target = view.github_pr;
  const canPublish = !!target && view.publishing_available;
  const isDecisionTab = editable && !!target && tab === 'decision';
  const activeTab = tab === 'decision' && !isDecisionTab ? 'findings' : tab;
  const kept = view.issues
    .map((issue, index) => ({
      ...issue,
      ...drafts[index],
      choice: drafts[index]?.choice ?? (issue.review_status === 'dismissed' ? 'dismiss' : 'accept'),
    }))
    .filter((issue) => issue.choice !== 'dismiss');
  const inlineCount = Math.min(kept.length, maxInlineComments);
  const inlinePreview = [...kept]
    .sort(
      (first, second) =>
        severityOrder.indexOf(first.severity) - severityOrder.indexOf(second.severity),
    )
    .slice(0, maxInlineComments);
  const majorCount = kept.filter((issue) => ['critical', 'major'].includes(issue.severity)).length;
  const approvalReasons = [
    !view.complete ? 'Phân tích chưa đầy đủ' : '',
    majorCount ? `còn ${majorCount} phát hiện nghiêm trọng hoặc lỗi lớn` : '',
  ].filter(Boolean);
  const willPublish = canPublish && reviewAction !== 'local';
  const reviewEvent = reviewAction === 'local' || reviewAction === 'inline' ? null : reviewAction;
  const willSendCheck = willPublish && checkEvent !== 'none';
  const emptyInline = willPublish && reviewAction === 'inline' && !inlineCount && !willSendCheck;
  const canSubmit =
    editable &&
    !busy &&
    !!reviewer.trim() &&
    !needsTranslation &&
    !emptyInline &&
    (reviewAction === 'local' || canPublish) &&
    !(reviewEvent === 'APPROVE' && approvalReasons.length);
  const form = useRef<HTMLFormElement>(null);
  function openDecision() {
    if (!target || busy) return;
    if (view.can_reopen_pr_review) {
      void action('open-pr-review');
    } else if (editable) {
      if (isDecisionTab) focusDecision(form.current);
      else setTab('decision');
    }
  }
  useImperativeHandle(ref, () => ({ openDecision }));
  useEffect(() => {
    if (isDecisionTab) focusDecision(form.current);
  }, [isDecisionTab]);
  const appliedEdit = useRef(0);
  const lastRevision = useRef(originalView.review_revision);
  useEffect(() => {
    if (lastRevision.current !== originalView.review_revision) {
      setDrafts({});
      setReviewAction('local');
      setCheckEvent('none');
      appliedEdit.current = 0;
      lastRevision.current = originalView.review_revision;
    }
  }, [originalView.review_revision]);
  useEffect(() => {
    if (!draftEdit || !editable || appliedEdit.current === draftEdit.key) return;
    const edit = draftEdit.edit;
    const index = edit.finding_id
      ? originalView.issues.findIndex((issue) => issue.finding_id === edit.finding_id)
      : edit.finding_index;
    if (index < 0 || !originalView.issues[index]) {
      setError('Phát hiện đã thay đổi. Hãy yêu cầu lại đề xuất trước khi điền bản nháp.');
      return;
    }
    appliedEdit.current = draftEdit.key;
    setDrafts((old) => ({
      ...old,
      [index]: {
        ...old[index],
        choice: edit.dismiss ? 'dismiss' : 'edit',
        ...(edit.description ? { description: edit.description } : {}),
        ...(edit.suggested_fix ? { suggested_fix: edit.suggested_fix } : {}),
      },
    }));
    setTab('findings');
  }, [draftEdit, editable, originalView.issues]);
  const { total, done: completed } = reviewFacts(view);
  function update(index: number, change: Partial<Draft>) {
    setDrafts((prev) => ({
      ...prev,
      [index]: {
        ...(prev[index] || {
          choice: 'accept',
          description: view.issues[index].description,
          suggested_fix: view.issues[index].suggested_fix,
        }),
        ...change,
      },
    }));
  }
  async function action(name: string) {
    setBusy(true);
    setError('');
    try {
      await api.action(view.thread_id, name);
      if (name === 'open-pr-review') setTab('decision');
      refresh(name === 'resume' || name === 'retry-missing');
    } catch (e) {
      setError(errorVi((e as Error).message));
    } finally {
      setBusy(false);
    }
  }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!canSubmit) return;
    const updates: unknown[] = [];
    for (const [key, draft] of Object.entries(drafts)) {
      const index = Number(key),
        issue = view.issues[index];
      if (draft.choice === 'dismiss')
        updates.push({ index, finding_id: issue.finding_id, dismiss: true });
      if (draft.choice === 'edit') {
        const description = (draft.description ?? issue.description).trim(),
          suggested_fix = (draft.suggested_fix ?? issue.suggested_fix).trim();
        if (!description || !suggested_fix) {
          setError(`Phát hiện ${index + 1}: điền mô tả và khuyến nghị trước khi gửi.`);
          return;
        }
        const suggestion = draft.suggestion ?? issue.suggestion;
        updates.push({
          index,
          finding_id: issue.finding_id,
          description,
          suggested_fix,
          ...(draft.severity ? { severity: draft.severity } : {}),
          ...(suggestion != null ? { suggestion } : {}),
        });
      }
    }
    setBusy(true);
    setError('');
    try {
      await api.action(view.thread_id, 'decision', {
        action: 'edit',
        reviewer: reviewer.trim(),
        comment: note,
        updates,
        publish_to_github: willPublish,
        github_review: willPublish ? reviewEvent : null,
        github_check: willSendCheck ? checkEvent : null,
        expected_revision: view.review_revision,
        ...(target ? { merge_blocked: policy === 'auto' ? null : policy === 'block' } : {}),
      });
      if (target) setTab('report');
      refresh();
    } catch (e) {
      setError(errorVi((e as Error).message));
    } finally {
      setBusy(false);
    }
  }
  const targetUrl =
    target &&
    `https://github.com/${encodeURIComponent(target.owner)}/${encodeURIComponent(target.repo)}/pull/${target.pr_number}`;
  const selectedAction = reviewActions.find((item) => item.value === reviewAction)!;
  const sendLabel = !target
    ? 'Lưu kết quả kiểm tra'
    : reviewAction === 'inline' && !inlineCount && willSendCheck
      ? 'Gửi trạng thái check'
      : selectedAction.label;
  return (
    <section className="review-panel">
      <div className="review-heading">
        <div>
          <div className="overline">KIỂM TRA MÃ NGUỒN</div>
          <h2>{view.review_source?.label || 'Kiểm tra thay đổi của bạn'}</h2>
        </div>
        <span className={`status-chip ${view.status}`}>
          <span className={isBusy(view.status) ? 'pulse-dot' : 'status-dot'} />
          {statusLabel[view.status] || view.status}
        </span>
      </div>
      <div className="review-stats">
        {view.status === 'awaiting_review' && view.approval_deadline && (
          <p>Hạn chờ duyệt: {new Date(view.approval_deadline).toLocaleString('vi-VN')}</p>
        )}
        <div>
          <span>Tệp hoàn tất đầy đủ</span>
          <strong>
            {completed}
            <small> / {total}</small>
          </strong>
        </div>
        <div>
          <span>Phát hiện</span>
          <strong>{view.issues.length}</strong>
        </div>
        <div>
          <span>Nghiêm trọng</span>
          <strong
            className={view.issues.some((i) => i.severity === 'critical') ? 'critical-ink' : ''}
          >
            {view.issues.filter((i) => i.severity === 'critical').length}
          </strong>
        </div>
        <div>
          <span>Token đã dùng</span>
          <strong>{(view.token_usage.total_tokens || 0).toLocaleString('vi-VN')}</strong>
        </div>
      </div>
      {(editable || view.can_reopen_pr_review) && target && activeTab !== 'decision' && (
        <div className="review-decision-shortcut">
          <div>
            <strong>
              {view.can_reopen_pr_review ? 'Có thể mở duyệt cho PR' : 'PR đang chờ duyệt'}
            </strong>
            <span>{kept.length} phát hiện được giữ lại</span>
          </div>
          <button className="button primary" disabled={busy} onClick={openDecision}>
            <GitPullRequest size={16} /> Mở phần gửi review
          </button>
        </div>
      )}
      {isBusy(view.status) && (
        <div
          className="progress-track"
          role="progressbar"
          aria-label="Tiến độ kiểm tra"
          aria-valuenow={completed}
          aria-valuemin={0}
          aria-valuemax={Math.max(total, 1)}
        >
          <span style={{ width: `${total ? Math.min(completed / total, 1) * 100 : 0}%` }} />
        </div>
      )}
      {view.error && <Alert>{errorVi(view.error)}</Alert>}
      {!!view.budget_stop && (
        <div className="coverage-warning" role="status">
          <CircleAlert size={16} /> {reasonVi(view.budget_stop)}
          <p>Kết quả đã lưu được giữ lại. Các tệp đang chờ chưa được gọi mô hình.</p>
        </div>
      )}
      {!!view.skipped_files?.length && (
        <details className="coverage-warning" open>
          <summary>
            <CircleAlert size={16} />
            {view.skipped_files.length} tệp chưa được phân tích
            <ChevronDown size={14} />
          </summary>
          <p>Kết quả chưa bao phủ toàn bộ thay đổi.</p>
          {view.skipped_files.map((file) => (
            <div key={file.file_path}>
              <code>{file.file_path}</code>
              <span>{reasonVi(file.reason)}</span>
            </div>
          ))}
        </details>
      )}
      <div className="agent-status-strip">
        {roles.map((role) => (
          <span key={role.id}>
            <role.icon size={14} />
            {role.label}
            {isBusy(view.status) ? <span className="tiny-pulse" /> : null}
          </span>
        ))}
        <div className="status-actions">
          {canRetryIncomplete && (
            <button className="text-button" disabled={busy} onClick={() => action('retry-missing')}>
              <Play size={14} />
              Phân tích lại phần thiếu
            </button>
          )}
          {isBusy(view.status) && (
            <button
              className="text-button"
              disabled={busy || view.status === 'pause_requested'}
              onClick={() => action('pause')}
            >
              <Pause size={14} />
              Tạm dừng
            </button>
          )}
          {view.status === 'paused' && (
            <button className="text-button" disabled={busy} onClick={() => action('resume')}>
              <Play size={14} />
              Tiếp tục
            </button>
          )}
        </div>
      </div>
      <nav className="review-tabs" aria-label="Nội dung kiểm tra">
        {[
          { id: 'findings', name: 'Phát hiện', icon: MessageSquareText, count: view.issues.length },
          ...(editable && target
            ? [{ id: 'decision', name: 'Gửi review', icon: GitPullRequest }]
            : []),
          { id: 'timeline', name: 'Hoạt động trợ lý', icon: Activity },
          { id: 'report', name: 'Nguồn & báo cáo', icon: FileText },
        ].map((item) => (
          <button
            className={activeTab === item.id ? 'active' : ''}
            aria-current={activeTab === item.id ? 'true' : undefined}
            key={item.id}
            onClick={() => setTab(item.id)}
          >
            <item.icon size={16} />
            {item.name}
            {item.count !== undefined && <span>{item.count}</span>}
          </button>
        ))}
      </nav>
      {error && !isDecisionTab && <Alert>{errorVi(error)}</Alert>}
      {needsTranslation && (
        <div className="translation-notice">
          <Alert kind="info">
            Phiên cũ có nhận xét chưa bằng tiếng Việt. Chỉ chuyển các nhận xét đã có; không phân
            tích lại mã nguồn.
          </Alert>
          <button
            className="button secondary"
            disabled={translating}
            onClick={() => void translateExisting()}
          >
            {translating ? <Spinner /> : <FileText size={16} />}Hiển thị nhận xét bằng tiếng Việt
          </button>
        </div>
      )}
      {translationTokens > 0 && (
        <p className="translation-cost">
          Chuyển ngôn ngữ đã dùng {translationTokens.toLocaleString('vi-VN')} token; không tính vào
          số token phân tích.
        </p>
      )}
      {activeTab === 'findings' && (
        <div className="findings-area">
          {!!view.issues.length && (
            <div className="findings-toolbar">
              <span>
                {editable
                  ? 'Bạn quyết định điều gì cần sửa.'
                  : 'Phát hiện được lưu trong phiên kiểm tra.'}
              </span>
              <select
                aria-label="Lọc mức độ"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              >
                <option value="all">Tất cả mức độ</option>
                <option value="critical">Nghiêm trọng</option>
                <option value="major">Lỗi lớn</option>
                <option value="minor">Lỗi nhỏ</option>
                <option value="nit">Góp ý nhỏ</option>
              </select>
            </div>
          )}
          {view.issues.map((issue: Issue, index) => {
            if (filter !== 'all' && issue.severity !== filter) return null;
            if (needsVietnamese(issue.description) || needsVietnamese(issue.suggested_fix || ''))
              return (
                <article className="finding" key={index}>
                  <code>
                    {issue.file_path}:{issue.line_number}
                  </code>
                  <p>Nhận xét này cần được chuyển sang tiếng Việt trước khi hiển thị và duyệt.</p>
                </article>
              );
            const draft = drafts[index] || {
              choice: issue.review_status === 'dismissed' ? 'dismiss' : 'accept',
            };
            return (
              <article
                className={`finding ${draft.choice === 'dismiss' ? 'dismissed' : ''}`}
                key={`${issue.file_path}-${index}`}
              >
                <div className="finding-top">
                  <span className={`severity ${issue.severity}`}>
                    <span />
                    {severityNames[issue.severity] || 'Tham khảo'}
                  </span>
                  <code>
                    {issue.file_path}:{issue.line_number}
                  </code>
                  <span className="finding-number">#{index + 1}</span>
                  <span className="finding-confidence">
                    {issue.confidence == null
                      ? 'Chưa có độ tin cậy'
                      : `Độ tin cậy ${Math.round(issue.confidence * 100)}%`}
                  </span>
                </div>
                {draft.choice === 'edit' && editable ? (
                  <div className="edit-fields">
                    <label>
                      Mức độ phát hiện
                      <select
                        aria-label={`Mức độ phát hiện ${index + 1}`}
                        value={draft.severity || issue.severity}
                        onChange={(e) => update(index, { severity: e.target.value })}
                      >
                        {['critical', 'major', 'minor', 'nit'].map((level) => (
                          <option key={level} value={level}>
                            {severityNames[level]}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Mô tả phát hiện
                      <textarea
                        aria-label={`Mô tả phát hiện ${index + 1}`}
                        value={draft.description ?? issue.description}
                        onChange={(e) => update(index, { description: e.target.value })}
                      />
                    </label>
                    <label>
                      Khuyến nghị sửa
                      <textarea
                        aria-label={`Gợi ý sửa phát hiện ${index + 1}`}
                        value={draft.suggested_fix ?? issue.suggested_fix}
                        onChange={(e) => update(index, { suggested_fix: e.target.value })}
                      />
                    </label>
                    <label>
                      Code thay thế dòng {issue.suggestion_line ?? issue.line_number} (giữ đúng thụt
                      dòng)
                      <textarea
                        aria-label={`Code thay thế phát hiện ${index + 1}`}
                        maxLength={16000}
                        value={draft.suggestion ?? issue.suggestion ?? ''}
                        onChange={(e) => update(index, { suggestion: e.target.value })}
                      />
                    </label>
                  </div>
                ) : (
                  <>
                    <h3>{draft.description ?? issue.description}</h3>
                    <p>{draft.suggested_fix ?? issue.suggested_fix}</p>
                  </>
                )}
                {!!issue.citations?.length && <References items={issue.citations} />}
                {!!issue.suggestion && draft.choice !== 'edit' && (
                  <details>
                    <summary>
                      Bản vá đề xuất cho dòng {issue.suggestion_line ?? issue.line_number}
                    </summary>
                    <pre>{issue.suggestion}</pre>
                    <small>
                      {issue.suggestion_status === 'verified'
                        ? 'Đã kiểm tra cú pháp trên snapshot; chưa chạy code.'
                        : issue.suggestion_error ||
                          'Bản vá chưa được kiểm chứng và không được đăng dạng suggestion.'}
                    </small>
                  </details>
                )}
                {!!issue.assumptions?.length && (
                  <div className="coverage-warning">
                    <strong>Điều kiện cần xác minh</strong>
                    {issue.assumptions.map((condition, position) => (
                      <p key={position}>{condition}</p>
                    ))}
                  </div>
                )}
                {!!issue.code_evidence?.length && (
                  <details>
                    <summary>Mã đã đối chiếu cho phát hiện này</summary>
                    {issue.code_evidence.map((source, position) => (
                      <pre key={position}>
                        {source.file_path}:{source.line_number}
                        {'\n'}
                        {source.excerpt}
                      </pre>
                    ))}
                  </details>
                )}
                {editable ? (
                  <div
                    className="finding-decisions"
                    aria-label={`Quyết định cho phát hiện ${index + 1}`}
                  >
                    <button
                      aria-pressed={draft.choice === 'accept'}
                      className={draft.choice === 'accept' ? 'chosen' : ''}
                      onClick={() => update(index, { choice: 'accept' })}
                    >
                      <Check size={14} />
                      Chấp nhận
                    </button>
                    <button
                      aria-pressed={draft.choice === 'edit'}
                      className={draft.choice === 'edit' ? 'chosen' : ''}
                      onClick={() => update(index, { choice: 'edit' })}
                    >
                      <Pencil size={13} />
                      Chỉnh sửa
                    </button>
                    <button
                      aria-pressed={draft.choice === 'dismiss'}
                      className={draft.choice === 'dismiss' ? 'chosen' : ''}
                      onClick={() => update(index, { choice: 'dismiss' })}
                    >
                      <X size={14} />
                      Bỏ qua
                    </button>
                  </div>
                ) : (
                  <span className="reviewed-badge">
                    <FileCheck2 size={13} />
                    {reviewStatusNames[issue.review_status || 'proposed'] || 'Đề xuất'}
                  </span>
                )}
              </article>
            );
          })}
          {!view.issues.length && (
            <div className="empty-findings">
              <span>
                <ShieldCheck size={25} />
              </span>
              <h3>
                {isBusy(view.status)
                  ? 'Các trợ lý đang kiểm tra thay đổi…'
                  : view.status === 'failed'
                    ? 'Chưa có kết quả phân tích'
                    : 'Không có phát hiện được xác minh'}
              </h3>
              <p>
                {isBusy(view.status)
                  ? 'Bạn có thể theo dõi từng bước trong Hoạt động trợ lý.'
                  : summaryVi(view)}
              </p>
            </div>
          )}
          {editable && target && view.issues.length > 0 && (
            <button className="button secondary continue-review" onClick={() => setTab('decision')}>
              Tiếp tục đến gửi review <ArrowUpRight size={16} />
            </button>
          )}
        </div>
      )}
      {editable && (target ? isDecisionTab : activeTab === 'findings') && (
        <div className={target ? 'review-decision-area' : 'findings-area'}>
          <form
            ref={form}
            tabIndex={target ? -1 : undefined}
            aria-label={target ? 'Gửi quyết định cho PR' : undefined}
            className={target ? 'decision-form pr-decision-form' : 'decision-form'}
            onSubmit={submit}
          >
            <div className="decision-heading">
              <FileCheck2 size={19} />
              <div>
                <h3>{target ? 'Gửi quyết định cho PR' : 'Lưu kết quả kiểm tra này?'}</h3>
                {target && targetUrl ? (
                  <a className="review-target" href={targetUrl} target="_blank" rel="noreferrer">
                    {target.owner}/{target.repo} · PR #{target.pr_number} <ArrowUpRight size={13} />
                  </a>
                ) : (
                  <p>Các phát hiện còn lại sẽ được giữ trong báo cáo.</p>
                )}
              </div>
            </div>
            {target && (
              <>
                <div className="decision-counts">
                  <span>
                    <strong>{kept.length}</strong> giữ lại
                  </span>
                  <span>
                    <strong>{view.issues.length - kept.length}</strong> bỏ qua
                  </span>
                  {view.issues.length > 0 && (
                    <button
                      type="button"
                      className="text-button"
                      onClick={() => setTab('findings')}
                    >
                      Sửa nhận xét
                    </button>
                  )}
                </div>
                <fieldset className="review-delivery" disabled={busy}>
                  <legend>Chọn hành động</legend>
                  <div className="review-action-grid">
                    {reviewActions.map(({ value, label, detail }) => (
                      <label className="review-action" key={value}>
                        <input
                          type="radio"
                          name="review-action"
                          value={value}
                          aria-label={label}
                          aria-describedby={
                            value === 'APPROVE' && canPublish && approvalReasons.length
                              ? 'approve-reason'
                              : undefined
                          }
                          checked={reviewAction === value}
                          disabled={
                            (value !== 'local' && !canPublish) ||
                            (value === 'APPROVE' && !!approvalReasons.length)
                          }
                          onChange={() => setReviewAction(value)}
                        />
                        <span>
                          <strong>{label}</strong>
                          <small>{detail}</small>
                        </span>
                      </label>
                    ))}
                  </div>
                </fieldset>
                {!canPublish && (
                  <p className="decision-help">
                    {view.mcp_repo_scope === 'read'
                      ? 'Kho mã này đang được cấp quyền Chỉ đọc (read) trong MCP pr-tools. Bạn vẫn có thể lưu báo cáo trong Reviewdesk, hoặc nâng lên Đọc + Ghi trong mục MCP để gửi lên GitHub.'
                      : 'Phiên này chưa có quyền gửi lên GitHub. Kết nối GitHub và mở lại PR để gửi.'}
                  </p>
                )}
                {canPublish && approvalReasons.length > 0 && (
                  <p className="decision-help" id="approve-reason">
                    <CircleAlert size={15} />
                    <span>
                      Chưa thể phê duyệt PR vì{' '}
                      {approvalReasons.join(' và ').toLocaleLowerCase('vi-VN')}.
                    </span>
                  </p>
                )}
              </>
            )}
            <details className="review-metadata" open={target && reviewEvent ? true : undefined}>
              <summary>
                Tên người duyệt & ghi chú <ChevronDown size={14} />
              </summary>
              <label>
                Người duyệt
                <input
                  required
                  maxLength={100}
                  value={reviewer}
                  placeholder="Tên của bạn"
                  onChange={(e) => setReviewer(e.target.value)}
                />
              </label>
              <label>
                Nhận xét chung
                <textarea
                  placeholder={
                    willPublish && reviewEvent
                      ? 'Nội dung review trên GitHub…'
                      : 'Ghi chú cho báo cáo…'
                  }
                  value={note}
                  maxLength={4000}
                  onChange={(e) => setNote(e.target.value)}
                />
              </label>
            </details>
            {!target && note && <p className="review-note-preview">Ghi chú: {note}</p>}
            {target && (
              <details className="review-metadata review-options">
                <summary>
                  Tùy chọn thêm <ChevronDown size={14} />
                </summary>
                {willPublish && (
                  <label>
                    Trạng thái check trên GitHub
                    <select
                      aria-label="Trạng thái check trên GitHub"
                      value={checkEvent}
                      onChange={(e) => setCheckEvent(e.target.value)}
                    >
                      <option value="none">Không gửi check</option>
                      <option value="failure">Failure — cần sửa trước khi hợp nhất</option>
                      <option value="success">Success — đã được người duyệt xác nhận</option>
                    </select>
                    <small>
                      Check failure chặn merge khi repo đã đặt check code-review-agent là bắt buộc.
                    </small>
                  </label>
                )}
                <label className="pr-recommendation">
                  Khuyến nghị cho yêu cầu hợp nhất
                  <select
                    aria-label="Khuyến nghị cho yêu cầu hợp nhất"
                    value={policy}
                    onChange={(e) => setPolicy(e.target.value)}
                  >
                    <option value="auto">Đánh giá theo các phát hiện còn lại</option>
                    <option value="block">Đề nghị sửa trước khi hợp nhất</option>
                    <option value="allow">Không đề nghị chặn hợp nhất</option>
                  </select>
                  <small>Khuyến nghị này được lưu trong báo cáo nội bộ.</small>
                </label>
              </details>
            )}
            {target && (
              <div className="review-send-preview">
                <div role="status">
                  <strong>{willPublish ? 'Sẽ gửi lên GitHub' : 'Sẽ lưu trong Reviewdesk'}</strong>
                  {willPublish && (
                    <ul>
                      {reviewEvent && <li>{selectedAction.label}</li>}
                      {inlineCount > 0 && (
                        <li>
                          {inlineCount} comment inline
                          {kept.length > inlineCount
                            ? ` · ${kept.length - inlineCount} nhận xét còn lại lưu trong báo cáo`
                            : ''}
                        </li>
                      )}
                      {willSendCheck && (
                        <li>
                          Trạng thái check · {checkEvent === 'failure' ? 'Failure' : 'Success'}
                        </li>
                      )}
                    </ul>
                  )}
                  {emptyInline && <p>Hãy giữ lại ít nhất một nhận xét hoặc chọn hành động khác.</p>}
                </div>
                {willPublish && inlineCount > 0 && (
                  <details className="inline-preview">
                    <summary>
                      Xem comment inline <ChevronDown size={14} />
                    </summary>
                    <ol>
                      {inlinePreview.map((issue, index) => (
                        <li key={issue.finding_id ?? index}>
                          <code>
                            {issue.file_path}:{issue.line_number}
                          </code>
                          <p>
                            {severityNames[issue.severity]} · {issue.description}
                          </p>
                          {issue.suggested_fix && <p>Gợi ý sửa: {issue.suggested_fix}</p>}
                        </li>
                      ))}
                    </ol>
                  </details>
                )}
                {willPublish && (reviewEvent || willSendCheck) && (
                  <p>Review tổng và trạng thái check cần quyền maintainer hoặc admin.</p>
                )}
              </div>
            )}
            {isDecisionTab && error && <Alert>{errorVi(error)}</Alert>}
            <button className="button primary" type="submit" disabled={!canSubmit}>
              {busy ? <Spinner /> : <Check size={16} />}
              {sendLabel}
            </button>
          </form>
        </div>
      )}
      {activeTab === 'timeline' && (
        <div className="timeline-area">
          {streamError && (
            <Alert kind="info">
              Đang kết nối lại luồng hoạt động. Tiến độ kiểm tra vẫn được lưu trên máy chủ.
            </Alert>
          )}
          <div className="timeline-grid">
            {roles.map((role) => {
              const items = events.filter((e) => e.agent_role === role.id && e.event === 'step');
              return (
                <section className="agent-lane" key={role.id}>
                  <div className={`lane-icon ${role.id}`}>
                    <role.icon size={20} />
                  </div>
                  <h3>{role.label}</h3>
                  <p>{role.detail}</p>
                  <div className="lane-events">
                    {!items.length && (
                      <span>
                        {isBusy(view.status)
                          ? 'Chờ bước xử lý đầu tiên…'
                          : 'Chưa có hoạt động được ghi nhận cho trợ lý này.'}
                      </span>
                    )}
                    {items.slice(-12).map((event, i) => (
                      <details key={i}>
                        <summary>
                          <span className="event-dot" />
                          Bước {event.step_number || i + 1}
                          <span>
                            {event.node
                              ? nodeNames[event.node] || 'Xử lý phiên'
                              : event.action
                                ? actionNames[event.action] || 'Kiểm tra ngữ cảnh'
                                : 'Tổng hợp kết quả'}
                          </span>
                        </summary>
                        <p>
                          {event.node
                            ? `${nodeNames[event.node] || 'Xử lý phiên'} — ${event.phase === 'start' ? 'bắt đầu' : event.phase === 'waiting' ? 'đang chờ' : event.phase === 'error' ? 'chưa hoàn tất' : 'đã kết thúc'}${event.duration_ms ? ` (${Math.round(event.duration_ms)} ms)` : ''}`
                            : event.action
                              ? actionNames[event.action] ||
                                'Đã thực hiện một bước phân tích mã nguồn.'
                              : 'Đã tổng hợp kết quả của bước phân tích này.'}
                        </p>
                      </details>
                    ))}
                  </div>
                </section>
              );
            })}
          </div>
        </div>
      )}
      {activeTab === 'report' && (
        <div className="report-area">
          {
            <>
              <h3>Tóm tắt phân tích</h3>
              <p className="report-lead">{summaryVi(view)}</p>
              <h3>Việc cần làm tiếp theo</h3>
              <ul className="report-next-steps">
                {nextStepsVi(view).map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </>
          }
          {view.verdict && (
            <div className="verdict-line">
              <FileCheck2 size={18} />
              Kết luận: <strong>{verdictNames[view.verdict] || 'Chưa có kết luận'}</strong>
            </div>
          )}
          {!!view.published_comments?.length && (
            <Alert kind="info">
              Đã đăng {view.published_comments.length} mục lên GitHub.
              {targetUrl && (
                <>
                  {' '}
                  <a href={targetUrl} target="_blank" rel="noreferrer">
                    Xem trên GitHub
                  </a>
                </>
              )}
            </Alert>
          )}
          {!isBusy(view.status) && view.status !== 'paused' && !needsTranslation && (
            <>
              <button
                className="button secondary"
                onClick={() => download(`bao-cao-${view.thread_id}.md`, reportVi(view))}
              >
                <ArrowDownToLine size={16} />
                Tải báo cáo Markdown
              </button>
              <details className="full-report">
                <summary>
                  Xem báo cáo đầy đủ <ChevronDown size={14} />
                </summary>
                <div className="report-markdown">
                  <Markdown
                    remarkPlugins={[remarkGfm]}
                    skipHtml
                    components={{
                      a: ({ children, href }) => (
                        <a href={href} target="_blank" rel="noreferrer">
                          {children}
                        </a>
                      ),
                      img: ({ alt }) => <span>{alt}</span>,
                    }}
                  >
                    {reportVi(view)}
                  </Markdown>
                </div>
              </details>
            </>
          )}
          <References
            items={[
              ...new Map(
                view.issues
                  .flatMap((issue) => issue.citations || [])
                  .map((source) => [source.rule_id, source]),
              ).values(),
            ]}
          />
          {!view.report && !view.summary && (
            <div className="empty-state">
              Báo cáo sẽ xuất hiện sau khi phân tích và duyệt kết quả.
            </div>
          )}
        </div>
      )}
    </section>
  );
}
