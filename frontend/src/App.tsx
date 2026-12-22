import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ArrowRight,
  ArrowUp,
  ChevronDown,
  Code2,
  FileCode2,
  GitBranch,
  GitFork as Github,
  GitPullRequest,
  HelpCircle,
  History,
  Layers3,
  LockKeyhole,
  Menu,
  MessageSquare,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  Paperclip,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
  Zap,
} from 'lucide-react';
import {
  api,
  APIError,
  expireConnection,
  hasCredential,
  isBusy,
  patchPreview,
  parsePrUrl,
  saveConnection,
  statusLabel,
  storedConnection,
  traceStream,
} from './api';
import type {
  ChatMode,
  Connection,
  ConnectionStatus,
  FindingEdit,
  Preview,
  Session,
  Summary,
  Trace,
} from './api';
import ConversationMessages, { Attachment, activeTurn, useConversation } from './Conversation';
import {
  Alert,
  Brand,
  ConnectDialog,
  MCPPanel,
  Modal,
  readPatch,
  RepoPicker,
  Spinner,
} from './components';
import ReviewPanel from './ReviewPanel';
import type { ReviewPanelHandle } from './ReviewPanel';
import { errorVi } from './presentation';

type Dialog = 'connect' | 'repo' | 'help' | 'mcp' | null;
const errorMessage = (error: unknown) =>
  error instanceof Error ? errorVi(error.message) : 'Đã xảy ra lỗi. Hãy thử lại.';

