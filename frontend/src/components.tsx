import { useEffect, useId, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Clock,
  Eye,
  EyeOff,
  FileCode2,
  GitBranch,
  GitCommitHorizontal,
  GitPullRequest,
  GitFork as Github,
  LoaderCircle,
  LockKeyhole,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Trash2,
  X,
} from 'lucide-react';
import { api, MAX_BYTES } from './api';
import type {
  Choice,
  Connection,
  ConnectionStatus,
  MCPInfo,
  Page,
  Preview,
  Repo,
  Selection,
} from './api';

export function Spinner() {
  return <LoaderCircle size={17} className="spin" aria-label="Đang tải" />;
}
export function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <div className="brand">
      <span className="brand-icon">
        <span>‹</span>
        <i>/</i>
        <span>›</span>
      </span>
      {!compact && (
        <span className="brand-word">
          reviewdesk<span className="brand-dot">.</span>
        </span>
      )}
    </div>
  );
}
export function Alert({
  children,
  kind = 'error',
}: {
  children: ReactNode;
  kind?: 'error' | 'info' | 'warning';
}) {
  return (
    <div className={`alert ${kind}`} role={kind === 'error' ? 'alert' : 'status'}>
      {children}
    </div>
  );
}
export function Modal({
  title,
  subtitle,
  children,
  close,
  wide = false,
}: {
  title: string;
  subtitle?: string;
  children: ReactNode;
  close: () => void;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const id = useId();
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const focusable = () =>
      [
        ...(ref.current?.querySelectorAll<HTMLElement>(
          'button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),a[href],[tabindex="0"]',
        ) || []),
      ].filter((el) => el.offsetParent !== null);
    (focusable()[0] || ref.current)?.focus();
    function onKey(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault();
        close();
      }
      if (event.key === 'Tab') {
        const items = focusable(),
          first = items[0],
          last = items.at(-1);
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last?.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first?.focus();
        }
      }
    }
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      previous?.focus();
    };
  }, [close]);
  return (
    <div
      className="modal-scrim"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <div
        className={`modal ${wide ? 'wide' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={id}
        ref={ref}
        tabIndex={-1}
      >
        <header className="modal-header">
          <div>
            <h2 id={id}>{title}</h2>
            {subtitle && <p>{subtitle}</p>}
          </div>
          <button className="icon-button" aria-label="Đóng cửa sổ" onClick={close}>
            <X size={20} />
          </button>
        </header>
        {children}
      </div>
    </div>
  );
}

export function ConnectDialog({
  connection,
  done,
  disconnect,
  status,
  retry,
}: {
  connection: Connection | null;
  done: (value: Connection) => void;
  disconnect: () => Promise<void>;
  status: ConnectionStatus;
  retry: () => void;
}) {
  const [token, setToken] = useState(''),
    [visible, setVisible] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  return (
    <form
      className="connect-body"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!token.trim() || busy || status === 'checking') return;
        setBusy(true);
        setError('');
        controller.current = new AbortController();
        const value = token.trim();
        setToken('');
        try {
          done(await api.connect(value, controller.current.signal));
        } catch (error) {
          if (!controller.current.signal.aborted) setError((error as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="connection-art">
        <Github size={32} />
        <span>
          <Check size={17} />
        </span>
        <Brand compact />
      </div>
      <p>
        Đưa kho mã của bạn vào cuộc trò chuyện. Chọn PR, so sánh nhánh hoặc một commit để bắt đầu.
      </p>
      {connection && status === 'connected' && (
        <div className="connected-line">
          <span className="online-dot" />
          Đã kết nối @{connection.login}
        </div>
      )}
      {status === 'checking' && (
        <div className="connected-line" role="status">
          <Spinner />
          Đang kiểm tra phiên kết nối đã lưu…
        </div>
      )}
      {status === 'expired' && (
        <Alert kind="warning">
          Phiên kết nối{connection ? ` của @${connection.login}` : ''} đã hết hạn. Nhập mã truy cập
          mới bên dưới để tiếp tục; hội thoại đã lưu vẫn được giữ.
        </Alert>
      )}
      {status === 'unavailable' && (
        <Alert kind="warning">
          Chưa kiểm tra được kết nối với máy chủ. Bạn chưa cần thay mã truy cập.
          <button type="button" className="text-button" onClick={retry}>
            Kiểm tra lại kết nối
          </button>
        </Alert>
      )}
      <label htmlFor="github-token">Mã truy cập GitHub</label>
      <div className="password-field">
        <input
          id="github-token"
          autoComplete="off"
          spellCheck={false}
          type={visible ? 'text' : 'password'}
          value={token}
          onChange={(e) => setToken(e.target.value)}
          placeholder="github_pat_… hoặc ghp_…"
          disabled={busy}
        />
        <button
          type="button"
          className="icon-button"
          aria-label={visible ? 'Ẩn token' : 'Hiện token'}
          onClick={() => setVisible(!visible)}
        >
          {visible ? <EyeOff size={18} /> : <Eye size={18} />}
        </button>
      </div>
      <p className="field-note">
        <LockKeyhole size={13} />
        Mã truy cập được giữ tạm ở máy chủ, không lưu vào chat hay trình duyệt. Kết nối hết hạn sau
        1 giờ không hoạt động.
      </p>
      {error && <Alert>{error}</Alert>}
      <button
        type="submit"
        className="button primary full"
        disabled={busy || status === 'checking' || !token.trim()}
      >
        {busy ? <Spinner /> : <Github size={17} />}{' '}
        {connection && status === 'connected' ? 'Kết nối bằng mã truy cập mới' : 'Kết nối GitHub'}
        <ArrowRight size={17} />
      </button>
      <div className="connect-foot">
        <a href="https://github.com/settings/tokens" target="_blank" rel="noreferrer">
          Tạo mã truy cập trên GitHub ↗
        </a>
        <span>Chỉ cần quyền đọc repo để kiểm tra.</span>
      </div>
      {connection && status === 'connected' && (
        <button
          type="button"
          className="button ghost full danger"
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            try {
              await disconnect();
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          Ngắt kết nối @{connection.login}
        </button>
      )}
    </form>
  );
}

export function Pagination({
  page,
  next,
  loading,
  change,
}: {
  page: number;
  next: boolean;
  loading: boolean;
  change: (value: number) => void;
}) {
  return (
    <div className="pagination">
      <button
        className="icon-button"
        aria-label="Trang trước"
        disabled={page === 1 || loading}
        onClick={() => change(page - 1)}
      >
        <ChevronLeft size={17} />
      </button>
      <span>Trang {page}</span>
      <button
        className="icon-button"
        aria-label="Trang sau"
        disabled={!next || loading}
        onClick={() => change(page + 1)}
      >
        <ChevronRight size={17} />
      </button>
    </div>
  );
}

type MCPConfirmAction =
  | { kind: 'grant'; fullName: string; initialScope: 'read' | 'read_write' }
  | {
      kind: 'change';
      fullName: string;
      fromScope: 'read' | 'read_write';
      toScope: 'read' | 'read_write';
    }
  | { kind: 'revoke'; fullName: string };

function MCPConfirmDialog({
  action,
  busy,
  error,
  onCancel,
  onConfirm,
}: {
  action: MCPConfirmAction;
  busy: boolean;
  error?: string;
  onCancel: () => void;
  onConfirm: (scope?: 'read' | 'read_write') => void;
}) {
  const [selectedScope, setSelectedScope] = useState<'read' | 'read_write'>(
    action.kind === 'grant'
      ? action.initialScope
      : action.kind === 'change'
        ? action.toScope
        : 'read',
  );
  const titleId = useId();
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key === 'Escape' && !busy) {
        event.preventDefault();
        event.stopPropagation();
        onCancel();
      }
    }
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [busy, onCancel]);
  const scopeText = (scope: 'read' | 'read_write') =>
    scope === 'read_write' ? 'Đọc + Ghi (read+write)' : 'Chỉ đọc (read)';
  return (
    <div
      className="mcp-confirm-scrim"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onCancel();
      }}
    >
      <div
        className="mcp-confirm-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div className="mcp-confirm-head">
          <span className={`mcp-confirm-icon ${action.kind}`}>
            {action.kind === 'revoke' ? <ShieldAlert size={18} /> : <ShieldCheck size={18} />}
          </span>
          <div>
            <h3 id={titleId}>
              {action.kind === 'grant'
                ? 'Xác nhận cấp phép MCP'
                : action.kind === 'change'
                  ? 'Xác nhận thay đổi quyền MCP'
                  : 'Xác nhận thu hồi quyền MCP'}
            </h3>
            <p>
              Kho mã: <code>{action.fullName}</code>
            </p>
          </div>
        </div>

        {action.kind === 'grant' && (
          <div className="mcp-confirm-body">
            <p>
              Chọn mức quyền MCP <code>pr-tools</code> cho kho mã này. Bạn có thể thay đổi hoặc thu
              hồi bất cứ lúc nào.
            </p>
            <div className="mcp-scope-cards" role="radiogroup" aria-label="Chọn mức quyền MCP">
              <label className={`mcp-scope-card ${selectedScope === 'read' ? 'selected' : ''}`}>
                <input
                  type="radio"
                  name="mcp-confirm-scope"
                  value="read"
                  checked={selectedScope === 'read'}
                  disabled={busy}
                  onChange={() => setSelectedScope('read')}
                />
                <span>
                  <strong>Chỉ đọc (read)</strong>
                  <small>
                    Đọc PR, diff, mã nguồn ghim và lưu báo cáo trong Reviewdesk. Chặn mọi thao tác
                    ghi lên GitHub (<code>scope_denied</code>).
                  </small>
                </span>
              </label>
              <label
                className={`mcp-scope-card ${selectedScope === 'read_write' ? 'selected' : ''}`}
              >
                <input
                  type="radio"
                  name="mcp-confirm-scope"
                  value="read_write"
                  checked={selectedScope === 'read_write'}
                  disabled={busy}
                  onChange={() => setSelectedScope('read_write')}
                />
                <span>
                  <strong>Đọc + Ghi (read+write)</strong>
                  <small>
                    Cho phép đăng bình luận inline, review tổng và trạng thái check lên GitHub sau
                    khi bạn xác nhận duyệt ở bước UC-07.
                  </small>
                </span>
              </label>
            </div>
          </div>
        )}

        {action.kind === 'change' && (
          <div className="mcp-confirm-body">
            <div className="mcp-scope-transition">
              <span className={`mcp-scope-pill ${action.fromScope === 'read' ? 'read' : 'write'}`}>
                {scopeText(action.fromScope)}
              </span>
              <ArrowRight size={14} />
              <span className={`mcp-scope-pill ${action.toScope === 'read' ? 'read' : 'write'}`}>
                {scopeText(action.toScope)}
              </span>
            </div>
            <p>
              {action.toScope === 'read_write'
                ? 'Sau khi nâng lên Đọc + Ghi, bạn có thể xuất bản bình luận, review và trạng thái check lên GitHub sau bước duyệt UC-07.'
                : 'Sau khi hạ xuống Chỉ đọc, mọi thao tác ghi lên GitHub cho kho mã này sẽ bị chặn (scope_denied).'}
            </p>
          </div>
        )}

        {action.kind === 'revoke' && (
          <div className="mcp-confirm-body">
            <p>
              Kho mã này sẽ bị gỡ khỏi allowlist <code>pr-tools</code>. Mọi yêu cầu đọc hoặc ghi qua
              MCP tới kho mã này sẽ bị từ chối (<code>repository_denied</code>).
            </p>
          </div>
        )}

        {error && <Alert>{error}</Alert>}

        <div className="mcp-confirm-actions">
          <button type="button" className="button secondary" disabled={busy} onClick={onCancel}>
            Hủy
          </button>
          <button
            type="button"
            className={`button ${action.kind === 'revoke' ? 'danger' : 'primary'}`}
            disabled={busy}
            onClick={() =>
              onConfirm(
                action.kind === 'grant'
                  ? selectedScope
                  : action.kind === 'change'
                    ? action.toScope
                    : undefined,
              )
            }
          >
            {busy ? <Spinner /> : null}
            {action.kind === 'grant'
              ? 'Xác nhận cấp phép'
              : action.kind === 'change'
                ? 'Xác nhận đổi quyền'
                : 'Xác nhận thu hồi'}
          </button>
        </div>
      </div>
    </div>
  );
}

function MCPPermissionsManager({
  connected = true,
  onPolicyChange,
}: {
  connected?: boolean;
  onPolicyChange?: () => void;
}) {
  const [repos, setRepos] = useState<Page<Repo>>({ items: [], has_next: false });
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState<'all' | 'allowed' | 'unpermitted'>('all');
  const [loading, setLoading] = useState(connected);
  const [refresh, setRefresh] = useState(0);
  const [manualRepo, setManualRepo] = useState('');
  const [manualScope, setManualScope] = useState<'read' | 'read_write'>('read');
  const [confirmAction, setConfirmAction] = useState<MCPConfirmAction | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  useEffect(() => {
    if (!connected) {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError('');
    api
      .repos(page, controller.signal, false)
      .then(setRepos)
      .catch((err: Error) => {
        if (!controller.signal.aborted) setError(err.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [connected, page, refresh]);

  async function applyConfirmedAction(scope?: 'read' | 'read_write') {
    if (!confirmAction || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      if (confirmAction.kind === 'revoke') {
        await api.removeMcpRepo(confirmAction.fullName);
        setNotice(`Đã thu hồi quyền MCP của ${confirmAction.fullName}.`);
      } else {
        const nextScope = scope ?? 'read';
        await api.setMcpRepo(confirmAction.fullName, nextScope);
        setNotice(
          `Đã cập nhật quyền ${nextScope === 'read_write' ? 'Đọc + Ghi' : 'Chỉ đọc'} cho ${confirmAction.fullName}.`,
        );
        if (confirmAction.fullName === manualRepo.trim()) setManualRepo('');
      }
      setConfirmAction(null);
      setRefresh((value) => value + 1);
      onPolicyChange?.();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const visibleRepos = [...repos.items]
    .filter((item) => item.full_name.toLowerCase().includes(search.toLowerCase()))
    .filter((item) => {
      if (statusFilter === 'allowed') return item.mcp_allowed === true;
      if (statusFilter === 'unpermitted') return item.mcp_allowed === false;
      return true;
    })
    .sort((a, b) => Number(Boolean(b.mcp_allowed)) - Number(Boolean(a.mcp_allowed)));

  return (
    <div className="mcp-perms-manager">
      <div className="mcp-banner">
        <ShieldCheck size={17} />
        <p>
          Cấp phép, đổi quyền <strong>Chỉ đọc (read)</strong> /{' '}
          <strong>Đọc + Ghi (read+write)</strong> hoặc thu hồi quyền MCP cho từng kho mã. Mọi thay
          đổi đều yêu cầu xác nhận và chỉ do người dùng thực hiện.
        </p>
      </div>
      {error && <Alert>{error}</Alert>}
      {notice && <Alert kind="info">{notice}</Alert>}

      <form
        className="mcp-policy-form"
        onSubmit={(event) => {
          event.preventDefault();
          const trimmed = manualRepo.trim();
          if (!trimmed) return;
          setConfirmAction({ kind: 'grant', fullName: trimmed, initialScope: manualScope });
        }}
      >
        <input
          aria-label="Nhập owner/repo để cấp phép MCP"
          placeholder="Thêm nhanh theo tên: owner/repo"
          value={manualRepo}
          onChange={(event) => setManualRepo(event.target.value)}
          disabled={busy}
        />
        <select
          aria-label="Quyền mặc định khi thêm thủ công"
          value={manualScope}
          onChange={(event) => setManualScope(event.target.value as 'read' | 'read_write')}
          disabled={busy}
        >
          <option value="read">Chỉ đọc (read)</option>
          <option value="read_write">Đọc + Ghi (read+write)</option>
        </select>
        <button type="submit" className="mcp-add-btn" disabled={busy || !manualRepo.trim()}>
          <Plus size={14} />
          Cấp phép
        </button>
      </form>

      {connected ? (
        <>
          <div className="mcp-perms-toolbar">
            <div className="search-field mcp-perms-search">
              <Search size={16} />
              <input
                aria-label="Tìm kho mã để cấp phép MCP"
                placeholder="Tìm kho mã GitHub…"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
            </div>
            <div className="mcp-filter-pills" role="group" aria-label="Lọc trạng thái cấp phép MCP">
              {(
                [
                  { id: 'all', label: `Tất cả (${repos.items.length})` },
                  {
                    id: 'allowed',
                    label: `Đã cấp phép (${repos.items.filter((r) => r.mcp_allowed).length})`,
                  },
                  {
                    id: 'unpermitted',
                    label: `Chưa cấp phép (${repos.items.filter((r) => r.mcp_allowed === false).length})`,
                  },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  className={`mcp-pill ${statusFilter === tab.id ? 'active' : ''}`}
                  onClick={() => setStatusFilter(tab.id)}
                >
                  {tab.label}
                </button>
              ))}
            </div>
          </div>

          <div className="mcp-perms-list">
            {loading && !repos.items.length ? (
              <div className="mcp-empty">
                <Spinner />
                <span>Đang tải danh sách kho mã GitHub…</span>
              </div>
            ) : visibleRepos.length ? (
              visibleRepos.map((item) => {
                const allowed = item.mcp_allowed === true;
                const currentScope: 'read' | 'read_write' =
                  item.mcp_scope === 'read' ? 'read' : 'read_write';
                return (
                  <div
                    key={item.full_name}
                    className={`mcp-perm-row ${allowed ? 'is-allowed' : 'is-unpermitted'}`}
                  >
                    <div className="mcp-perm-info">
                      <span
                        className={`repo-icon ${allowed ? 'is-mcp-allowed' : 'is-mcp-outside'}`}
                      >
                        <Github size={17} />
                      </span>
                      <div className="row-text">
                        <span className="repo-title-line">
                          <strong>{item.full_name}</strong>
                          {item.private && (
                            <span className="repo-private-tag">
                              <LockKeyhole size={10} />
                              Riêng tư
                            </span>
                          )}
                        </span>
                        <small>
                          {allowed
                            ? currentScope === 'read'
                              ? 'Đang cấp phép: Chỉ đọc (read) · Chặn ghi GitHub'
                              : 'Đang cấp phép: Đọc + Ghi (read+write) · Ghi sau duyệt UC-07'
                            : 'Chưa được cấp phép trong allowlist MCP'}
                        </small>
                      </div>
                    </div>
                    <div className="mcp-policy-controls">
                      {allowed ? (
                        <>
                          <div
                            className="mcp-scope-toggle"
                            role="group"
                            aria-label={`Đổi quyền MCP cho ${item.full_name}`}
                          >
                            <button
                              type="button"
                              className={currentScope === 'read' ? 'active read' : ''}
                              disabled={busy}
                              onClick={() => {
                                if (currentScope !== 'read')
                                  setConfirmAction({
                                    kind: 'change',
                                    fullName: item.full_name,
                                    fromScope: currentScope,
                                    toScope: 'read',
                                  });
                              }}
                            >
                              Chỉ đọc
                            </button>
                            <button
                              type="button"
                              className={currentScope === 'read_write' ? 'active rw' : ''}
                              disabled={busy}
                              onClick={() => {
                                if (currentScope !== 'read_write')
                                  setConfirmAction({
                                    kind: 'change',
                                    fullName: item.full_name,
                                    fromScope: currentScope,
                                    toScope: 'read_write',
                                  });
                              }}
                            >
                              Đọc + Ghi
                            </button>
                          </div>
                          <button
                            type="button"
                            className="icon-button mcp-remove-btn"
                            aria-label={`Thu hồi quyền MCP của ${item.full_name}`}
                            title="Thu hồi quyền MCP"
                            disabled={busy}
                            onClick={() =>
                              setConfirmAction({ kind: 'revoke', fullName: item.full_name })
                            }
                          >
                            <Trash2 size={14} />
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="mcp-add-btn"
                          disabled={busy}
                          onClick={() =>
                            setConfirmAction({
                              kind: 'grant',
                              fullName: item.full_name,
                              initialScope: 'read',
                            })
                          }
                        >
                          <Plus size={14} />
                          Cấp phép
                        </button>
                      )}
                    </div>
                  </div>
                );
              })
            ) : (
              <div className="mcp-empty">
                <p>Không có kho mã nào khớp bộ lọc hiện tại.</p>
              </div>
            )}
          </div>
          <Pagination page={page} next={repos.has_next} loading={loading} change={setPage} />
        </>
      ) : (
        <div className="mcp-empty">
          <p>
            Kết nối GitHub để duyệt toàn bộ kho mã của bạn, hoặc nhập trực tiếp owner/repo ở trên.
          </p>
        </div>
      )}

      {confirmAction && (
        <MCPConfirmDialog
          action={confirmAction}
          busy={busy}
          error={error}
          onCancel={() => {
            setError('');
            setConfirmAction(null);
          }}
          onConfirm={(scope) => void applyConfirmedAction(scope)}
        />
      )}
    </div>
  );
}

export function MCPPanel({
  connected = false,
  onPolicyChange,
}: {
  connected?: boolean;
  onPolicyChange?: () => void;
} = {}) {
  const [info, setInfo] = useState<MCPInfo | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [tab, setTab] = useState<'activity' | 'permissions'>('activity');
  const [callFilter, setCallFilter] = useState<'all' | 'read' | 'write' | 'issues'>('all');
  const [confirmAction, setConfirmAction] = useState<MCPConfirmAction | null>(null);
  const [policyBusy, setPolicyBusy] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    api
      .prTools(controller.signal)
      .then((data) => {
        setInfo(data);
        setError('');
      })
      .catch((err: Error) => {
        if (!controller.signal.aborted) setError(err.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [refresh]);
  async function applyConfirmedAction(scope?: 'read' | 'read_write') {
    if (!confirmAction || policyBusy) return;
    setPolicyBusy(true);
    setError('');
    try {
      if (confirmAction.kind === 'revoke') {
        await api.removeMcpRepo(confirmAction.fullName);
      } else {
        await api.setMcpRepo(confirmAction.fullName, scope ?? 'read');
      }
      setConfirmAction(null);
      setRefresh((value) => value + 1);
      onPolicyChange?.();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setPolicyBusy(false);
    }
  }
  const results: Record<string, string> = {
    ok: 'Thành công',
    started: 'Đang xử lý',
    repository_denied: 'Repo ngoài allowlist',
    scope_denied: 'Thiếu quyền',
    approval_denied: 'Chưa đủ điều kiện duyệt',
    invalid_input: 'Tham số không hợp lệ',
  };
  const opLabels: Record<string, string> = {
    policy_grant: 'Cấp / đổi quyền MCP',
    policy_revoke: 'Thu hồi quyền MCP',
  };
  const resultKind = (code: string) => {
    if (code === 'ok') return 'ok';
    if (code === 'started') return 'pending';
    if (code === 'repository_denied' || code === 'scope_denied' || code === 'approval_denied')
      return 'denied';
    return 'error';
  };
  const readTools = info ? info.tools.filter((tool) => tool.scope === 'read') : [];
  const writeTools = info ? info.tools.filter((tool) => tool.scope === 'write') : [];
  const allowedRepos = info?.allowed_repositories ?? [];
  const calls = info?.recent_calls ?? [];
  const okCalls = calls.filter((call) => call.result === 'ok').length;
  const issueCalls = calls.filter(
    (call) => call.result !== 'ok' && call.result !== 'started',
  ).length;
  const filteredCalls = calls.filter((call) => {
    if (callFilter === 'read') return call.scope === 'read';
    if (callFilter === 'write') return call.scope === 'write';
    if (callFilter === 'issues') return call.result !== 'ok' && call.result !== 'started';
    return true;
  });
  return (
    <div className="mcp-panel">
      {error && <Alert>{error}</Alert>}
      {!info && !error && (
        <div className="mcp-empty">
          <Spinner />
          <span>Đang tải trạng thái MCP server…</span>
        </div>
      )}
      {info && (
        <>
          <div className="mcp-stats">
            <div className="mcp-stat-card">
              <span className="mcp-stat-label">Allowlist MCP</span>
              <div className="mcp-stat-value">
                <span className="online-dot" />
                <strong>{info.allowed_repository_count} repo</strong>
              </div>
              <small>Server: {info.server}</small>
            </div>
            <div className="mcp-stat-card">
              <span className="mcp-stat-label">Công cụ đăng ký</span>
              <div className="mcp-stat-value">
                <strong>{info.tools.length} tool</strong>
              </div>
              <small>
                {readTools.length} read · {writeTools.length} write
              </small>
            </div>
            <div className="mcp-stat-card">
              <span className="mcp-stat-label">Hoạt động workspace</span>
              <div className="mcp-stat-value">
                <strong>{calls.length} lượt</strong>
              </div>
              <small>
                {calls.length
                  ? `${okCalls} thành công${issueCalls ? ` · ${issueCalls} bị chặn/lỗi` : ''}`
                  : 'Chưa ghi nhận lượt gọi'}
              </small>
            </div>
          </div>

          <div className="segmented mcp-panel-tabs" role="tablist" aria-label="Chế độ xem MCP">
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'activity'}
              className={tab === 'activity' ? 'selected' : ''}
              onClick={() => setTab('activity')}
            >
              <Terminal size={15} />
              Nhật ký &amp; Công cụ
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'permissions'}
              className={tab === 'permissions' ? 'selected' : ''}
              onClick={() => setTab('permissions')}
            >
              <ShieldCheck size={15} />
              Cấp phép &amp; Đổi quyền ({info.allowed_repository_count})
            </button>
          </div>

          {tab === 'permissions' ? (
            <div className="mcp-permissions-tab">
              {allowedRepos.length > 0 && (
                <section className="mcp-policy-card" aria-label="Kho mã đã cấp phép MCP">
                  <div className="mcp-policy-head">
                    <h3>Kho mã đang trong allowlist ({allowedRepos.length})</h3>
                    <p>Đổi nhanh giữa Chỉ đọc và Đọc + Ghi, hoặc thu hồi quyền.</p>
                  </div>
                  <ul className="mcp-policy-list">
                    {allowedRepos.map((entry) => (
                      <li key={entry.full_name}>
                        <div className="mcp-policy-repo">
                          <code>{entry.full_name}</code>
                          {entry.source === 'env' && (
                            <span className="mcp-source-tag">mặc định</span>
                          )}
                        </div>
                        <div className="mcp-policy-controls">
                          <div
                            className="mcp-scope-toggle"
                            role="group"
                            aria-label={`Đổi quyền MCP cho ${entry.full_name}`}
                          >
                            <button
                              type="button"
                              className={entry.scope === 'read' ? 'active read' : ''}
                              disabled={policyBusy}
                              onClick={() => {
                                if (entry.scope !== 'read')
                                  setConfirmAction({
                                    kind: 'change',
                                    fullName: entry.full_name,
                                    fromScope: entry.scope,
                                    toScope: 'read',
                                  });
                              }}
                            >
                              Chỉ đọc
                            </button>
                            <button
                              type="button"
                              className={entry.scope === 'read_write' ? 'active rw' : ''}
                              disabled={policyBusy}
                              onClick={() => {
                                if (entry.scope !== 'read_write')
                                  setConfirmAction({
                                    kind: 'change',
                                    fullName: entry.full_name,
                                    fromScope: entry.scope,
                                    toScope: 'read_write',
                                  });
                              }}
                            >
                              Đọc + Ghi
                            </button>
                          </div>
                          <button
                            type="button"
                            className="icon-button mcp-remove-btn"
                            aria-label={`Thu hồi quyền MCP của ${entry.full_name}`}
                            title="Thu hồi quyền MCP"
                            disabled={policyBusy}
                            onClick={() =>
                              setConfirmAction({ kind: 'revoke', fullName: entry.full_name })
                            }
                          >
                            <Trash2 size={14} />
                          </button>
                        </div>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
              <MCPPermissionsManager
                connected={connected}
                onPolicyChange={() => {
                  setRefresh((value) => value + 1);
                  onPolicyChange?.();
                }}
              />
            </div>
          ) : (
            <>
              <div className="mcp-section-heading">
                <div>
                  <h3>Lời gọi gần đây trong workspace</h3>
                  {calls.length > 0 && (
                    <div className="mcp-filter-pills" role="group" aria-label="Lọc log MCP">
                      {(
                        [
                          { id: 'all', label: `Tất cả (${calls.length})` },
                          { id: 'read', label: 'Read' },
                          { id: 'write', label: 'Write' },
                          ...(issueCalls
                            ? [{ id: 'issues' as const, label: `Bị chặn/lỗi (${issueCalls})` }]
                            : []),
                        ] as const
                      ).map((item) => (
                        <button
                          key={item.id}
                          type="button"
                          className={`mcp-pill ${callFilter === item.id ? 'active' : ''}`}
                          onClick={() => setCallFilter(item.id)}
                        >
                          {item.label}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <button
                  type="button"
                  className="mcp-refresh-btn"
                  disabled={loading}
                  onClick={() => {
                    setError('');
                    setRefresh((value) => value + 1);
                  }}
                >
                  <RefreshCw size={13} className={loading ? 'spin' : ''} />
                  Làm mới
                </button>
              </div>

              {calls.length ? (
                <div className="mcp-table-wrap mcp-call-list">
                  <table className="mcp-table">
                    <thead>
                      <tr>
                        <th>Thao tác</th>
                        <th>Phạm vi</th>
                        <th>Thời gian</th>
                        <th>Trạng thái</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredCalls.length ? (
                        filteredCalls.map((call) => {
                          const kind = resultKind(call.result);
                          return (
                            <tr key={call.id}>
                              <td>
                                <div className="mcp-op-cell">
                                  <code>{call.operation}</code>
                                  {(opLabels[call.operation] ||
                                    call.subject?.repo ||
                                    call.subject?.pr_number) && (
                                    <small>
                                      {opLabels[call.operation]
                                        ? `${opLabels[call.operation]} · `
                                        : ''}
                                      {call.subject?.repo || ''}
                                      {call.subject?.repo && call.subject?.pr_number ? ' · ' : ''}
                                      {call.subject?.pr_number
                                        ? `PR #${call.subject.pr_number}`
                                        : ''}
                                    </small>
                                  )}
                                </div>
                              </td>
                              <td>
                                <span className={`mcp-scope-pill ${call.scope}`}>{call.scope}</span>
                              </td>
                              <td>
                                <div className="mcp-time-cell">
                                  <span>
                                    <Clock size={11} />
                                    {new Date(call.timestamp).toLocaleTimeString('vi-VN')}
                                  </span>
                                  <small>{call.duration_ms} ms</small>
                                </div>
                              </td>
                              <td>
                                <span
                                  className={`mcp-status-pill ${kind} ${call.result === 'ok' ? 'mcp-allowed' : ''}`}
                                >
                                  {kind === 'ok' ? (
                                    <CheckCircle2 size={12} />
                                  ) : (
                                    <ShieldAlert size={12} />
                                  )}
                                  {results[call.result] ?? 'Lỗi MCP'}
                                </span>
                              </td>
                            </tr>
                          );
                        })
                      ) : (
                        <tr>
                          <td colSpan={4} className="mcp-table-empty">
                            Không có lời gọi nào khớp bộ lọc hiện tại.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="mcp-empty">
                  <Terminal size={18} />
                  <p>
                    Chưa có lời gọi trong workspace này. Mở hoặc phân tích một PR để xem hoạt động.
                  </p>
                </div>
              )}

              <details className="mcp-tool-list">
                <summary>
                  <span className="mcp-summary-left">
                    <Terminal size={14} />
                    <span>Danh sách tool MCP</span>
                    <span className="mcp-count-chip">{info.tools.length}</span>
                  </span>
                  <ChevronDown size={15} className="mcp-chevron" />
                </summary>
                <div className="mcp-tool-groups">
                  {(
                    [
                      { scope: 'read', title: 'Chỉ đọc (agent & client ngoài)' },
                      { scope: 'write', title: 'Ghi GitHub (chỉ sau khi duyệt UC-07)' },
                    ] as const
                  ).map((group) => {
                    const items = info.tools.filter((tool) => tool.scope === group.scope);
                    return (
                      <div key={group.scope} className="mcp-tool-group">
                        <div className="mcp-tool-group-head">
                          <span className={`mcp-scope-pill ${group.scope}`}>{group.scope}</span>
                          <span>{group.title}</span>
                        </div>
                        <div className="mcp-tool-chips">
                          {items.map((tool) => (
                            <code key={tool.name}>{tool.name}</code>
                          ))}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </details>
            </>
          )}
        </>
      )}
      {confirmAction && (
        <MCPConfirmDialog
          action={confirmAction}
          busy={policyBusy}
          error={error}
          onCancel={() => {
            setError('');
            setConfirmAction(null);
          }}
          onConfirm={(scope) => void applyConfirmedAction(scope)}
        />
      )}
    </div>
  );
}

