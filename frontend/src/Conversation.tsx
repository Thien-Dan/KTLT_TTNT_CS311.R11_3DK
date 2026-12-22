import { useEffect, useRef, useState } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Check, Code2, FileCode2, Square, ChevronDown } from 'lucide-react';
import { api } from './api';
import type { ChatSnapshot, ChatTurn, Conversation, FindingEdit, Preview } from './api';
import type { ReactNode } from 'react';
import { Spinner } from './components';
import { needsVietnamese, safeReference } from './presentation';

export const activeTurn = (turn: ChatTurn) => ['queued', 'running'].includes(turn.status);

export function useConversation(
  thread: string | null,
  epoch: number,
  changed: () => void,
  failed: (e: unknown) => void,
) {
  const [history, setHistory] = useState<Conversation | null>(null);
  const [loading, setLoading] = useState(false);
  const callbacks = useRef({ changed, failed });
  callbacks.current = { changed, failed };
  const last = useRef('');
  useEffect(() => {
    setHistory(null);
    last.current = '';
  }, [thread]);
  useEffect(() => {
    if (!thread) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    setLoading(true);
    const load = async () => {
      try {
        const data = await api.conversation(thread, controller.signal);
        if (controller.signal.aborted) return;
        setLoading(false);
        setHistory((old) =>
          old && old.snapshot.thread_id === data.snapshot.thread_id && old.turns.length > 30
            ? {
                ...data,
                turns: [...old.turns.filter((t) => t.id < (data.turns[0]?.id || 0)), ...data.turns],
                has_more: old.has_more,
              }
            : data,
        );
        const signature = data.turns.map((t) => `${t.id}:${t.status}`).join(',');
        if (signature !== last.current) {
          last.current = signature;
          callbacks.current.changed();
        }
        if (data.turns.some(activeTurn)) timer = setTimeout(load, 1000);
      } catch (e) {
        if (!controller.signal.aborted) {
          setLoading(false);
          callbacks.current.failed(e);
        }
      }
    };
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [thread, epoch]);
  const loadingOlder = useRef(false);
  async function older() {
    if (!thread || !history?.turns.length || loadingOlder.current) return;
    const requestedThread = thread;
    loadingOlder.current = true;
    try {
      const data = await api.conversation(requestedThread, undefined, history.turns[0].id);
      if (requestedThread !== thread) return;
      setHistory((old) => {
        if (!old || old.snapshot.thread_id !== requestedThread) return old;
        const existing = new Set(old.turns.map((t) => t.id));
        const prepended = data.turns.filter((t) => !existing.has(t.id));
        return { ...old, turns: [...prepended, ...old.turns], has_more: data.has_more };
      });
    } finally {
      loadingOlder.current = false;
    }
  }
  return { history, loading, older };
}

export function Attachment({
  preview,
  snapshot,
  open,
  remove,
}: {
  preview?: Preview;
  snapshot?: ChatSnapshot;
  open: () => void;
  remove?: () => void;
}) {
  const label = preview?.label || snapshot?.source.label;
  return (
    <div className="chat-attachment">
      <button onClick={open} aria-label={`Xem bản thay đổi ${label}`}>
        <span className="attachment-icon">
          <FileCode2 size={21} />
        </span>
        <span>
          <strong>{label}</strong>
          <small>
            {snapshot
              ? `${snapshot.file_count} tệp · ${snapshot.sha256.slice(0, 12)}`
              : 'Đã đính kèm · Chưa gửi phân tích'}
          </small>
        </span>
        <ChevronDown size={15} />
      </button>
      {remove && (
        <button className="text-button" onClick={remove} aria-label="Gỡ bản thay đổi">
          Gỡ
        </button>
      )}
    </div>
  );
}

export default function ConversationMessages({
  history,
  login,
  ask,
  cancel,
  apply,
  editable,
  openSnapshot,
  reviewPanel,
}: {
  history: Conversation;
  login?: string;
  ask: (s: string) => void;
  cancel: (id: number) => void;
  apply: (edit: FindingEdit) => void;
  editable: boolean;
  openSnapshot: () => void;
  reviewPanel?: ReactNode;
}) {
  const [applied, setApplied] = useState<string[]>([]);
  return (
    <div className="chat-turns" aria-live="polite">
      {!history.turns.some((turn) => turn.answer?.system_action === 'review_started') &&
        reviewPanel}
      {history.turns.map((turn, i) => (
        <section className="chat-turn" key={turn.id}>
          <div className="message user">
            <div>
              <div className="message-author">{login || 'Bạn'}</div>
              <div className="message-bubble">{turn.message}</div>
              {i === 0 && !history.has_more && history.snapshot.has_snapshot && (
                <Attachment snapshot={history.snapshot} open={openSnapshot} />
              )}
            </div>
          </div>
          <div className="message assistant">
            <span className="assistant-avatar">
              <Code2 size={18} />
            </span>
            <div className="answer-content">
              <div className="message-author">
                Reviewdesk{' '}
                <small>{turn.intent === 'review' ? '· Điều phối phân tích' : '· Thảo luận'}</small>
              </div>
              {activeTurn(turn) ? (
                <div className="chat-progress">
                  <Spinner />
                  <span>{turn.progress || 'Đang chuẩn bị câu trả lời…'}</span>
                  {turn.intent !== 'review' && (
                    <button className="text-button" onClick={() => cancel(turn.id)}>
                      <Square size={12} /> Dừng
                    </button>
                  )}
                </div>
              ) : turn.status === 'completed' ? (
                <>
                  {turn.answer?.system_action ? (
                    <div className="chat-action">
                      <Check size={16} />
                      {turn.answer.answer}
                    </div>
                  ) : (
                    <div className="chat-markdown">
                      <Markdown
                        remarkPlugins={[remarkGfm]}
                        components={{
                          img: () => null,
                          a: ({ children }) => <span>{children}</span>,
                        }}
                      >
                        {turn.answer?.answer || ''}
                      </Markdown>
                    </div>
                  )}
                  {!!turn.answer?.citations?.length && (
                    <div className="chat-sources">
                      {turn.answer.citations.map((source, j) => (
                        <details key={source.id}>
                          <summary>
                            <FileCode2 size={13} />
                            <span>
                              {j + 1}. {source.title}
                            </span>
                          </summary>
                          {source.snapshot_sha256 && (
                            <small>Bản thay đổi {source.snapshot_sha256.slice(0, 12)}</small>
                          )}
                          {source.kind === 'diff' ? (
                            <pre>{source.excerpt}</pre>
                          ) : source.kind === 'standard' ? (
                            <p>
                              Tiêu chuẩn đối chiếu: {source.title}. Xem nguồn gốc để kiểm chứng.
                            </p>
                          ) : source.kind === 'finding' && needsVietnamese(source.excerpt) ? (
                            <p>
                              Nguồn là phát hiện đã lưu. Xem nội dung tiếng Việt trong phần kết quả
                              phân tích.
                            </p>
                          ) : (
                            <p>{source.excerpt}</p>
                          )}
                          {source.kind === 'standard' && safeReference(source.url) && (
                            <a href={source.url} target="_blank" rel="noreferrer">
                              Đọc tiêu chuẩn gốc ↗
                            </a>
                          )}
                        </details>
                      ))}
                    </div>
                  )}
                  {!!turn.answer?.suggested_edits?.length && (
                    <div className="chat-proposals">
                      <strong>Đề xuất cho bản nháp duyệt</strong>
                      <p>
                        Chỉ điền vào biểu mẫu khi bạn chọn. Chưa lưu quyết định hoặc đăng GitHub.
                      </p>
                      {turn.answer.suggested_edits.map((edit, j) => {
                        const key = `${turn.id}:${j}`;
                        return (
                          <div key={key}>
                            <span>
                              Phát hiện #{edit.finding_index + 1}
                              {edit.dismiss ? ' · Đề nghị bỏ qua' : ''}
                            </span>
                            <p>{edit.description}</p>
                            <pre>{edit.suggested_fix}</pre>
                            <button
                              className="button secondary"
                              disabled={!editable || applied.includes(key)}
                              onClick={() => {
                                apply(edit);
                                setApplied((old) => [...old, key]);
                              }}
                            >
                              {applied.includes(key)
                                ? 'Đã điền vào bản nháp'
                                : 'Điền vào bản nháp duyệt'}
                            </button>
                          </div>
                        );
                      })}
                      {!editable && (
                        <small>Phiên hiện không chờ duyệt; đề xuất chỉ để tham khảo.</small>
                      )}
                    </div>
                  )}
                  {!!turn.answer?.token_usage?.total_tokens && (
                    <div className="chat-usage">
                      Lượt trao đổi: {turn.answer.token_usage.total_tokens.toLocaleString('vi-VN')}{' '}
                      token
                    </div>
                  )}
                  {!!turn.answer?.suggestions?.length && (
                    <div className="followup-chips">
                      {turn.answer.suggestions.map((s) => (
                        <button key={s} onClick={() => ask(s)}>
                          {s}
                        </button>
                      ))}
                    </div>
                  )}
                </>
              ) : (
                <div className="chat-failed">
                  <p>
                    {turn.error?.replace(/^\[[a-z_]+\]\s*/, '') ||
                      'Lượt trả lời đã bị gián đoạn. Bạn có thể gửi lại câu hỏi.'}
                  </p>
                  <button className="text-button" onClick={() => ask(turn.message)}>
                    Soạn lại câu hỏi
                  </button>
                </div>
              )}
            </div>
          </div>
          {turn.answer?.system_action === 'review_started' && reviewPanel}
        </section>
      ))}
    </div>
  );
}