export default function App() {
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem('reviewdesk.sidebar') === 'collapsed',
  );
  const [mobileOpen, setMobileOpen] = useState(false),
    [dialog, setDialog] = useState<Dialog>(null);
  const [connection, setConnection] = useState<Connection | null>(storedConnection);
  const [connectionStatus, setConnectionStatus] = useState<ConnectionStatus>(() =>
    storedConnection() ? 'checking' : 'disconnected',
  );
  const [connectionEpoch, setConnectionEpoch] = useState(0);
  const isConnected = connectionStatus === 'connected' && !!connection;
  const workspaceReady = connectionStatus === 'connected' || connectionStatus === 'disconnected';
  const [online, setOnline] = useState<boolean | null>(null),
    [sessions, setSessions] = useState<Summary[]>([]),
    [historySearch, setHistorySearch] = useState('');
  const [prToolsEnabled, setPrToolsEnabled] = useState(false);
  const [thread, setThread] = useState<string | null>(() =>
    sessionStorage.getItem('reviewdesk.active'),
  );
  const [view, setView] = useState<Session | null>(null),
    [preview, setPreview] = useState<Preview | null>(null);
  const [text, setText] = useState(''),
    [note, setNote] = useState('');
  const [mode, setMode] = useState<ChatMode>('auto');
  const [chatEpoch, setChatEpoch] = useState(0);
  const [draftEdit, setDraftEdit] = useState<{ edit: FindingEdit; key: number } | null>(null);
  const [snapshotPreview, setSnapshotPreview] = useState<Preview | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState('');
  const pendingSend = useRef<{
    thread: string;
    request: string;
    message: string;
    mode: ChatMode;
  } | null>(null);
  const prepareId = useRef<string | null>(null);
  const followTail = useRef(true);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [refreshEpoch, setRefreshEpoch] = useState(0),
    [streamEpoch, setStreamEpoch] = useState(0);
  const [events, setEvents] = useState<Trace[]>([]),
    [streamError, setStreamError] = useState(false);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const textarea = useRef<HTMLTextAreaElement>(null),
    fileInput = useRef<HTMLInputElement>(null),
    scrollEnd = useRef<HTMLDivElement>(null);
  const reviewPanelRef = useRef<ReviewPanelHandle>(null);
  const cursor = useRef({ thread: '', value: '' });
  const closeDialog = useCallback(() => setDialog(null), []);
  const closeDelete = useCallback(() => {
    if (!busy) setDeleteTarget(null);
  }, [busy]);
  const refreshSessions = useCallback(async () => {
    if (storedConnection()?.expired) return;
    const account = storedConnection()?.id;
    try {
      const rows = await api.sessions();
      if (account === storedConnection()?.id) setSessions(rows);
    } catch (e) {
      if (account === storedConnection()?.id) setError(errorMessage(e));
    }
  }, []);
  useEffect(() => {
    let alive = true;
    const health = () =>
      api
        .health()
        .then((status) => {
          if (alive) {
            setOnline(true);
            setPrToolsEnabled(!!status.pr_tools_enabled);
          }
        })
        .catch(() => {
          if (alive) setOnline(false);
        });
    health();
    const timer = setInterval(health, 30_000);
    const expired = () => {
      const current = storedConnection();
      setConnection(current);
      setConnectionStatus(current ? 'expired' : 'disconnected');
      setError('Kết nối GitHub đã hết hạn. Kết nối lại để mở workspace của bạn.');
      setDialog('connect');
    };
    window.addEventListener('reviewdesk:expired', expired);
    return () => {
      alive = false;
      clearInterval(timer);
      window.removeEventListener('reviewdesk:expired', expired);
    };
  }, [refreshSessions]);
  useEffect(() => {
    const expected = storedConnection();
    const controller = new AbortController();
    if (!expected) {
      setConnection(null);
      setConnectionStatus('disconnected');
      void refreshSessions();
      return;
    }
    setConnection(expected);
    if (expected.expired) {
      setConnectionStatus('expired');
      setDialog('connect');
      setError('Phiên kết nối GitHub đã hết hạn. Nhập mã truy cập mới để tiếp tục.');
      return;
    }
    setConnectionStatus('checking');
    void api
      .connection(AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]))
      .then((result) => {
        if (controller.signal.aborted || expected.id !== storedConnection()?.id) return;
        if (!result.connected || !result.login) {
          expireConnection(expected.id);
          return;
        }
        const verified = { id: expected.id, login: result.login };
        saveConnection(verified);
        setConnection(verified);
        setConnectionStatus('connected');
        setError('');
        void refreshSessions();
      })
      .catch((e) => {
        if (controller.signal.aborted || expected.id !== storedConnection()?.id) return;
        if (e instanceof APIError && e.status === 401) {
          setConnection(storedConnection());
          setConnectionStatus('expired');
          setDialog('connect');
        } else {
          setConnectionStatus('unavailable');
          setError(
            'Chưa kiểm tra được kết nối GitHub. Máy chủ có thể đang tạm gián đoạn; hãy thử kiểm tra lại kết nối.',
          );
        }
      });
    return () => controller.abort();
  }, [connectionEpoch, refreshSessions]);
  useEffect(() => {
    localStorage.setItem('reviewdesk.sidebar', collapsed ? 'collapsed' : 'open');
  }, [collapsed]);
  useEffect(() => {
    if (thread) sessionStorage.setItem('reviewdesk.active', thread);
    else sessionStorage.removeItem('reviewdesk.active');
  }, [thread]);
  useEffect(() => {
    if (!thread || !workspaceReady) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        let next = await api.session(thread, controller.signal);
        if (next.status === 'awaiting_review' && next.issues.length === 0 && !next.github_pr) {
          await api.action(thread, 'finish-empty');
          next = await api.session(thread, controller.signal);
        }
        if (controller.signal.aborted) return;
        setView(next);
        if (next.review_source?.label)
          setLabels((prev) => ({ ...prev, [thread]: next.review_source!.label! }));
        if (isBusy(next.status)) timer = setTimeout(load, 2000);
        else void refreshSessions();
      } catch (e) {
        if (!controller.signal.aborted) {
          setError(errorMessage(e));
        }
      }
    };
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [thread, refreshEpoch, refreshSessions, workspaceReady]);
  useEffect(() => {
    if (!thread || !workspaceReady || !view || view.status === 'draft') {
      cursor.current = { thread: '', value: '' };
      setEvents([]);
      return;
    }
    if (cursor.current.thread !== thread) {
      cursor.current = { thread, value: '' };
      setEvents([]);
    }
    const controller = new AbortController();
    setStreamError(false);
    void traceStream(
      thread,
      controller.signal,
      (event) => {
        setEvents((items) => [...items, event].slice(-300));
        if (event.event === 'status') setRefreshEpoch((value) => value + 1);
      },
      setStreamError,
      cursor.current,
    );
    return () => controller.abort();
  }, [thread, streamEpoch, view?.status, workspaceReady]);
  useEffect(() => {
    if (textarea.current) {
      textarea.current.style.height = 'auto';
      textarea.current.style.height = `${Math.min(textarea.current.scrollHeight, 170)}px`;
    }
  }, [text]);
  useEffect(() => {
    scrollEnd.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [preview, thread]);

  function newReview() {
    if (busy) return;
    clearReview();
  }
  function clearReview() {
    cursor.current = { thread: '', value: '' };
    setEvents([]);
    setThread(null);
    setView(null);

    setPreview(null);
    setText('');

    setNote('');
    setError('');
    setMobileOpen(false);
    prepareId.current = null;
    pendingSend.current = null;
    setDraftEdit(null);
    setMode('auto');
    setDeleteTarget(null);
    setSnapshotPreview(null);
    requestAnimationFrame(() => textarea.current?.focus());
  }
  async function deleteSession() {
    if (!deleteTarget || busy) return;
    const id = deleteTarget;
    setBusy(true);
    setDeleteError('');
    try {
      await api.deleteSession(id);
      setSessions((items) => items.filter((item) => item.thread_id !== id));
      setLabels((old) => {
        const next = { ...old };
        delete next[id];
        return next;
      });
      if (thread === id) clearReview();
      setDeleteTarget(null);
      void refreshSessions();
    } catch (e) {
      setDeleteError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  function resetAccount(value: Connection | null) {
    setConnectionStatus(value ? 'connected' : 'disconnected');
    if (value && connection?.login === value.login) {
      setConnection(value);
      setDialog(null);
      setError('');
      setRefreshEpoch((epoch) => epoch + 1);
      setStreamEpoch((epoch) => epoch + 1);
      setChatEpoch((epoch) => epoch + 1);
      void refreshSessions();
      return;
    }
    clearReview();
    setConnection(value);
    setSessions([]);
    setLabels({});
    setDialog(null);
    void refreshSessions();
  }
  async function run(task: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await task();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  const {
    history: chat,
    loading: chatLoading,
    older,
  } = useConversation(
    workspaceReady ? thread : null,
    chatEpoch,
    () => {
      setRefreshEpoch((v) => v + 1);
      void refreshSessions();
    },
    (e) => setError(errorMessage(e)),
  );
  const answering = !!chat?.turns.some(activeTurn);
  useEffect(() => {
    if (!followTail.current) return;
    const frame = requestAnimationFrame(() => {
      if (followTail.current)
        scrollEnd.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
    });
    return () => cancelAnimationFrame(frame);
  }, [chat?.turns.length, chat?.turns.at(-1)?.status]);
  function choosePreview(value: Preview) {
    setThread(null);
    setView(null);
    setPreview(value);
    setDialog(null);
    setError('');
    prepareId.current = null;
    pendingSend.current = null;
    setDraftEdit(null);
    setMode('auto');
    requestAnimationFrame(() => textarea.current?.focus());
  }
  async function showSnapshot() {
    if (preview) {
      setSnapshotPreview(preview);
      return;
    }
    if (!thread) return;
    await run(async () => {
      const snap = await api.snapshot(thread);
      setSnapshotPreview({ diff: snap.diff, sha256: snap.sha256, label: snap.source.label });
    });
  }
  async function send() {
    const value = text.trim();
    if (!value || busy || answering) return;
    if (hasCredential(value)) {
      setError('Không gửi khóa truy cập trong chat. Dùng ô Kết nối GitHub cho mã GitHub.');
      return;
    }
    if (!thread) {
      const target = parsePrUrl(value);
      if (target) {
        await run(async () => {
          choosePreview(await api.preview(target));
          setText('');
        });
        return;
      }
      if (value.startsWith('diff --git ')) {
        await run(async () => {
          choosePreview(await patchPreview(value));
          setText('');
        });
        return;
      }
    }
    if (value.length > 6000) {
      setError('Câu hỏi tối đa 6.000 ký tự. Với mã nguồn dài, hãy đính kèm bản vá.');
      return;
    }
    followTail.current = true;
    await run(async () => {
      let id = thread;
      if (!id) {
        prepareId.current ||= `review-${crypto.randomUUID()}`;
        const prepared = await api.prepare(prepareId.current, preview);
        id = prepared.thread_id;
        setLabels((old) => ({ ...old, [id!]: prepared.source.label }));
        setThread(id);
        setPreview(null);
      }
      const old = pendingSend.current;
      const job =
        old && old.thread === id && old.message === value && old.mode === mode
          ? old
          : { thread: id, request: crypto.randomUUID(), message: value, mode };
      pendingSend.current = job;
      await api.message(id, value, job.request, mode);
      pendingSend.current = null;
      setMode('auto');
      setText('');
      setChatEpoch((v) => v + 1);
      setRefreshEpoch((v) => v + 1);
      void refreshSessions();
    });
  }
  async function attach(file: File) {
    await run(async () => {
      const value = await patchPreview(await readPatch(file));
      choosePreview({ ...value, label: file.name });
    });
  }
  function openRepo() {
    setDialog(isConnected ? 'repo' : 'connect');
  }
  function openThread(id: string) {
    if (busy) return;
    cursor.current = { thread: '', value: '' };
    setEvents([]);
    setMode('auto');
    setThread(id);
    setView(null);
    setText('');
    pendingSend.current = null;
    prepareId.current = null;
    setDraftEdit(null);

    setPreview(null);
    setNote('');
    setError('');
    setMobileOpen(false);
    setRefreshEpoch((value) => value + 1);
  }
  const waiting = workspaceReady && !!thread && !view;
  const composerDisabled =
    busy || !workspaceReady || waiting || answering || (!!thread && chatLoading);
  const pendingReview =
    workspaceReady &&
    view?.thread_id === thread &&
    (view?.status === 'awaiting_review' || view?.can_reopen_pr_review)
      ? view.github_pr
      : null;
  const empty = !thread && !preview;
  const filteredSessions = sessions.filter((item) =>
    `${labels[item.thread_id] || ''} ${item.thread_id}`
      .toLowerCase()
      .includes(historySearch.toLowerCase()),
  );

  const reviewPanel = view && view.status !== 'draft' && (
    <ReviewPanel
      key={view.thread_id}
      ref={reviewPanelRef}
      view={view}
      draftEdit={draftEdit}
      events={events}
      streamError={streamError}
      note={note}
      setNote={setNote}
      login={connection?.login}
      refresh={(resumed) => {
        setRefreshEpoch((value) => value + 1);
        if (resumed) setStreamEpoch((value) => value + 1);
        void refreshSessions();
      }}
    />
  );
  return (
    <div
      className={`app-shell ${collapsed ? 'sidebar-collapsed' : ''} ${mobileOpen ? 'mobile-nav-open' : ''}`}
    >
      <button
        className="mobile-overlay"
        tabIndex={mobileOpen ? 0 : -1}
        aria-label="Đóng thanh bên"
        onClick={() => setMobileOpen(false)}
      />
      <aside className="sidebar" aria-label="Thanh bên">
        <div className="sidebar-top">
          <Brand />
          <button
            className="icon-button collapse-button"
            aria-label={collapsed ? 'Mở rộng thanh bên' : 'Thu gọn thanh bên'}
            title={collapsed ? 'Mở rộng thanh bên' : 'Thu gọn thanh bên'}
            onClick={() => setCollapsed(!collapsed)}
          >
            {collapsed ? <PanelLeftOpen size={19} /> : <PanelLeftClose size={19} />}
          </button>
          <button
            className="icon-button mobile-close"
            aria-label="Đóng menu"
            onClick={() => setMobileOpen(false)}
          >
            <X size={20} />
          </button>
        </div>
        <div className="workspace-switch">
          <span className="workspace-icon">
            <Layers3 size={17} />
          </span>
          <span className="sidebar-label">
            <strong>Không gian làm việc</strong>
            <small>Trợ lý kiểm tra mã nguồn</small>
          </span>
        </div>
        <button
          className="new-chat-button"
          onClick={newReview}
          disabled={busy}
          aria-label="Lượt kiểm tra mới"
          title="Lượt kiểm tra mới"
        >
          <Plus size={19} />
          <span className="sidebar-label">Lượt kiểm tra mới</span>
          <span className="key-hint sidebar-label" aria-hidden="true">
            ↗
          </span>
        </button>
        <div className="sidebar-section-title">
          <span className="sidebar-label">CUỘC TRÒ CHUYỆN</span>
          <button
            className="icon-button"
            title="Làm mới lịch sử"
            aria-label="Làm mới lịch sử"
            onClick={() => void refreshSessions()}
          >
            <RefreshCw size={13} />
          </button>
        </div>
        <div className="history-search sidebar-label">
          <Search size={14} />
          <input
            aria-label="Tìm lượt kiểm tra"
            placeholder="Tìm lượt kiểm tra…"
            value={historySearch}
            onChange={(e) => setHistorySearch(e.target.value)}
          />
        </div>
        <nav className="history-list" aria-label="Lịch sử kiểm tra">
          {filteredSessions.map((item) => (
            <div className="history-row" key={item.thread_id}>
              <button
                className={`history-item ${thread === item.thread_id ? 'active' : ''}`}
                onClick={() => openThread(item.thread_id)}
                title={`${labels[item.thread_id] || item.thread_id} · ${statusLabel[item.status] || item.status}`}
                disabled={busy}
              >
                <MessageSquare size={16} />
                <span className="sidebar-label">
                  <strong>
                    {labels[item.thread_id] ||
                      `Kiểm tra ${item.thread_id.replace('review-', '').slice(0, 8)}`}
                  </strong>
                  <small>{statusLabel[item.status] || item.status}</small>
                </span>
                <span className={`history-status sidebar-label ${item.status}`} />
              </button>
              <button
                className="icon-button history-delete sidebar-label"
                aria-label={`Xóa phiên ${labels[item.thread_id] || item.thread_id}`}
                title={isBusy(item.status) ? 'Chờ phân tích dừng trước khi xóa' : 'Xóa phiên'}
                disabled={busy || isBusy(item.status) || (item.thread_id === thread && answering)}
                onClick={() => {
                  setDeleteError('');
                  setDeleteTarget(item.thread_id);
                }}
              >
                <Trash2 size={14} />
              </button>
            </div>
          ))}
          {!filteredSessions.length && (
            <div className="history-empty sidebar-label">
              <History size={21} />
              <p>{historySearch ? 'Chưa tìm thấy lượt kiểm tra.' : 'Lịch sử kiểm tra sẽ ở đây.'}</p>
            </div>
          )}
        </nav>
        <div className="sidebar-bottom">
          <div className="sidebar-tip sidebar-label">
            <Sparkles size={17} />
            <div>
              <strong>Bốn góc nhìn. Một quyết định.</strong>
              <p>Bảo mật, Hiệu năng, Chất lượng mã và Kiểm thử cùng kiểm tra thay đổi của bạn.</p>
            </div>
          </div>
          <button
            className={`github-account ${isConnected ? 'connected' : ''}`}
            onClick={() => setDialog('connect')}
            disabled={busy}
            title={connection ? `GitHub · @${connection.login}` : 'Kết nối GitHub'}
          >
            <span className="github-avatar">
              <Github size={20} />
              {isConnected && <i />}
            </span>
            <span className="sidebar-label">
              <strong>{connection ? `@${connection.login}` : 'Kết nối GitHub'}</strong>
              <small>
                {isConnected
                  ? 'Không gian làm việc đã kết nối'
                  : connectionStatus === 'checking'
                    ? 'Đang kiểm tra kết nối…'
                    : connectionStatus === 'expired'
                      ? 'Phiên đã hết hạn · Nhập lại mã'
                      : connectionStatus === 'unavailable'
                        ? 'Chưa xác minh được kết nối'
                        : 'Chọn kho mã của bạn để kiểm tra'}
              </small>
            </span>
            <MoreHorizontal className="sidebar-label" size={17} />
          </button>
        </div>
      </aside>
      <main
        className="main-shell"
        onDragOver={(e) => e.preventDefault()}
        onDrop={(e) => {
          e.preventDefault();
          e.stopPropagation();
          if (!thread && !busy && e.dataTransfer.files[0]) void attach(e.dataTransfer.files[0]);
        }}
      >
        <header className="topbar">
          <div className="topbar-left">
            <button
              className="icon-button mobile-menu"
              aria-label="Mở thanh bên"
              onClick={() => setMobileOpen(true)}
            >
              <Menu size={21} />
            </button>
            <span className="breadcrumb-label">Không gian làm việc</span>
            <span className="breadcrumb-slash">/</span>
            <strong>Kiểm tra mã nguồn</strong>
            <span
              className={`workspace-pill ${online === false ? 'offline' : online === null ? 'checking' : ''}`}
            >
              <span />
              {online === null
                ? 'Đang kết nối'
                : online
                  ? 'Máy chủ đã kết nối'
                  : 'Chưa kết nối máy chủ'}
            </span>
          </div>
          <div className="topbar-actions">
            {prToolsEnabled && (
              <button className="topbar-mcp" onClick={() => setDialog('mcp')}>
                <Layers3 size={14} aria-hidden="true" /> MCP
              </button>
            )}
            <button className="topbar-github" onClick={() => setDialog('connect')} disabled={busy}>
              <Github size={16} />
              <span>
                {isConnected
                  ? connection!.login
                  : connectionStatus === 'checking'
                    ? 'Đang kiểm tra GitHub…'
                    : 'Kết nối GitHub'}
              </span>
              {isConnected && <span className="online-dot" />}
            </button>
            <span className="topbar-divider" />
            <button
              className="icon-button"
              aria-label="Hướng dẫn sử dụng"
              onClick={() => setDialog('help')}
            >
              <HelpCircle size={19} />
            </button>
          </div>
        </header>
        <div
          className={`conversation-scroll ${empty ? 'welcome-scroll' : ''}`}
          onScroll={(e) => {
            const el = e.currentTarget;
            followTail.current = el.scrollHeight - el.scrollTop - el.clientHeight < 150;
          }}
        >
          <div className="conversation-content">
            {error && (
              <div className="global-error">
                <Alert>{error}</Alert>
                <button
                  className="icon-button"
                  aria-label="Đóng thông báo"
                  onClick={() => setError('')}
                >
                  <X size={16} />
                </button>
              </div>
            )}
            {online === false && !error && (
              <Alert kind="warning">
                Máy chủ chưa kết nối. Bạn vẫn có thể chuẩn bị bản vá; bật máy chủ rồi thử lại để bắt
                đầu phân tích.
              </Alert>
            )}
            {connectionStatus === 'checking' && (
              <div className="loading-review" role="status">
                <Spinner />
                Đang khôi phục kết nối GitHub…
              </div>
            )}
            {connectionStatus === 'expired' && dialog !== 'connect' && (
              <Alert kind="warning">
                Phiên kết nối GitHub đã hết hạn.{' '}
                <button className="text-button" onClick={() => setDialog('connect')}>
                  Kết nối lại GitHub
                </button>
              </Alert>
            )}
            {connectionStatus === 'unavailable' && (
              <button className="text-button" onClick={() => setConnectionEpoch((v) => v + 1)}>
                Kiểm tra lại kết nối GitHub
              </button>
            )}
            {empty && (
              <section className="welcome">
                <div className="welcome-emblem">
                  <Code2 size={31} />
                  <span className="emblem-spark">
                    <Sparkles size={13} />
                  </span>
                </div>
                <div className="welcome-eyebrow">
                  <span />
                  ĐỒNG HÀNH CÙNG BẠN KIỂM TRA MÃ NGUỒN.
                </div>
                <h1>
                  Một góc nhìn mới
                  <br />
                  cho <em>code của bạn.</em>
                </h1>
                <p>
                  Từ một thay đổi nhỏ đến một pull request lớn.
                  <br className="desktop-break" /> Cùng các trợ lý tìm vấn đề, hiểu nguyên nhân và
                  duyệt tự tin hơn.
                </p>
                <div className="specialist-pills">
                  <span>
                    <ShieldCheck size={14} />
                    Bảo mật
                  </span>
                  <span>
                    <Zap size={14} />
                    Hiệu năng
                  </span>
                  <span>
                    <Code2 size={14} />
                    Chất lượng mã
                  </span>
                  <span>
                    <Sparkles size={14} />
                    Kiểm thử
                  </span>
                </div>
                <div className="welcome-actions">
                  <button onClick={openRepo}>
                    <span className="action-tile-icon">
                      <Github size={21} />
                    </span>
                    <strong>Chọn từ GitHub</strong>
                    <small>Kho mã, yêu cầu hợp nhất hoặc bản ghi thay đổi</small>
                    <ArrowRight size={16} />
                  </button>
                  <button onClick={() => fileInput.current?.click()}>
                    <span className="action-tile-icon lilac">
                      <FileCode2 size={21} />
                    </span>
                    <strong>Đính kèm bản vá</strong>
                    <small>Thả một tệp .diff hoặc .patch</small>
                    <ArrowRight size={16} />
                  </button>
                </div>
                <div className="welcome-note">
                  <LockKeyhole size={12} />
                  Bạn kiểm soát đầu vào và quyết định cuối cùng.
                </div>
              </section>
            )}
            {!empty && (
              <div className="conversation-label">
                <span className="conversation-bullet" />
                {thread ? labels[thread] || 'Lượt kiểm tra của bạn' : 'Cuộc trò chuyện mới'}
                <span>{thread ? thread : 'Bản nháp'}</span>
              </div>
            )}
            {preview && (
              <div className="pending-snapshot">
                <Attachment
                  preview={preview}
                  open={() => setSnapshotPreview(preview)}
                  remove={() => {
                    setPreview(null);
                    prepareId.current = null;
                  }}
                />
                <p>
                  Bản thay đổi đã sẵn sàng. Nhập câu hỏi hoặc yêu cầu của bạn bên dưới để bắt đầu.
                </p>
              </div>
            )}
            {chat?.has_more && (
              <button
                className="text-button"
                onClick={() => void older().catch((e) => setError(errorMessage(e)))}
              >
                Xem trao đổi trước
              </button>
            )}
            {chat && (
              <ConversationMessages
                key={thread}
                history={chat}
                reviewPanel={reviewPanel}
                login={connection?.login}
                ask={(value) => {
                  setText(value);
                  textarea.current?.focus();
                }}
                cancel={(id) => {
                  if (thread)
                    void run(async () => {
                      await api.cancelMessage(thread, id);
                      setChatEpoch((v) => v + 1);
                    });
                }}
                editable={view?.status === 'awaiting_review'}
                apply={(edit) => setDraftEdit({ edit, key: Date.now() })}
                openSnapshot={() => void showSnapshot()}
              />
            )}
            {!chat && reviewPanel}
            {thread && chat && chat.turns.length === 0 && (
              <div className="chat-empty-session">
                Bạn có thể hỏi về bản thay đổi, thảo luận phát hiện hoặc yêu cầu phân tích toàn bộ.
              </div>
            )}
            {waiting && (
              <div className="loading-review">
                <Spinner />
                <span>Đang mở phiên kiểm tra…</span>
                <button
                  className="text-button"
                  onClick={() => setRefreshEpoch((value) => value + 1)}
                >
                  Thử lại
                </button>
              </div>
            )}
            {busy && (
              <div className="working-indicator">
                <Spinner />
                Đang chuẩn bị thay đổi của bạn…
              </div>
            )}
            <div ref={scrollEnd} />
          </div>
        </div>
        <div className="composer-dock">
          <div className="composer-container">
            {pendingReview && (
              <div className="composer-review-shortcut">
                <span>
                  <GitPullRequest size={16} aria-hidden="true" />
                  PR #{pendingReview.pr_number}{' '}
                  {view?.can_reopen_pr_review ? 'có thể mở duyệt' : 'đang chờ duyệt'}
                </span>
                <button
                  className="button primary"
                  type="button"
                  onClick={() => {
                    followTail.current = false;
                    reviewPanelRef.current?.openDecision();
                  }}
                >
                  Đến phần duyệt <ArrowRight size={15} aria-hidden="true" />
                </button>
              </div>
            )}
            <div
              className={`composer ${composerDisabled ? 'disabled' : ''}`}
              onDragOver={(e) => {
                if (!thread && !busy) e.preventDefault();
              }}
              onDrop={(e) => {
                e.preventDefault();
                e.stopPropagation();
                if (!thread && !busy && e.dataTransfer.files[0])
                  void attach(e.dataTransfer.files[0]);
              }}
            >
              {thread && chat?.snapshot.has_snapshot && (
                <button className="composer-context" onClick={() => void showSnapshot()}>
                  <FileCode2 size={14} />
                  {chat.snapshot.source.label}
                  <small>{chat.snapshot.sha256.slice(0, 8)}</small>
                </button>
              )}
              <textarea
                ref={textarea}
                aria-label="Tin nhắn kiểm tra"
                value={text}
                maxLength={thread ? 6000 : 1_000_000}
                disabled={composerDisabled}
                onChange={(e) => setText(e.target.value)}
                placeholder={
                  answering
                    ? 'Trợ lý đang trả lời…'
                    : preview
                      ? 'Bạn muốn hỏi gì về thay đổi này? Nhập “Review…” để phân tích toàn bộ.'
                      : thread
                        ? 'Hỏi về mã, phản biện phát hiện hoặc thảo luận cách sửa…'
                        : 'Đặt câu hỏi hoặc đính kèm commit, PR, bản vá…'
                }
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    void send();
                  }
                }}
              />
              <div className="composer-toolbar">
                <div>
                  <button
                    className="icon-button"
                    aria-label="Đính kèm bản vá"
                    title="Đính kèm bản vá (.diff, .patch, .txt)"
                    disabled={busy}
                    onClick={() => fileInput.current?.click()}
                  >
                    <Paperclip size={19} />
                  </button>
                  <button
                    className="composer-repo"
                    onClick={openRepo}
                    disabled={busy}
                    title={
                      thread
                        ? 'Chọn thay đổi khác để mở cuộc thảo luận mới'
                        : 'Đính kèm thay đổi từ GitHub'
                    }
                  >
                    <Github size={15} />
                    <span>Chọn kho mã</span>
                    <ChevronDown size={13} />
                  </button>
                </div>
                <div>
                  <select
                    className="chat-mode"
                    aria-label="Chế độ tin nhắn"
                    value={mode}
                    disabled={composerDisabled}
                    onChange={(e) => setMode(e.target.value as ChatMode)}
                  >
                    <option value="auto">Tự nhận diện</option>
                    <option value="discuss">Hỏi & thảo luận</option>
                    {((!thread && preview) ||
                      (view?.status === 'draft' && chat?.snapshot.has_snapshot)) && (
                      <option value="review">Phân tích toàn bộ</option>
                    )}
                  </select>
                  <span className="composer-keyhint">Shift + Enter xuống dòng</span>
                  <button
                    className="send-button"
                    aria-label="Gửi tin nhắn"
                    disabled={composerDisabled || !text.trim()}
                    onClick={() => void send()}
                  >
                    {busy ? <Spinner /> : <ArrowUp size={20} />}
                  </button>
                </div>
              </div>
            </div>
            <div className="composer-caption">
              <span>
                <span className={online ? 'online-dot' : 'offline-dot'} />
                Kiểm tra có dẫn chứng. Quyết định thuộc về bạn.
              </span>
              <span>
                reviewdesk <b>β</b>
              </span>
            </div>
          </div>
        </div>
        <input
          type="file"
          className="visually-hidden"
          accept=".diff,.patch,.txt"
          aria-label="Chọn tệp bản vá"
          ref={fileInput}
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) void attach(file);
            e.target.value = '';
          }}
        />
      </main>
      {deleteTarget && (
        <Modal
          title="Xóa phiên này?"
          subtitle={labels[deleteTarget] || deleteTarget}
          close={closeDelete}
        >
          <div className="delete-confirm">
            <p>
              Hội thoại, bản thay đổi đính kèm và kết quả của phiên sẽ bị xóa khỏi ứng dụng. Không
              thể khôi phục bằng giao diện.
            </p>
            <p>Bình luận đã đăng trên GitHub vẫn được giữ nguyên.</p>
            {deleteError && <Alert>{deleteError}</Alert>}
            <div>
              <button className="button secondary" disabled={busy} onClick={closeDelete}>
                Hủy
              </button>
              <button
                className="button danger"
                disabled={busy}
                onClick={() => void deleteSession()}
              >
                {busy ? <Spinner /> : <Trash2 size={15} />}Xóa phiên
              </button>
            </div>
          </div>
        </Modal>
      )}
      {snapshotPreview && (
        <Modal
          wide
          title={snapshotPreview.label}
          subtitle={`Bản thay đổi cố định · SHA-256 ${snapshotPreview.sha256.slice(0, 16)}`}
          close={() => setSnapshotPreview(null)}
        >
          <pre className="snapshot-code">{snapshotPreview.diff}</pre>
        </Modal>
      )}
      {dialog && (
        <Modal
          close={closeDialog}
          wide={dialog === 'repo' || dialog === 'mcp'}
          title={
            dialog === 'connect'
              ? 'Kết nối GitHub'
              : dialog === 'repo'
                ? 'Chọn thay đổi để kiểm tra'
                : dialog === 'mcp'
                  ? 'MCP pr-tools'
                  : 'Một lượt kiểm tra, từ đầu đến cuối'
          }
          subtitle={
            dialog === 'connect'
              ? 'Kho mã của bạn. Không gian làm việc của bạn.'
              : dialog === 'repo'
                ? 'Xem chính xác thay đổi trước khi gửi cho các trợ lý.'
                : dialog === 'mcp'
                  ? 'Theo dõi công cụ GitHub mà hệ thống sử dụng.'
                  : 'Bắt đầu nhỏ. Hiểu rõ. Duyệt tự tin.'
          }
        >
          {dialog === 'connect' && (
            <ConnectDialog
              connection={connection}
              status={connectionStatus}
              retry={() => setConnectionEpoch((v) => v + 1)}
              done={resetAccount}
              disconnect={async () => {
                try {
                  await api.disconnect();
                } finally {
                  saveConnection(null);
                  resetAccount(null);
                }
              }}
            />
          )}
          {dialog === 'repo' && (
            <RepoPicker
              pick={choosePreview}
              prToolsEnabled={prToolsEnabled}
              onPolicyChange={() => setRefreshEpoch((epoch) => epoch + 1)}
            />
          )}
          {dialog === 'mcp' && (
            <MCPPanel
              connected={connectionStatus === 'connected'}
              onPolicyChange={() => setRefreshEpoch((epoch) => epoch + 1)}
            />
          )}
          {dialog === 'help' && (
            <div className="help-body">
              {[
                {
                  icon: Github,
                  title: 'Kết nối & chọn thay đổi',
                  text: 'Nhập mã truy cập GitHub, chọn kho mã rồi chọn PR, commit hoặc so sánh hai nhánh. Bạn cũng có thể dán bản thay đổi hoặc tải bản vá.',
                },
                {
                  icon: GitBranch,
                  title: 'Kiểm tra bản thay đổi',
                  text: 'Chọn thay đổi để đính kèm, rồi nhập câu hỏi của bạn. Gửi yêu cầu Review hoặc chọn Phân tích toàn bộ khi muốn chạy bốn trợ lý chuyên môn.',
                },
                {
                  icon: GitPullRequest,
                  title: 'Thảo luận & duyệt',
                  text: 'Hỏi tiếp về diff, bằng chứng và cách sửa. Hội thoại được lưu cùng bản thay đổi; đề xuất chỉ điền vào bản nháp duyệt khi bạn chọn.',
                },
                {
                  icon: ShieldCheck,
                  title: 'Bạn giữ quyền quyết định',
                  text: 'Tải báo cáo sau khi duyệt. Bình luận GitHub chỉ được đăng khi bạn bật tùy chọn và gửi quyết định; hệ thống không tự hợp nhất yêu cầu.',
                },
              ].map((item, i) => (
                <div key={item.title}>
                  <span>
                    <item.icon size={20} />
                  </span>
                  <section>
                    <small>BƯỚC 0{i + 1}</small>
                    <h3>{item.title}</h3>
                    <p>{item.text}</p>
                  </section>
                </div>
              ))}
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}
