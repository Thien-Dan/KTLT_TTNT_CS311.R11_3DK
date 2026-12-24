export type Selection = {
  kind: 'pr' | 'compare' | 'commit';
  owner: string;
  repo: string;
  pr_number?: number;
  base?: string;
  head?: string;
  commit?: string;
};
export function parsePrUrl(value: string): Selection | null {
  try {
    const url = new URL(value);
    if (
      url.protocol !== 'https:' ||
      url.hostname !== 'github.com' ||
      url.username ||
      url.password ||
      url.port ||
      url.search ||
      url.hash
    )
      return null;
    const parts = url.pathname.split('/');
    parts.shift();
    if (parts.at(-1) === '') parts.pop();
    if (parts.length !== 4 || parts[2] !== 'pull' || !parts[0] || !parts[1]) return null;
    const number = Number(parts[3]);
    if (!Number.isSafeInteger(number) || number < 1 || String(number) !== parts[3]) return null;
    return { kind: 'pr', owner: parts[0], repo: parts[1], pr_number: number };
  } catch {
    return null;
  }
}

export type Preview = { diff: string; sha256: string; label: string; selection?: Selection };
export type Citation = {
  rule_id: string;
  title: string;
  standard?: string;
  excerpt?: string;
  url: string;
};
export type Issue = {
  finding_id?: string | null;
  assumptions?: string[];
  evidence_status?: string;
  code_evidence?: { file_path: string; line_number: number; excerpt: string }[];
  file_path: string;
  line_number: number;
  severity: string;
  confidence?: number | null;
  description: string;
  suggested_fix: string;
  suggestion?: string | null;
  suggestion_line?: number | null;
  suggestion_status?: string;
  suggestion_error?: string | null;
  category?: string;
  review_status?: string;
  citations?: Citation[];
};
export type Session = {
  thread_id: string;
  status: string;
  issues: Issue[];
  completed_files: string[];
  total_files: number;
  skipped_files?: { file_path: string; reason: string }[];
  budget_stop?: string | null;
  attempted_files?: string[];
  review_revision?: number;
  approval_deadline?: string | null;
  file_coverage?: Record<
    string,
    {
      coverage_status: string;
      planned_units: number;
      units: {
        execution_status?: string;
        roles?: Record<string, { execution_status?: string; coverage_status?: string }>;
      }[];
      missing_context: string[];
    }
  >;
  token_usage: Record<string, number>;
  summary: string;
  complete: boolean;
  error?: string;
  verdict?: string;
  report?: string;
  knowledge: Citation[];
  review_source?: { label?: string; kind?: 'pr' | 'commit' | 'compare' | 'patch' | 'general' };
  github_pr?: { owner: string; repo: string; pr_number: number; head_sha: string } | null;
  publishing_available: boolean;
  mcp_repo_scope?: 'read' | 'read_write' | null;
  can_reopen_pr_review?: boolean;
  published_comments?: unknown[];
  multi_agent_findings?: Record<string, Issue[]>;
};
export type Summary = Pick<Session, 'thread_id' | 'status' | 'completed_files' | 'total_files'> & {
  issues_count: number;
};
export type Repo = {
  full_name: string;
  description?: string;
  private: boolean;
  default_branch?: string;
  mcp_allowed?: boolean;
  mcp_scope?: 'read' | 'read_write' | null;
};
export type MCPRepoEntry = {
  full_name: string;
  scope: 'read' | 'read_write';
  source?: string;
};
export type MCPInfo = {
  server: string;
  allowed_repository_count: number;
  allowed_repositories?: MCPRepoEntry[];
  tools: { name: string; scope: 'read' | 'write' }[];
  recent_calls: {
    id: string;
    timestamp: string;
    operation: string;
    scope: 'read' | 'write';
    result: string;
    duration_ms: number;
    subject?: { repo?: string; pr_number?: number };
  }[];
};
export type Choice = {
  number?: number;
  title?: string;
  head?: string;
  base?: string;
  sha?: string;
  message?: string;
  name?: string;
};
export type Page<T> = { items: T[]; has_next: boolean };
export type Trace = {
  event: string;
  agent_role?: string;
  thought?: string;
  action?: string;
  observation?: string;
  step_number?: number;
  status?: string;
  node?: string;
  phase?: string;
  duration_ms?: number;
  file_path?: string;
};
export type Connection = { id: string; login: string; expired?: boolean };
export type ConnectionStatus =
  'checking' | 'connected' | 'expired' | 'unavailable' | 'disconnected';