export function RepoPicker({
  pick,
  prToolsEnabled,
  onPolicyChange,
}: {
  pick: (value: Preview) => void;
  prToolsEnabled?: boolean;
  onPolicyChange?: () => void;
}) {
  const [repos, setRepos] = useState<Page<Repo>>({ items: [], has_next: false });
  const [page, setPage] = useState(1),
    [search, setSearch] = useState(''),
    [repo, setRepo] = useState<Repo | null>(null);
  const [managingMcp, setManagingMcp] = useState(false);
  const [repoRefresh, setRepoRefresh] = useState(0);
  const [kind, setKind] = useState<Selection['kind']>('pr'),
    [changePage, setChangePage] = useState(1),
    [prState, setPrState] = useState('open');
  const [choices, setChoices] = useState<Page<Choice>>({ items: [], has_next: false });
  const [selected, setSelected] = useState(''),
    [base, setBase] = useState('main'),
    [head, setHead] = useState('');
  const [loading, setLoading] = useState(true),
    [previewing, setPreviewing] = useState(false),
    [error, setError] = useState('');
  useEffect(() => {
    if (repo || managingMcp) return;
    const controller = new AbortController();
    setLoading(true);
    setError('');
    api
      .repos(page, controller.signal, Boolean(prToolsEnabled))
      .then(setRepos)
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [page, repo, managingMcp, prToolsEnabled, repoRefresh]);
  useEffect(() => {
    if (!repo) return;
    const controller = new AbortController();
    setLoading(true);
    setError('');
    setChoices({ items: [], has_next: false });
    setSelected('');
    api
      .choices(
        repo.full_name,
        kind === 'pr' ? 'pulls' : kind === 'compare' ? 'branches' : 'commits',
        changePage,
        prState,
        controller.signal,
      )
      .then(setChoices)
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [repo, kind, changePage, prState]);
  const canPreview =
    !loading &&
    !previewing &&
    (kind === 'compare'
      ? !!base.trim() && !!head.trim() && base.trim() !== head.trim()
      : !!selected.trim());
  async function preview() {
    if (!repo || !canPreview) return;
    setPreviewing(true);
    setError('');
    const [owner, name] = repo.full_name.split('/');
    const selection: Selection = {
      owner,
      repo: name,
      kind,
      ...(kind === 'pr'
        ? { pr_number: Number(selected) }
        : kind === 'commit'
          ? { commit: selected.trim() }
          : { base: base.trim(), head: head.trim() }),
    };
    try {
      pick(await api.preview(selection));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPreviewing(false);
    }
  }
  const permittedRepos = prToolsEnabled
    ? repos.items.filter((item) => item.mcp_allowed !== false)
    : repos.items;
  const filteredRepos = permittedRepos.filter((r) =>
    r.full_name.toLowerCase().includes(search.toLowerCase()),
  );
  return (
    <div className="repo-picker">
      {error && <Alert>{error}</Alert>}
      {managingMcp ? (
        <>
          <button
            type="button"
            className="back-link"
            onClick={() => {
              setManagingMcp(false);
              setPage(1);
              setRepoRefresh((value) => value + 1);
            }}
          >
            <ArrowLeft size={15} />
            Quay lại chọn kho mã
            <span>/</span>
            <strong>Cấp phép &amp; đổi quyền MCP</strong>
          </button>
          <MCPPermissionsManager
            connected
            onPolicyChange={() => {
              setRepoRefresh((value) => value + 1);
              onPolicyChange?.();
            }}
          />
        </>
      ) : !repo ? (
        <>
          <div className="search-field">
            <Search size={18} />
            <input
              aria-label="Tìm kho mã trên trang"
              placeholder={
                prToolsEnabled ? 'Tìm kho mã đã cấp phép MCP…' : 'Tìm kho mã trên trang này…'
              }
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          {prToolsEnabled && (
            <div className="mcp-picker-bar">
              <div className="mcp-picker-summary">
                <ShieldCheck size={15} />
                <span>
                  Chỉ hiển thị kho mã đã cấp phép MCP (<strong>{permittedRepos.length}</strong>)
                </span>
              </div>
              <button type="button" className="mcp-manage-btn" onClick={() => setManagingMcp(true)}>
                <ShieldCheck size={14} />
                Cấp phép / Đổi quyền MCP
              </button>
            </div>
          )}
          <div className="list-heading">
            <span>{prToolsEnabled ? 'KHO MÃ ĐÃ CẤP PHÉP MCP' : 'KHO MÃ CỦA BẠN'}</span>
            {loading && <Spinner />}
          </div>
          <div className="repo-list">
            {filteredRepos.map((r) => {
              const allowed = r.mcp_allowed === true;
              const scopeLabel =
                r.mcp_scope === 'read'
                  ? 'MCP · Chỉ đọc'
                  : r.mcp_scope === 'read_write'
                    ? 'MCP · Đọc + Ghi'
                    : 'MCP';
              return (
                <button
                  type="button"
                  className={`repo-row ${allowed ? 'is-mcp-allowed' : ''}`}
                  key={r.full_name}
                  onClick={() => {
                    setRepo(r);
                    setBase(r.default_branch || 'main');
                  }}
                >
                  <span className={`repo-icon ${allowed ? 'is-mcp-allowed' : ''}`}>
                    <Github size={19} />
                  </span>
                  <span className="row-text">
                    <span className="repo-title-line">
                      <strong>{r.full_name}</strong>
                      {r.private && (
                        <span className="repo-private-tag" title="Kho mã riêng tư">
                          <LockKeyhole size={11} />
                          Riêng tư
                        </span>
                      )}
                    </span>
                    <small>{r.description || 'Chọn kho mã để xem PR, nhánh hoặc commit'}</small>
                  </span>
                  <span className="repo-row-meta">
                    {allowed && (
                      <span
                        className={`mcp-allowed mcp-repo-badge ${r.mcp_scope === 'read' ? 'scope-read' : ''}`}
                      >
                        <ShieldCheck size={11} />
                        {scopeLabel}
                      </span>
                    )}
                    <ChevronRight size={17} />
                  </span>
                </button>
              );
            })}
            {!loading && !filteredRepos.length && (
              <div className="empty-state">
                {prToolsEnabled ? (
                  <div className="mcp-picker-empty">
                    <p>Chưa có kho mã nào trong allowlist MCP khớp với tìm kiếm.</p>
                    <button
                      type="button"
                      className="mcp-add-btn"
                      onClick={() => setManagingMcp(true)}
                    >
                      <Plus size={14} />
                      Mở trang cấp phép MCP
                    </button>
                  </div>
                ) : (
                  'Không có kho mã phù hợp. Thử trang khác hoặc kiểm tra quyền token.'
                )}
              </div>
            )}
          </div>
          <Pagination page={page} next={repos.has_next} loading={loading} change={setPage} />
        </>
      ) : (
        <>
          <button
            className="back-link"
            onClick={() => {
              setRepo(null);
              setChangePage(1);
            }}
          >
            <ArrowLeft size={15} />
            Kho mã<span>/</span>
            <strong>{repo.full_name}</strong>
          </button>
          <div className="segmented">
            {(
              [
                { id: 'pr', label: 'Yêu cầu hợp nhất', icon: GitPullRequest },
                { id: 'compare', label: 'So sánh nhánh', icon: GitBranch },
                { id: 'commit', label: 'Bản ghi thay đổi', icon: GitCommitHorizontal },
              ] as const
            ).map((tab) => (
              <button
                key={tab.id}
                className={kind === tab.id ? 'selected' : ''}
                onClick={() => {
                  if (kind === tab.id) return;
                  setKind(tab.id);
                  setSelected('');
                  setChangePage(1);
                  setChoices({ items: [], has_next: false });
                  setLoading(true);
                }}
              >
                <tab.icon size={16} />
                {tab.label}
              </button>
            ))}
          </div>
          {kind === 'pr' && (
            <div className="pr-filter">
              <label htmlFor="pr-status">Trạng thái PR</label>
              <select
                id="pr-status"
                value={prState}
                onChange={(e) => {
                  setPrState(e.target.value);
                  setChangePage(1);
                }}
              >
                <option value="open">Đang mở</option>
                <option value="closed">Đã đóng</option>
                <option value="all">Tất cả</option>
              </select>
            </div>
          )}
          {loading ? (
            <div className="empty-state">
              <Spinner />
              Đang lấy thay đổi từ GitHub…
            </div>
          ) : kind === 'compare' ? (
            <div className="compare-fields">
              <label>
                Nhánh gốc
                <input
                  list="branch-options"
                  value={base}
                  onChange={(e) => setBase(e.target.value)}
                />
              </label>
              <ArrowRight size={20} />
              <label>
                Nhánh cần so sánh
                <input
                  list="branch-options"
                  placeholder="feature/my-change"
                  value={head}
                  onChange={(e) => setHead(e.target.value)}
                />
              </label>
              <datalist id="branch-options">
                {choices.items.map((c) => (
                  <option key={c.name} value={c.name} />
                ))}
              </datalist>
            </div>
          ) : (
            <div className="change-list">
              {choices.items.map((c) => {
                const value = kind === 'pr' ? String(c.number) : c.sha!;
                return (
                  <button
                    key={value}
                    className={`change-row ${selected === value ? 'chosen' : ''}`}
                    onClick={() => setSelected(value)}
                  >
                    <span className="choice-radio">
                      {selected === value && <Check size={12} />}
                    </span>
                    <span className="row-text">
                      <strong>{kind === 'pr' ? c.title : c.message}</strong>
                      <small>
                        {kind === 'pr'
                          ? `#${c.number} · ${c.head} → ${c.base}`
                          : c.sha?.slice(0, 12)}
                      </small>
                    </span>
                    {kind === 'pr' ? (
                      <GitPullRequest size={17} />
                    ) : (
                      <GitCommitHorizontal size={17} />
                    )}
                  </button>
                );
              })}
              {!choices.items.length && (
                <div className="empty-state">Chưa có thay đổi trên trang này.</div>
              )}
            </div>
          )}
          {kind === 'commit' && (
            <label className="manual-sha">
              Hoặc nhập mã commit
              <input
                placeholder="Mã commit hoặc tên nhánh"
                value={selected}
                onChange={(e) => setSelected(e.target.value)}
              />
            </label>
          )}
          <div className="picker-footer">
            <Pagination
              page={changePage}
              next={choices.has_next}
              loading={loading}
              change={setChangePage}
            />
            <button className="button primary" disabled={!canPreview} onClick={preview}>
              {previewing ? <Spinner /> : <FileCode2 size={16} />}Xem trước thay đổi
              <ArrowRight size={16} />
            </button>
          </div>
        </>
      )}
    </div>
  );
}

export async function readPatch(file: File) {
  if (file.size > MAX_BYTES) throw new Error('Bản vá vượt giới hạn 1 MB.');
  return (await file.text()).replace(/^\uFEFF/, '');
}