export const MAX_BYTES = 1_000_000;
export const hasCredential = (value: string) =>
  /(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{20,}|Bearer\s+[A-Za-z0-9._-]{16,}/i.test(value);
export const statusLabel: Record<string, string> = {
  draft: 'Đang thảo luận',
  running: 'Đang phân tích',
  pause_requested: 'Đang tạm dừng',
  paused: 'Đã tạm dừng',
  awaiting_review: 'Chờ bạn duyệt',
  completed: 'Hoàn tất',
  incomplete: 'Chưa phân tích đầy đủ',
  failed: 'Phân tích thất bại',
};
export const isBusy = (status?: string) => status === 'running' || status === 'pause_requested';

export function storedConnection(): Connection | null {
  try {
    const value = JSON.parse(sessionStorage.getItem('reviewdesk.connection') || 'null');
    return typeof value?.id === 'string' &&
      !!value.id &&
      typeof value?.login === 'string' &&
      !!value.login
      ? { id: value.id, login: value.login, ...(value.expired === true ? { expired: true } : {}) }
      : null;
  } catch {
    return null;
  }
}
export function saveConnection(value: Connection | null) {
  if (value) sessionStorage.setItem('reviewdesk.connection', JSON.stringify(value));
  else sessionStorage.removeItem('reviewdesk.connection');
}
export function expireConnection(handle?: string) {
  const current = storedConnection();
  if (current?.id !== handle || current?.expired) return;
  if (current) saveConnection({ ...current, expired: true });
  window.dispatchEvent(new CustomEvent('reviewdesk:expired', { detail: { connectionId: handle } }));
}
export class APIError extends Error {
  status: number;
  constructor(message: string, status = 0) {
    super(message);
    this.status = status;
  }
}
export function headers(): Record<string, string> {
  const connection = storedConnection();
  return connection ? { 'X-Review-Session': connection.id } : {};
}
export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  let response: Response;
  const requestHeaders = new Headers(options.headers);
  const connection = storedConnection();
  if (connection && !requestHeaders.has('X-Review-Session'))
    requestHeaders.set('X-Review-Session', connection.id);
  if (options.body && !requestHeaders.has('Content-Type'))
    requestHeaders.set('Content-Type', 'application/json');
  const handle = requestHeaders.get('X-Review-Session') || undefined;
  try {
    response = await fetch(path, {
      ...options,
      headers: requestHeaders,
      signal: options.signal || AbortSignal.timeout(70_000),
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error;
    throw new APIError('Không kết nối được máy chủ. Kiểm tra máy chủ rồi thử lại.');
  }
  if (options.signal?.aborted) throw new DOMException('Aborted', 'AbortError');
  if (!response.ok) {
    if (
      response.status === 401 &&
      !(path.endsWith('/connection') && ['POST', 'DELETE'].includes(options.method || 'GET'))
    )
      expireConnection(handle);
    const data = await response.json().catch(() => ({}));
    throw new APIError(
      typeof data.detail === 'string'
        ? data.detail
        : `Yêu cầu không thành công (${response.status}).`,
      response.status,
    );
  }
  return response.json() as Promise<T>;
}
const github = '/api/v1/github';
const reviews = '/api/v1/reviews';
export const api = {
  deleteSession: (id: string) =>
    request<{ status: string }>(`${reviews}/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  prepare: (id: string, preview: Preview | null) =>
    request<ChatSnapshot>(`${reviews}/prepare`, {
      method: 'POST',
      body: JSON.stringify({
        thread_id: id,
        ...(preview
          ? {
              ...(preview.selection
                ? { github_selection: preview.selection }
                : { diff: preview.diff, label: preview.label }),
              expected_diff_sha256: preview.sha256,
            }
          : {}),
      }),
    }),
  conversation: (id: string, signal?: AbortSignal, before?: number) =>
    request<Conversation>(
      `${reviews}/${encodeURIComponent(id)}/conversation${before ? `?before=${before}` : ''}`,
      { signal },
    ),
  message: (id: string, message: string, request_id: string, intent: ChatMode) =>
    request<ChatTurn>(`${reviews}/${encodeURIComponent(id)}/messages`, {
      method: 'POST',
      body: JSON.stringify({ message, request_id, intent }),
    }),
  cancelMessage: (id: string, turn: number) =>
    request<ChatTurn>(`${reviews}/${encodeURIComponent(id)}/messages/${turn}/cancel`, {
      method: 'POST',
    }),
  snapshot: (id: string) =>
    request<ChatSnapshot & { diff: string }>(`${reviews}/${encodeURIComponent(id)}/snapshot`),
  health: () => request<{ mode: string; pr_tools_enabled?: boolean }>('/healthz'),
  prTools: (signal?: AbortSignal) => request<MCPInfo>(`${github}/pr-tools`, { signal }),
  setMcpRepo: (full_name: string, scope: 'read' | 'read_write') =>
    request<{
      entry: MCPRepoEntry;
      allowed_repository_count: number;
      allowed_repositories: MCPRepoEntry[];
    }>(`${github}/pr-tools/repositories`, {
      method: 'PUT',
      body: JSON.stringify({ full_name, scope }),
    }),
  removeMcpRepo: (full_name: string) =>
    request<{
      removed: string;
      allowed_repository_count: number;
      allowed_repositories: MCPRepoEntry[];
    }>(
      `${github}/pr-tools/repositories/${full_name.split('/').map(encodeURIComponent).join('/')}`,
      {
        method: 'DELETE',
      },
    ),
  connection: (signal?: AbortSignal) =>
    request<{ connected: boolean; login?: string }>(`${github}/connection`, { signal }),
  connect: async (token: string, signal?: AbortSignal) => {
    if (
      location.protocol !== 'https:' &&
      !['127.0.0.1', 'localhost', '[::1]'].includes(location.hostname)
    )
      throw new APIError('Nhập mã truy cập cần HTTPS hoặc chạy ứng dụng trên localhost.');
    const previous = storedConnection();
    try {
      const result = await request<{ connection_id: string; login: string }>(
        `${github}/connection`,
        { method: 'POST', body: JSON.stringify({ token }), signal },
      );
      const connection = { id: result.connection_id, login: result.login };
      saveConnection(connection);
      if (previous && previous.id !== connection.id)
        void request(`${github}/connection`, {
          method: 'DELETE',
          headers: { 'X-Review-Session': previous.id },
          signal: AbortSignal.timeout(5000),
        }).catch(() => undefined);
      return connection;
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') throw error;
      if (error instanceof APIError && [400, 401].includes(error.status))
        throw new APIError(
          'Không xác thực được GitHub. Kiểm tra mã truy cập và quyền kho mã.',
          error.status,
        );
      throw new APIError('Chưa kết nối được máy chủ hoặc GitHub. Hãy thử lại khi kết nối ổn định.');
    }
  },
  disconnect: async () => {
    try {
      if (storedConnection()) await request(`${github}/connection`, { method: 'DELETE' });
    } finally {
      saveConnection(null);
    }
  },
  repos: (page = 1, signal?: AbortSignal, mcpOnly = false) =>
    request<Page<Repo>>(`${github}/repositories?page=${page}${mcpOnly ? '&mcp_only=true' : ''}`, {
      signal,
    }),
  choices: (repo: string, kind: string, page: number, state: string, signal?: AbortSignal) =>
    request<Page<Choice>>(
      `${github}/repositories/${repo.split('/').map(encodeURIComponent).join('/')}/${kind}?page=${page}&state=${state}`,
      { signal },
    ),
  preview: (selection: Selection) =>
    request<Preview>(`${github}/preview`, { method: 'POST', body: JSON.stringify(selection) }),
  sessions: () => request<Summary[]>(`${reviews}?limit=50`),
  session: (id: string, signal?: AbortSignal) =>
    request<Session>(`${reviews}/${encodeURIComponent(id)}`, { signal }),
  start: (preview: Preview, task: string) =>
    request<{ thread_id: string }>(reviews, {
      method: 'POST',
      body: JSON.stringify({
        ...(preview.selection ? { github_selection: preview.selection } : { diff: preview.diff }),
        expected_diff_sha256: preview.sha256,
        task_description: task,
      }),
    }),
  action: (id: string, action: string, payload?: unknown) =>
    request(`${reviews}/${encodeURIComponent(id)}/${action}`, {
      method: 'POST',
      ...(payload ? { body: JSON.stringify(payload) } : {}),
    }),
};

export type ChatMode = 'auto' | 'discuss' | 'review';
export type FindingEdit = {
  finding_id?: string | null;
  finding_index: number;
  description?: string | null;
  suggested_fix?: string | null;
  dismiss: boolean;
};
export type ChatSource = {
  id: string;
  kind: 'diff' | 'source' | 'review' | 'finding' | 'standard' | 'history';
  title: string;
  excerpt: string;
  url?: string;
  file_path?: string;
  snapshot_sha256?: string;
};
export type ChatSnapshot = {
  thread_id: string;
  sha256: string;
  source: { kind: string; label: string };
  has_snapshot: boolean;
  file_count: number;
};
export type ChatTurn = {
  id: number;
  request_id: string;
  message: string;
  intent: 'review' | 'discuss' | 'pause' | 'resume' | 'retry' | 'status' | 'publish';
  status: string;
  error?: string;
  progress?: string;
  answer?: {
    answer?: string;
    citations?: ChatSource[];
    suggestions?: string[];
    suggested_edits?: FindingEdit[];
    system_action?: string;
    token_usage?: Record<string, number>;
  };
};
export type Conversation = { snapshot: ChatSnapshot; turns: ChatTurn[]; has_more: boolean };
export async function patchPreview(text: string): Promise<Preview> {
  const diff = text.trim();
  const bytes = new TextEncoder().encode(diff);
  if (!diff.startsWith('diff --git '))
    throw new APIError('Cần unified git diff bắt đầu bằng “diff --git”.');
  if (bytes.length > MAX_BYTES)
    throw new APIError('Bản vá vượt giới hạn 1 MB. Hãy chia nhỏ thay đổi.');
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  return {
    diff,
    label: 'Bản vá đính kèm',
    sha256: [...new Uint8Array(hash)].map((v) => v.toString(16).padStart(2, '0')).join(''),
  };
}
export function download(name: string, value: string) {
  const url = URL.createObjectURL(new Blob([value], { type: 'text/plain;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Fetch-based SSE supports session headers, complete frames and reconnect cursors. */
export async function traceStream(
  id: string,
  signal: AbortSignal,
  onEvent: (event: Trace) => void,
  onError: (value: boolean) => void,
  position = { value: '' },
) {
  let cursor = position.value;
  while (!signal.aborted) {
    try {
      const handle = storedConnection()?.id;
      const response = await fetch(`${reviews}/${encodeURIComponent(id)}/trace`, {
        signal,
        headers: { ...headers(), ...(cursor ? { 'Last-Event-ID': cursor } : {}) },
      });
      if (signal.aborted) return;
      if (!response.ok || !response.body) {
        if (response.status === 401) {
          expireConnection(handle);
          return;
        }
        if (response.status === 400 || response.status === 403 || response.status === 404) {
          onError(true);
          return;
        }
        throw new Error('Stream unavailable');
      }
      onError(false);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let pending = '',
        event = 'message',
        eventId = '',
        data: string[] = [];
      try {
        while (!signal.aborted) {
          const { done, value } = await reader.read();
          if (done) break;
          pending += decoder.decode(value, { stream: true });
          let end: number;
          while ((end = pending.indexOf('\n')) !== -1) {
            const line = pending.slice(0, end).replace(/\r$/, '');
            pending = pending.slice(end + 1);
            if (line === '') {
              if (eventId) {
                cursor = eventId;
                position.value = cursor;
              }
              const payload = data.join('\n').trim();
              if (event !== 'heartbeat' && payload) {
                const parsed = JSON.parse(payload) as Trace;
                onEvent({ ...parsed, event });
                if (event === 'error') return;
                if (event === 'status' && !isBusy(parsed.status)) return;
              }
              event = 'message';
              eventId = '';
              data = [];
            } else if (line.startsWith('event:')) event = line.slice(6).trimStart();
            else if (line.startsWith('id:')) eventId = line.slice(3).trimStart();
            else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
          }
        }
      } finally {
        await reader.cancel().catch(() => undefined);
        reader.releaseLock();
      }
    } catch {
      if (signal.aborted) return;
      onError(true);
    }
    await new Promise<void>((resolve) => {
      const onAbort = () => {
        clearTimeout(timer);
        resolve();
      };
      const timer = setTimeout(() => {
        signal.removeEventListener('abort', onAbort);
        resolve();
      }, 2000);
      signal.addEventListener('abort', onAbort, { once: true });
    });
  }
}
