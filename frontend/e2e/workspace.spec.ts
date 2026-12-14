import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import type { ChatTurn } from '../src/api';
import { parsePrUrl } from '../src/api';

const diff =
  'diff --git a/auth.py b/auth.py\n--- a/auth.py\n+++ b/auth.py\n@@ -1 +1 @@\n-old = 1\n+new = 2\n';
const selection = { owner: 'team', repo: 'review-agent', kind: 'commit', commit: 'b'.repeat(40) };
const citation = {
  rule_id: 'CWE-89',
  title: 'SQL injection',
  excerpt: 'Dùng tham số truy vấn đã ràng buộc.',
  url: 'https://cwe.mitre.org/data/definitions/89.html',
};
const makeSession = () => ({
  thread_id: 'review-demo',
  status: 'awaiting_review',
  total_files: 1,
  completed_files: ['auth.py'],
  issues: [
    {
      file_path: 'auth.py',
      line_number: 2,
      severity: 'critical',
      description: 'Truy vấn SQL dùng dữ liệu chưa kiểm tra',
      suggested_fix: 'Dùng tham số truy vấn đã ràng buộc',
      citations: [citation],
    },
    {
      file_path: 'auth.py',
      line_number: 4,
      severity: 'warning',
      description: 'Thiếu kiểm tra dữ liệu',
      suggested_fix: 'Kiểm tra dữ liệu đầu vào',
      citations: [citation],
    },
  ],
  token_usage: { total_tokens: 120 },
  knowledge: [citation],
  complete: true,
  summary: 'Kiểm tra finished',
  error: null as string | null,
  report: '',
  verdict: '',
  review_source: { label: 'team/review-agent · bbbbbbbb' },
  github_pr: null as { owner: string; repo: string; pr_number: number; head_sha: string } | null,
  publishing_available: false,
  published_comments: [] as unknown[],
  skipped_files: [] as { file_path: string; reason: string }[],
});
async function mockBackend(page: Page, initialStatus?: string) {
  const state = {
    session: makeSession(),
    connected: false,
    connectionId: 'opaque-test-handle',
    connectionChecks: 0,
    connectCalls: 0,
    disconnectCalls: 0,
    decision: null as Record<string, unknown> | null,
    start: null as Record<string, unknown> | null,
    lastCursor: '',
    traceCalls: 0,
    reject: false,
    turns: [] as ChatTurn[],
    chatCalls: 0,
    reviewCalls: 0,
    deleted: false,
    deleteCalls: 0,
    snapshot: {
      thread_id: 'review-demo',
      sha256: 'a'.repeat(64),
      has_snapshot: true,
      file_count: 1,
      source: { kind: 'commit', label: 'team/review-agent · bbbbbbbb' },
    },
  };
  if (initialStatus) state.session.status = initialStatus;
  await page.route('**/healthz', (route) => route.fulfill({ json: { mode: 'multi-agent' } }));
  await page.route('**/api/v1/**', async (route) => {
    const request = route.request(),
      path = new URL(request.url()).pathname;
    let result: unknown = {};
    if (path.endsWith('/connection')) {
      if (request.method() === 'POST') {
        state.connectCalls++;
        if (state.reject)
          return route.fulfill({ status: 401, json: { detail: 'Invalid credential' } });
        state.connected = true;
        state.connectionId = `opaque-test-handle-${state.connectCalls}`;
        result = { connection_id: state.connectionId, login: 'reviewer' };
      } else if (request.method() === 'DELETE') {
        state.disconnectCalls++;
        if (request.headers()['x-review-session'] === state.connectionId) state.connected = false;
      } else {
        state.connectionChecks++;
        const handle = request.headers()['x-review-session'];
        if (handle && (!state.connected || handle !== state.connectionId))
          return route.fulfill({ status: 401, json: { detail: 'Phiên kết nối đã hết hạn.' } });
        result = { connected: state.connected, login: 'reviewer' };
      }
    } else if (path.endsWith('/github/repositories'))
      result = {
        items: [
          {
            full_name: 'team/review-agent',
            description: 'Kiểm tra code with agents',
            private: true,
          },
        ],
        has_next: false,
      };
    else if (path.endsWith('/commits'))
      result = {
        items: [{ sha: 'b'.repeat(40), message: 'Improve authentication checks' }],
        has_next: false,
      };
    else if (path.endsWith('/pulls'))
      result = {
        items: [{ number: 3, title: 'Improve authentication', head: 'feature', base: 'main' }],
        has_next: false,
      };
    else if (path.endsWith('/branches'))
      result = { items: [{ name: 'main' }, { name: 'feature' }], has_next: false };
    else if (path.endsWith('/preview'))
      result = {
        diff,
        sha256: 'a'.repeat(64),
        label: 'team/review-agent · bbbbbbbb',
        selection: request.postDataJSON(),
      };
    else if (path === '/api/v1/reviews') {
      if (request.method() === 'POST') {
        state.start = request.postDataJSON();
        const target = state.start?.github_selection as
          { kind?: string; pr_number?: number } | undefined;
        if (target?.kind === 'pr') {
          state.session.github_pr = {
            owner: 'team',
            repo: 'review-agent',
            pr_number: target.pr_number!,
            head_sha: 'b'.repeat(40),
          };
          state.session.publishing_available = true;
        }
        result = { thread_id: 'review-demo', status: 'running' };
      } else result = !state.deleted && (state.start || initialStatus) ? [state.session] : [];
    } else if (path.endsWith('/reviews/review-demo') && request.method() === 'DELETE') {
      state.deleted = true;
      state.deleteCalls++;
      result = { thread_id: 'review-demo', status: 'deleted' };
    } else if (path.endsWith('/prepare')) {
      state.start = request.postDataJSON();
      const target = state.start?.github_selection as
        { kind?: string; pr_number?: number } | undefined;
      if (target?.kind === 'pr') {
        state.session.github_pr = {
          owner: 'team',
          repo: 'review-agent',
          pr_number: target.pr_number!,
          head_sha: 'b'.repeat(40),
        };
        state.session.publishing_available = true;
      }
      state.snapshot.has_snapshot = !!(state.start?.diff || target);
      state.session.status = 'draft';
      state.session.issues = [];
      result = state.snapshot;
    } else if (path.endsWith('/conversation')) {
      result = { snapshot: state.snapshot, turns: state.turns, has_more: false };
    } else if (path.endsWith('/snapshot')) {
      result = { ...state.snapshot, diff };
    } else if (path.endsWith('/messages')) {
      state.chatCalls++;
      const body = request.postDataJSON();
      const review =
        body.intent === 'review' ||
        (body.intent === 'auto' &&
          state.session.status === 'draft' &&
          /^Review/i.test(body.message));
      if (review) {
        state.reviewCalls++;
        state.session.status = 'awaiting_review';
        state.session.issues = makeSession().issues;
      }
      const turn: ChatTurn = {
        id: state.turns.length + 1,
        request_id: body.request_id,
        message: body.message,
        intent: review ? 'review' : 'discuss',
        status: 'completed',
        answer: review
          ? { answer: 'Đã bắt đầu phân tích theo yêu cầu.', system_action: 'review_started' }
          : {
              answer:
                'Thay đổi gán giá trị mới bằng 2. Đây là giải thích theo bản diff đã đính kèm.',
              citations: [
                {
                  id: 'diff:0:1-6',
                  kind: 'diff',
                  title: 'auth.py · dòng bản vá 1–6',
                  excerpt: diff,
                  snapshot_sha256: state.snapshot.sha256,
                },
              ],
              suggestions: ['Giải thích rủi ro của thay đổi'],
              suggested_edits:
                state.session.status === 'awaiting_review'
                  ? [
                      {
                        finding_index: 0,
                        suggested_fix: 'Dùng truy vấn tham số hóa theo đề xuất từ chat',
                        dismiss: false,
                      },
                    ]
                  : [],
              token_usage: { total_tokens: 26 },
            },
      };
      state.turns.push(turn);
      result = turn;
    } else if (path.endsWith('/trace')) {
      state.traceCalls++;
      state.lastCursor = request.headers()['last-event-id'] || '';
      if (state.lastCursor)
        return route.fulfill({
          headers: { 'content-type': 'text/event-stream' },
          body: 'event: step\nid: second\ndata: {"agent_role":"security","step_number":2,"thought":"Checked policy boundary","action":"inspect"}\n\nevent: status\nid: final2\ndata: {"status":"awaiting_review"}\n\n',
        });
      return route.fulfill({
        headers: { 'content-type': 'text/event-stream' },
        body: 'event: step\nid: first\ndata: {"agent_role":"security","step_number":1,"thought":"Checked query parameters","action":"inspect"}\n\nevent: status\nid: final\ndata: {"status":"awaiting_review"}\n\n',
      });
    } else if (path.endsWith('/decision')) {
      state.decision = request.postDataJSON();
      state.session.status = 'completed';
      state.session.report = '# Kiểm tra report\nHuman reviewed';
      state.session.verdict = 'changes_requested';
      result = state.session;
    } else if (path.endsWith('/resume')) {
      state.session.status = 'awaiting_review';
      result = { status: 'running' };
    } else if (path.endsWith('/pause')) {
      state.session.status = 'paused';
      result = { status: 'paused' };
    } else result = state.session;
    return route.fulfill({ json: result });
  });
  return state;
}
async function connect(page: Page) {
  await page.getByRole('button', { name: 'Kết nối GitHub', exact: true }).first().click();
  await page.getByLabel('Mã truy cập GitHub').fill('ghp_FAKE_TOKEN_FOR_TESTS_ONLY');
  await page
    .getByRole('dialog')
    .getByRole('button', { name: 'Kết nối GitHub', exact: true })
    .click();
  await expect(page.getByRole('dialog')).toBeHidden();
}

test('MCP picker shows only permitted repos and dedicated manager requires confirmation for grant/change', async ({
  page,
}) => {
  await mockBackend(page);
  const allowedRepos: Record<string, 'read' | 'read_write'> = {
    'team/review-agent': 'read_write',
  };
  await page.route('**/healthz', (route) =>
    route.fulfill({ json: { mode: 'multi-agent', pr_tools_enabled: true } }),
  );
  await page.route('**/api/v1/github/pr-tools', (route) =>
    route.fulfill({
      json: {
        server: 'pr-tools',
        allowed_repository_count: Object.keys(allowedRepos).length,
        allowed_repositories: Object.entries(allowedRepos).map(([full_name, scope]) => ({
          full_name,
          scope,
          source: full_name === 'team/review-agent' ? 'env' : 'custom',
        })),
        tools: [
          { name: 'get_pr_diff', scope: 'read' },
          { name: 'submit_review', scope: 'write' },
        ],
        recent_calls: [
          {
            id: 'read',
            timestamp: '2026-12-13T02:00:00Z',
            operation: 'get_pr_diff',
            scope: 'read',
            result: 'ok',
            duration_ms: 12,
          },
        ],
      },
    }),
  );
  await page.route('**/api/v1/github/pr-tools/repositories', async (route) => {
    const body = route.request().postDataJSON() as {
      full_name: string;
      scope: 'read' | 'read_write';
    };
    allowedRepos[body.full_name] = body.scope;
    await route.fulfill({
      json: {
        entry: { full_name: body.full_name, scope: body.scope, source: 'custom' },
        allowed_repository_count: Object.keys(allowedRepos).length,
        allowed_repositories: Object.entries(allowedRepos).map(([full_name, scope]) => ({
          full_name,
          scope,
        })),
      },
    });
  });
  await page.route('**/api/v1/github/pr-tools/repositories/*/*', async (route) => {
    const parts = new URL(route.request().url()).pathname.split('/');
    const fullName = `${decodeURIComponent(parts.at(-2)!)}/${decodeURIComponent(parts.at(-1)!)}`;
    delete allowedRepos[fullName];
    await route.fulfill({
      json: {
        removed: fullName,
        allowed_repository_count: Object.keys(allowedRepos).length,
        allowed_repositories: Object.entries(allowedRepos).map(([full_name, scope]) => ({
          full_name,
          scope,
        })),
      },
    });
  });
  await page.route(
    (url) => url.pathname === '/api/v1/github/repositories',
    (route) => {
      const mcpOnly = new URL(route.request().url()).searchParams.has('mcp_only');
      const allRepos = ['team/review-agent', 'team/outside'].map((full_name) => ({
        full_name,
        mcp_allowed: full_name in allowedRepos,
        mcp_scope: allowedRepos[full_name] ?? null,
      }));
      return route.fulfill({
        json: {
          items: mcpOnly ? allRepos.filter((r) => r.mcp_allowed) : allRepos,
          has_next: false,
        },
      });
    },
  );
  await page.goto('/');
  await connect(page);

  await page.getByRole('button', { name: 'MCP', exact: true }).click();
  const panel = page.getByRole('dialog', { name: 'MCP pr-tools' });
  await expect(panel.getByText('1 repo', { exact: true })).toBeVisible();
  await expect(panel.locator('.mcp-call-list')).toContainText('get_pr_diff');
  await expect(panel.locator('.mcp-call-list')).toContainText('Thành công');
  await panel.getByText('Danh sách tool MCP').click();
  await expect(panel.getByText('submit_review', { exact: true })).toBeVisible();
  await panel.getByRole('tab', { name: /Cấp phép & Đổi quyền/ }).click();
  await panel
    .getByRole('group', { name: 'Đổi quyền MCP cho team/review-agent' })
    .getByRole('button', { name: 'Chỉ đọc', exact: true })
    .click();
  const changeConfirm = page.getByRole('alertdialog', { name: 'Xác nhận thay đổi quyền MCP' });
  await expect(changeConfirm).toContainText('team/review-agent');
  await changeConfirm.getByRole('button', { name: 'Xác nhận đổi quyền', exact: true }).click();
  await expect(
    panel
      .getByRole('group', { name: 'Đổi quyền MCP cho team/review-agent' })
      .getByRole('button', { name: 'Chỉ đọc', exact: true }),
  ).toHaveClass(/active/);
  await panel.getByRole('button', { name: 'Đóng cửa sổ' }).click();

  await page.getByRole('button', { name: 'Chọn từ GitHub' }).click();
  const picker = page.getByRole('dialog');
  await expect(picker.getByRole('button', { name: /team\/review-agent/ })).toContainText(
    'MCP · Chỉ đọc',
  );
  await expect(picker.getByText('team/outside')).toHaveCount(0);

  await picker.getByRole('button', { name: 'Cấp phép / Đổi quyền MCP' }).click();
  const outsideRow = picker.locator('.mcp-perm-row', { hasText: 'team/outside' });
  await outsideRow.getByRole('button', { name: 'Cấp phép', exact: true }).click();
  const grantConfirm = page.getByRole('alertdialog', { name: 'Xác nhận cấp phép MCP' });
  await expect(grantConfirm).toContainText('team/outside');
  await grantConfirm.getByRole('button', { name: 'Hủy', exact: true }).click();
  await expect(grantConfirm).toHaveCount(0);
  await expect(outsideRow).toContainText('Chưa được cấp phép');

  await outsideRow.getByRole('button', { name: 'Cấp phép', exact: true }).click();
  await grantConfirm.getByRole('radio', { name: /Đọc \+ Ghi/ }).check();
  await grantConfirm.getByRole('button', { name: 'Xác nhận cấp phép', exact: true }).click();
  await expect(outsideRow).toContainText('Đọc + Ghi');

  await picker.getByRole('button', { name: /Quay lại chọn kho mã/ }).click();
  await expect(picker.getByRole('button', { name: /team\/outside/ })).toContainText(
    'MCP · Đọc + Ghi',
  );
});

test('commit selection → pinned preview → edited/dismissed human decision, with publishing off', async ({
  page,
}) => {
  const state = await mockBackend(page);
  await page.goto('/');
  await connect(page);
  const storage = await page.evaluate(() => JSON.stringify({ ...sessionStorage, ...localStorage }));
  expect(storage).not.toContain('ghp_FAKE');
  await page.getByRole('button', { name: 'Chọn từ GitHub' }).click();
  await page.getByRole('button', { name: /team\/review-agent/ }).click();
  await page.getByRole('button', { name: 'Bản ghi thay đổi', exact: true }).click();
  await page.getByRole('button', { name: /Improve authentication checks/ }).click();
  await page.getByRole('button', { name: 'Xem trước thay đổi', exact: true }).click();
  await expect(page.locator('.pending-snapshot')).toBeVisible();
  expect(state.start).toBeNull();
  expect(state.chatCalls).toBe(0);
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toHaveValue('');
  await page.getByRole('button', { name: /Xem bản thay đổi/ }).click();
  await expect(page.locator('.snapshot-code')).toContainText('+new = 2');
  await page.keyboard.press('Escape');
  await page.getByLabel('Tin nhắn kiểm tra').fill('Review thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(
    page.getByText('Truy vấn SQL dùng dữ liệu chưa kiểm tra', { exact: true }),
  ).toBeVisible();
  await page.screenshot({ path: 'test-results/review-findings.png', animations: 'disabled' });
  expect(state.start?.github_selection).toEqual(selection);
  expect(state.start?.expected_diff_sha256).toBe('a'.repeat(64));
  const first = page.locator('.finding').first(),
    second = page.locator('.finding').nth(1);
  await first.getByRole('button', { name: 'Chỉnh sửa' }).click();
  await page.getByLabel('Gợi ý sửa phát hiện 1').fill('Dùng tham số đã kiểm tra và ràng buộc');
  await second.getByRole('button', { name: 'Bỏ qua' }).click();
  await page.getByLabel('Lọc mức độ').selectOption('major');
  await page.getByLabel('Lọc mức độ').selectOption('all');
  await expect(page.getByLabel('Gợi ý sửa phát hiện 1')).toHaveValue(
    'Dùng tham số đã kiểm tra và ràng buộc',
  );
  await page.getByLabel('Tin nhắn kiểm tra').fill('Kiểm tra lại truy vấn');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(page.locator('.chat-markdown')).toContainText('Thay đổi gán giá trị mới bằng 2');
  await expect(page.getByLabel('Nhận xét chung')).toHaveValue('');
  await page.getByText('Tên người duyệt & ghi chú', { exact: true }).click();
  await page.getByLabel('Nhận xét chung').fill('Kiểm tra lại truy vấn');
  expect(state.reviewCalls).toBe(1);
  expect(state.decision).toBeNull();
  await expect(page.getByLabel('Khuyến nghị cho yêu cầu hợp nhất')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Mở phần gửi review' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Lưu kết quả kiểm tra', exact: true }).click();
  await expect(page.getByText('Hoàn tất', { exact: true }).first()).toBeVisible();
  expect(state.decision?.publish_to_github).toBe(false);
  expect(state.decision).not.toHaveProperty('merge_blocked');
  expect(state.decision?.updates).toEqual([
    {
      index: 0,
      description: 'Truy vấn SQL dùng dữ liệu chưa kiểm tra',
      suggested_fix: 'Dùng tham số đã kiểm tra và ràng buộc',
    },
    { index: 1, dismiss: true },
  ]);
  await page.getByRole('button', { name: 'Nguồn & báo cáo' }).click();
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Tải báo cáo Markdown' }).click();
  expect((await download).suggestedFilename()).toBe('bao-cao-review-demo.md');
});

test('sidebar collapses, remembers preference, and opens as an overlay on mobile', async ({
  page,
}) => {
  await mockBackend(page);
  await page.goto('/');
  const width = await page.locator('.sidebar').evaluate((el) => el.getBoundingClientRect().width);
  await page.getByRole('button', { name: 'Thu gọn thanh bên' }).click();
  await expect(page.locator('.app-shell')).toHaveClass(/sidebar-collapsed/);
  await expect
    .poll(() => page.locator('.sidebar').evaluate((el) => el.getBoundingClientRect().width))
    .toBeLessThan(width / 2);
  await page.reload();
  await expect(page.locator('.app-shell')).toHaveClass(/sidebar-collapsed/);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: 'Mở thanh bên', exact: true }).click();
  await expect(page.getByLabel('Tìm lượt kiểm tra')).toBeVisible();
  await page.getByRole('button', { name: 'Đóng menu' }).click();
  await expect(page.locator('.app-shell')).not.toHaveClass(/mobile-nav-open/);
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)).toBe(false);
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toBeVisible();
});

test('four reviewer lanes include tests and team citations open the trusted project source', async ({
  page,
}) => {
  const state = await mockBackend(page);
  const url =
    'https://github.com/se373agenticengineering/nhom-52/blob/main/knowledge/CONVENTIONS.md#L10';
  await page.route('**/api/v1/reviews/review-demo', (route) =>
    route.fulfill({
      json: {
        ...state.session,
        issues: state.session.issues.map((issue, index) =>
          index === 0
            ? { ...issue, citations: [{ ...citation, rule_id: 'CONV-001', url }] }
            : issue,
        ),
      },
    }),
  );
  await page.goto('/');
  await connect(page);
  await page.getByLabel('Chọn tệp bản vá').setInputFiles({
    name: 'change.patch',
    mimeType: 'text/plain',
    buffer: Buffer.from(diff),
  });
  await page.getByLabel('Tin nhắn kiểm tra').fill('Review thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await page.getByRole('button', { name: 'Hoạt động trợ lý', exact: true }).click();
  await expect(page.locator('.agent-lane')).toHaveCount(4);
  await expect(page.locator('.agent-lane').last()).toContainText('Kiểm thử');
  await page.locator('.review-tabs').getByRole('button').first().click();
  const source = page.locator('.finding').first().locator('.references details').first();
  await source.locator('summary').click();
  await expect(source.getByRole('link')).toHaveAttribute('href', url);
});

test('approval shows its deadline and sends the edited replacement code', async ({ page }) => {
  const state = await mockBackend(page);
  await page.route('**/api/v1/reviews/review-demo', (route) =>
    route.fulfill({
      json: {
        ...state.session,
        approval_deadline: '2099-01-01T00:00:00+00:00',
        issues: [
          { ...state.session.issues[0], suggestion: 'new = 3', suggestion_status: 'verified' },
        ],
      },
    }),
  );
  await page.goto('/');
  await connect(page);
  await page.getByLabel('Chọn tệp bản vá').setInputFiles({
    name: 'change.patch',
    mimeType: 'text/plain',
    buffer: Buffer.from(diff),
  });
  await page.getByLabel('Tin nhắn kiểm tra').fill('Review thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(page.getByText('Hạn chờ duyệt:', { exact: false })).toBeVisible();
  await page.locator('.finding').first().getByRole('button', { name: 'Chỉnh sửa' }).click();
  await expect(page.getByLabel('Code thay thế phát hiện 1')).toHaveValue('new = 3');
  await page.getByLabel('Code thay thế phát hiện 1').fill('new = 4');
  await page.getByRole('button', { name: 'Lưu kết quả kiểm tra', exact: true }).click();
  await expect(page.getByText('Hoàn tất', { exact: true }).first()).toBeVisible();
  expect((state.decision?.updates as { suggestion?: string }[])[0].suggestion).toBe('new = 4');
});

test('attachment waits for a real message; discussion persists and does not run analysis', async ({
  page,
}) => {
  const state = await mockBackend(page);
  await page.goto('/');
  await page
    .getByLabel('Chọn tệp bản vá')
    .setInputFiles({ name: 'change.patch', mimeType: 'text/plain', buffer: Buffer.from(diff) });
  await expect(page.locator('.pending-snapshot')).toContainText('change.patch');
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toHaveValue('');
  expect(state.start).toBeNull();
  expect(state.chatCalls).toBe(0);
  await page.getByLabel('Tin nhắn kiểm tra').fill('Giải thích logic thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(page.locator('.chat-markdown')).toContainText('giá trị mới bằng 2');
  expect(state.reviewCalls).toBe(0);
  await expect(page.locator('.review-panel')).toHaveCount(0);
  await expect(page.locator('.message.user')).toContainText('Giải thích logic thay đổi này');
  await page.reload();
  await expect(page.locator('.message.user')).toContainText('Giải thích logic thay đổi này');
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toBeEnabled();
  await page.getByRole('button', { name: 'Giải thích rủi ro của thay đổi', exact: true }).click();
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toHaveValue('Giải thích rủi ro của thay đổi');
  expect(state.chatCalls).toBe(1);
  await page.getByRole('button', { name: 'Lượt kiểm tra mới', exact: true }).click();
  await expect(page.getByRole('heading', { name: /Một góc nhìn mới/ })).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.getItem('reviewdesk.active'))).toBeNull();
});

test('bad token is cleared, token pasted into chat is never rendered or persisted', async ({
  page,
}) => {
  const state = await mockBackend(page);
  state.reject = true;
  await page.goto('/');
  await page.getByRole('button', { name: 'Kết nối GitHub', exact: true }).first().click();
  const input = page.getByLabel('Mã truy cập GitHub');
  await expect(input).toHaveAttribute('type', 'password');
  await input.fill('ghp_BAD_FAKE_CREDENTIAL');
  await page
    .getByRole('dialog')
    .getByRole('button', { name: 'Kết nối GitHub', exact: true })
    .click();
  await expect(input).toHaveValue('');
  await expect(page.getByRole('alert')).toContainText('Không xác thực');
  await page.keyboard.press('Escape');
  await page.getByLabel('Tin nhắn kiểm tra').fill('github_pat_SECRET_IN_CHAT');
  await page.getByLabel('Tin nhắn kiểm tra').press('Enter');
  await expect(page.getByRole('alert')).toContainText('Không gửi khóa truy cập');
  await expect(page.locator('.message-bubble')).toHaveCount(0);
  expect(state.chatCalls).toBe(0);
  expect(
    await page.evaluate(() => JSON.stringify({ ...sessionStorage, ...localStorage })),
  ).not.toContain('SECRET_IN_CHAT');
});

test('saved paused review resumes, timeline and skipped coverage are shown', async ({ page }) => {
  const state = await mockBackend(page, 'paused');
  state.session.complete = false;
  state.session.skipped_files = [
    { file_path: 'large.py', reason: 'File diff exceeds context budget' },
  ];
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.getByText('Kết quả chưa bao phủ toàn bộ thay đổi.')).toBeVisible();
  await expect(page.getByText('large.py', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Tiếp tục', exact: true }).click();
  await expect(page.locator('.status-chip')).toContainText('Chờ bạn duyệt');
  await page.getByRole('button', { name: 'Hoạt động trợ lý' }).click();
  await page.getByText('Bước 1', { exact: false }).first().click();
  await expect(page.getByText('Đã thực hiện một bước phân tích mã nguồn.').first()).toBeVisible();
  expect(state.traceCalls).toBeGreaterThanOrEqual(2);
});

test('partial coverage offers targeted retry without a warning panel', async ({ page }) => {
  const state = await mockBackend(page, 'incomplete');
  state.session.complete = false;
  state.session.completed_files = [];
  Object.assign(state.session, {
    attempted_files: ['auth.py'],
    file_coverage: {
      'auth.py': {
        coverage_status: 'partial',
        planned_units: 2,
        units: [{}],
        missing_context: ['Thiếu mã gọi hàm xác thực.'],
      },
    },
  });
  let retries = 0;
  await page.route('**/api/v1/reviews/review-demo/retry-missing', async (route) => {
    retries++;
    await route.fulfill({ json: { status: 'running' } });
  });
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.getByText('Phần phân tích chưa đầy đủ', { exact: true })).toHaveCount(0);
  await expect(page.getByText('Thiếu mã gọi hàm xác thực.', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Phân tích lại phần thiếu' }).click();
  await expect.poll(() => retries).toBe(1);
});

test('partial review still summarizes coverage in the report', async ({ page }) => {
  const state = await mockBackend(page, 'incomplete');
  state.session.complete = false;
  state.session.completed_files = [];
  state.session.issues = [];
  Object.assign(state.session, {
    file_coverage: {
      'auth.py': {
        coverage_status: 'partial',
        planned_units: 1,
        units: [
          {
            execution_status: 'completed',
            roles: {
              security: { execution_status: 'completed', coverage_status: 'full' },
              perf: { execution_status: 'completed', coverage_status: 'partial' },
              style: { execution_status: 'failed', coverage_status: 'partial' },
            },
          },
        ],
        missing_context: ['Nhánh chất lượng chưa trả kết quả hợp lệ.'],
      },
    },
  });
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.getByText('Tệp hoàn tất đầy đủ', { exact: true })).toBeVisible();
  await expect(page.getByText('Nhánh chất lượng chưa trả kết quả hợp lệ.')).toHaveCount(0);
  await page.getByRole('button', { name: 'Nguồn & báo cáo' }).click();
  await expect(page.locator('.report-lead')).toContainText('1 tệp đã được phân tích một phần');
});

test('budget exhaustion shows its cause and does not count deferred units as executed', async ({
  page,
}) => {
  const state = await mockBackend(page, 'incomplete');
  state.session.complete = false;
  state.session.completed_files = [];
  state.session.issues = [];
  Object.assign(state.session, {
    budget_stop: '[review_budget_exceeded] Đã hết ngân sách gọi mô hình (120/120 lượt).',
    file_coverage: {
      'auth.py': {
        coverage_status: 'partial',
        planned_units: 1,
        units: [{ execution_status: 'deferred' }],
        missing_context: ['Chưa chạy vì hết ngân sách.'],
      },
    },
  });
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(
    page.getByText(/Đã hết ngân sách gọi mô hình \(120\/120 lượt\)/).first(),
  ).toBeVisible();
  await expect(page.locator('.review-stats strong').first()).toHaveText('0 / 1');
  expect(state.reviewCalls).toBe(0);
});

test('chat PR URL previews before any analysis request', async ({ page }) => {
  const state = await mockBackend(page);
  await page.goto('/');
  await page.getByLabel('Tin nhắn kiểm tra').fill('https://github.com/team/review-agent/pull/3');
  await page.getByLabel('Tin nhắn kiểm tra').press('Enter');
  await expect(page.locator('.pending-snapshot')).toBeVisible();
  expect(state.start).toBeNull();
  await page.getByLabel('Tin nhắn kiểm tra').fill('Review thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(
    page.getByText('Truy vấn SQL dùng dữ liệu chưa kiểm tra', { exact: true }),
  ).toBeVisible();
  expect(state.start?.github_selection).toEqual({
    kind: 'pr',
    owner: 'team',
    repo: 'review-agent',
    pr_number: 3,
  });
  await page.getByRole('button', { name: 'Mở phần gửi review' }).click();
  await expect(page.getByRole('radio', { name: 'Chỉ lưu báo cáo' })).toBeChecked();
  await page.getByText('Tùy chọn thêm', { exact: true }).click();
  await page.getByLabel('Khuyến nghị cho yêu cầu hợp nhất').selectOption('block');
  await page.getByRole('button', { name: 'Chỉ lưu báo cáo', exact: true }).click();
  await expect(page.getByText('Hoàn tất', { exact: true }).first()).toBeVisible();
  expect(state.decision?.merge_blocked).toBe(true);
  expect(state.decision?.publish_to_github).toBe(false);
});

test('branch comparison and repeat-clicking a selected tab remain usable', async ({ page }) => {
  const state = await mockBackend(page);
  await page.goto('/');
  await connect(page);
  await page.getByRole('button', { name: 'Chọn từ GitHub' }).click();
  await page.getByRole('button', { name: /team\/review-agent/ }).click();
  await page.getByRole('button', { name: 'So sánh nhánh', exact: true }).click();
  await page.getByLabel('Nhánh cần so sánh').fill('feature');
  await page.getByRole('button', { name: 'So sánh nhánh', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Xem trước thay đổi', exact: true })).toBeEnabled();
  await page.getByRole('button', { name: 'Xem trước thay đổi', exact: true }).click();
  await page.getByLabel('Tin nhắn kiểm tra').fill('Review thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(
    page.getByText('Truy vấn SQL dùng dữ liệu chưa kiểm tra', { exact: true }),
  ).toBeVisible();
  expect(state.start?.github_selection).toEqual({
    owner: 'team',
    repo: 'review-agent',
    kind: 'compare',
    base: 'main',
    head: 'feature',
  });
});

test('a stale diff is rejected without losing the preview or starting a session', async ({
  page,
}) => {
  const state = await mockBackend(page);
  await page.route('**/api/v1/reviews/prepare', async (route) => {
    if (route.request().method() === 'POST')
      return route.fulfill({
        status: 409,
        json: { detail: 'Diff đã thay đổi. Hãy xem preview mới trước khi review.' },
      });
    return route.fallback();
  });
  await page.goto('/');
  await page.getByLabel('Tin nhắn kiểm tra').fill(diff);
  await page.getByLabel('Tin nhắn kiểm tra').press('Enter');
  await page.getByLabel('Tin nhắn kiểm tra').fill('Review thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Diff đã thay đổi');
  await expect(page.locator('.pending-snapshot')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Gửi tin nhắn', exact: true })).toBeEnabled();
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toHaveValue('Review thay đổi này');
  expect(state.start).toBeNull();
});

test('legacy empty review finishes without analysis, and its report is concise Vietnamese', async ({
  page,
}) => {
  const state = await mockBackend(page, 'awaiting_review');
  state.session.issues = [];
  state.session.complete = false;
  state.session.completed_files = Array.from({ length: 9 }, (_, i) => `file${i}.py`);
  state.session.total_files = 10;
  state.session.token_usage.total_tokens = 177087;
  state.session.summary = 'Thought: a very long internal English reasoning dump';
  state.session.report = '# Code Review Report\nInternal English reasoning';
  state.session.skipped_files = [
    {
      file_path: 'tools/convert_grounding_dino_to_hf.py',
      reason: 'File diff exceeds context budget; split it into smaller review units.',
    },
  ];
  let finishes = 0;
  await page.route('**/finish-empty', (route) => {
    finishes++;
    state.session.status = 'incomplete';
    state.session.verdict = 'incomplete';
    return route.fulfill({ json: { thread_id: 'review-demo', status: 'incomplete' } });
  });
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.locator('.status-chip')).toContainText('Chưa phân tích đầy đủ');
  await expect(page.getByRole('button', { name: 'Lưu kết quả kiểm tra', exact: true })).toHaveCount(
    0,
  );
  await expect(
    page.getByText('Thay đổi của tệp vượt giới hạn xử lý trong một lượt.', { exact: false }),
  ).toBeVisible();
  await page.getByRole('button', { name: 'Nguồn & báo cáo' }).click();
  await expect(page.locator('.report-lead')).toContainText('Đã phân tích 9/10 tệp.');
  await expect(page.locator('.report-lead')).toContainText('Không có phát hiện cần duyệt');
  await page.screenshot({ path: 'test-results/bao-cao-tieng-viet.png', animations: 'disabled' });
  const text = await page.locator('body').innerText();
  expect(text).not.toContain('Thought:');
  expect(text).not.toContain('Code Review Report');
  expect(text).not.toContain('context budget');
  expect(text).not.toContain('Chờ bạn duyệt');
  expect(state.start).toBeNull();
  expect(state.decision).toBeNull();
  expect(finishes).toBeGreaterThan(0);
  expect(state.session.token_usage.total_tokens).toBe(177087);
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Tải báo cáo Markdown' }).click();
  expect((await download).suggestedFilename()).toBe('bao-cao-review-demo.md');
});

for (const status of ['awaiting_review', 'completed', 'incomplete'] as const) {
  test(`PR decision remains accessible for ${status} review`, async ({ page }) => {
    const state = await mockBackend(page, status);
    state.session.github_pr = {
      owner: 'team',
      repo: 'review-agent',
      pr_number: 2,
      head_sha: 'b'.repeat(40),
    };
    state.session.publishing_available = true;
    state.session.complete = status !== 'incomplete';
    if (state.session.complete) state.session.issues = [];
    Object.assign(state.session, { can_reopen_pr_review: status !== 'awaiting_review' });
    let automaticFinishes = 0;
    let opens = 0;
    await page.route('**/finish-empty', (route) => {
      automaticFinishes++;
      return route.fulfill({ json: { status: 'completed' } });
    });
    await page.route('**/open-pr-review', (route) => {
      opens++;
      state.session.status = 'awaiting_review';
      Object.assign(state.session, { can_reopen_pr_review: false });
      return route.fulfill({ json: { status: 'awaiting_review' } });
    });
    await page.goto('/');
    await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
    await page.getByRole('button', { name: 'Đến phần duyệt' }).click();
    const approve = page.getByRole('radio', { name: 'Phê duyệt PR' });
    if (state.session.complete) await expect(approve).toBeEnabled();
    else {
      await expect(approve).toBeDisabled();
      await expect(page.locator('#approve-reason')).toContainText('phân tích chưa đầy đủ');
      await expect(page.getByRole('radio', { name: 'Yêu cầu sửa đổi' })).toBeEnabled();
    }
    expect(automaticFinishes).toBe(0);
    expect(opens).toBe(status === 'awaiting_review' ? 0 : 1);
    expect(state.decision).toBeNull();
  });
}

test('old English findings are localized explicitly without re-running analysis', async ({
  page,
}) => {
  const state = await mockBackend(page, 'awaiting_review');
  state.session.issues = [state.session.issues[0]];
  state.session.issues[0].description = 'Untrusted SQL query';
  state.session.issues[0].suggested_fix = 'Use bound parameters';
  await page.route('**/vietnamese', (route) =>
    route.fulfill({
      json: {
        translations: [
          {
            index: 0,
            description: 'Truy vấn SQL chưa kiểm tra dữ liệu',
            suggested_fix: 'Dùng tham số truy vấn được ràng buộc',
          },
        ],
        token_usage: { total_tokens: 15 },
      },
    }),
  );
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.getByText('Untrusted SQL query', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Hiển thị nhận xét bằng tiếng Việt' }).click();
  await expect(page.getByText('Truy vấn SQL chưa kiểm tra dữ liệu', { exact: true })).toBeVisible();
  await expect(
    page.getByText('Dùng tham số truy vấn được ràng buộc', { exact: true }),
  ).toBeVisible();
  expect(state.start).toBeNull();
});

test('reconnecting the same account preserves the open review', async ({ page }) => {
  await mockBackend(page);
  await page.goto('/');
  await connect(page);
  await page
    .getByLabel('Chọn tệp bản vá')
    .setInputFiles({ name: 'change.patch', mimeType: 'text/plain', buffer: Buffer.from(diff) });
  await page.getByLabel('Tin nhắn kiểm tra').fill('Review thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(page.locator('.review-panel')).toBeVisible();
  await page.locator('.topbar-github').click();
  await page.getByLabel('Mã truy cập GitHub').fill('ghp_FAKE_RECONNECT_TOKEN');
  await page
    .getByRole('dialog')
    .getByRole('button', { name: 'Kết nối bằng mã truy cập mới' })
    .click();
  await expect(page.getByRole('dialog')).toBeHidden();
  await expect(page.locator('.review-panel')).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.getItem('reviewdesk.active'))).toBe(
    'review-demo',
  );
});

test('chat proposals require an explicit draft action and never submit a human decision', async ({
  page,
}) => {
  const state = await mockBackend(page, 'awaiting_review');
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await page.getByLabel('Tin nhắn kiểm tra').fill('Đề xuất sửa phát hiện 1');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Điền vào bản nháp duyệt' })).toBeVisible();
  expect(state.decision).toBeNull();
  await expect(page.getByLabel('Gợi ý sửa phát hiện 1')).toHaveCount(0);
  await page.getByRole('button', { name: 'Điền vào bản nháp duyệt' }).click();
  await expect(page.getByLabel('Gợi ý sửa phát hiện 1')).toHaveValue(
    'Dùng truy vấn tham số hóa theo đề xuất từ chat',
  );
  await page.getByLabel('Gợi ý sửa phát hiện 1').fill('Bản nháp được người duyệt sửa tiếp');
  await page.getByLabel('Tin nhắn kiểm tra').fill('Giải thích thêm');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(page.locator('.chat-markdown')).toHaveCount(2);
  await expect(page.getByLabel('Gợi ý sửa phát hiện 1')).toHaveValue(
    'Bản nháp được người duyệt sửa tiếp',
  );
  expect(state.decision).toBeNull();
  expect(state.reviewCalls).toBe(0);
});

test('composer shortcut returns to the same pending PR decision after follow-up questions', async ({
  page,
}) => {
  const state = await mockBackend(page, 'awaiting_review');
  state.session.github_pr = {
    owner: 'team',
    repo: 'review-agent',
    pr_number: 3,
    head_sha: 'b'.repeat(40),
  };
  state.session.publishing_available = true;
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await page.locator('.finding').nth(1).getByRole('button', { name: 'Bỏ qua' }).click();
  const chat = page.getByLabel('Tin nhắn kiểm tra');
  const send = page.getByRole('button', { name: 'Gửi tin nhắn', exact: true });
  const shortcut = page.getByRole('button', { name: 'Đến phần duyệt' });
  const decision = page.getByRole('form', { name: 'Gửi quyết định cho PR' });
  await chat.fill('Giải thích phát hiện đầu tiên');
  await send.click();
  await expect(page.locator('.chat-markdown')).toHaveCount(1);
  await expect(shortcut).toBeInViewport();
  await shortcut.click();
  await expect(decision).toBeFocused();
  await expect(decision).toContainText('1 bỏ qua');
  await decision.getByRole('radio', { name: 'Yêu cầu sửa đổi' }).check();
  await decision.getByLabel('Nhận xét chung').fill('Cần sửa trước khi hợp nhất');

  await page.setViewportSize({ width: 390, height: 844 });
  await chat.fill('Còn cách sửa nào khác không?');
  await send.click();
  await expect(page.locator('.chat-markdown')).toHaveCount(2);
  await page.locator('.conversation-scroll').evaluate((el) => {
    el.scrollTo({ top: el.scrollHeight, behavior: 'instant' });
  });
  await expect(decision.getByRole('heading')).not.toBeInViewport();
  await expect(shortcut).toBeInViewport();
  await shortcut.click();
  await expect(decision.getByRole('heading')).toBeInViewport();
  await expect(decision).toBeFocused();
  await expect(decision.getByRole('radio', { name: 'Yêu cầu sửa đổi' })).toBeChecked();
  await expect(decision.getByLabel('Nhận xét chung')).toHaveValue('Cần sửa trước khi hợp nhất');
  expect(state.decision).toBeNull();
  await decision.getByRole('button', { name: 'Yêu cầu sửa đổi' }).click();
  await expect(shortcut).toHaveCount(0);
});

test('chat progress can be cancelled without changing the completed review', async ({ page }) => {
  const state = await mockBackend(page, 'completed');
  await page.route('**/api/v1/reviews/review-demo/messages', (route) => {
    const body = route.request().postDataJSON();
    const turn: ChatTurn = {
      id: 1,
      request_id: body.request_id,
      message: body.message,
      intent: 'discuss',
      status: 'running',
      progress: 'Đang đối chiếu mã nguồn và bằng chứng',
    };
    state.turns.push(turn);
    return route.fulfill({ status: 202, json: turn });
  });
  await page.route('**/messages/1/cancel', (route) => {
    state.turns[0].status = 'cancelled';
    state.turns[0].error = 'Đã dừng trả lời.';
    return route.fulfill({ json: state.turns[0] });
  });
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toBeEnabled();
  await page.getByLabel('Tin nhắn kiểm tra').fill('Giải thích mã đã phân tích');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(page.locator('.chat-progress')).toContainText('Đang đối chiếu');
  await page.getByRole('button', { name: 'Dừng', exact: true }).click();
  await expect(page.locator('.chat-failed')).toContainText('Đã dừng trả lời.');
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toBeEnabled();
  expect(state.session.status).toBe('completed');
  expect(state.decision).toBeNull();
});

test('retry after a lost message response preserves the request identity and user text', async ({
  page,
}) => {
  await mockBackend(page, 'completed');
  const requests: string[] = [];
  await page.route('**/api/v1/reviews/review-demo/messages', (route) => {
    const body = route.request().postDataJSON();
    requests.push(body.request_id);
    if (requests.length === 1) return route.abort('failed');
    return route.fulfill({
      status: 202,
      json: { id: 1, request_id: body.request_id, status: 'completed' },
    });
  });
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toBeEnabled();
  await page.getByLabel('Tin nhắn kiểm tra').fill('Giải thích lại thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Không kết nối được');
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toHaveValue('Giải thích lại thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toHaveValue('');
  expect(requests).toHaveLength(2);
  expect(requests[1]).toBe(requests[0]);
});

test('a failed review states failure and prompt budget instead of claiming a verified result', async ({
  page,
}) => {
  const state = await mockBackend(page, 'failed');
  state.session.summary = 'Có 1 phát hiện được xác minh.';
  state.session.complete = false;
  state.session.error =
    'README.md: [specialist_failed] security: [prompt_budget_exceeded] Prompt exceeds configured token estimate';
  state.session.skipped_files = [
    { file_path: 'README.md', reason: 'Phân tích tệp chưa hoàn tất: [prompt_budget_exceeded]' },
  ];
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.getByRole('alert')).toContainText('vượt giới hạn xử lý');
  await expect(page.locator('.coverage-warning')).toContainText(
    'các tệp còn lại vẫn được phân tích',
  );
  await page.getByRole('button', { name: 'Nguồn & báo cáo' }).click();
  await expect(page.locator('.report-lead')).toContainText('đã thất bại');
  await expect(page.locator('.report-lead')).not.toContainText('được xác minh');
  expect(state.decision).toBeNull();
});

test('delete confirmation can be cancelled and deleting the open session resets the workspace', async ({
  page,
}) => {
  const state = await mockBackend(page, 'completed');
  await page.goto('/');
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.locator('.review-panel')).toBeVisible();
  await page.getByRole('button', { name: /Xóa phiên/ }).click();
  await expect(page.getByRole('dialog')).toContainText(
    'Bình luận đã đăng trên GitHub vẫn được giữ nguyên.',
  );
  await page.getByRole('button', { name: 'Hủy', exact: true }).click();
  expect(state.deleteCalls).toBe(0);
  await expect(page.locator('.review-panel')).toBeVisible();
  await page.getByRole('button', { name: /Xóa phiên/ }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Xóa phiên', exact: true }).click();
  await expect(page.getByRole('dialog')).toBeHidden();
  await expect(page.getByRole('heading', { name: /Một góc nhìn mới/ })).toBeVisible();
  await expect(page.locator('.history-item')).toHaveCount(0);
  expect(state.deleteCalls).toBe(1);
  expect(await page.evaluate(() => sessionStorage.getItem('reviewdesk.active'))).toBeNull();
});

test('delete conflict keeps the session and shows a useful message', async ({ page }) => {
  await mockBackend(page, 'completed');
  await page.route('**/api/v1/reviews/review-demo', (route) =>
    route.request().method() === 'DELETE'
      ? route.fulfill({
          status: 409,
          json: { detail: 'Trợ lý vẫn đang xử lý câu trả lời. Hãy chờ xử lý dừng trước khi xóa.' },
        })
      : route.fallback(),
  );
  await page.goto('/');
  await page.getByRole('button', { name: /Xóa phiên/ }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Xóa phiên', exact: true }).click();
  await expect(page.getByRole('dialog').getByRole('alert')).toContainText('vẫn đang xử lý');
  await expect(page.locator('.history-item')).toHaveCount(1);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toBeHidden();
});

test('F5 restores a valid GitHub connection and active review without asking for the token', async ({
  page,
}) => {
  const state = await mockBackend(page, 'completed');
  await page.goto('/');
  await connect(page);
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.locator('.review-panel')).toBeVisible();
  const handles: string[] = [];
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.startsWith('/api/v1/reviews'))
      handles.push(request.headers()['x-review-session'] || '');
  });
  await page.reload();
  await expect(page.locator('.review-panel')).toBeVisible();
  await expect(page.locator('.github-account')).toHaveClass(/connected/);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByLabel('Tin nhắn kiểm tra')).toBeEnabled();
  expect(state.connectionChecks).toBeGreaterThan(0);
  expect(state.connectCalls).toBe(1);
  expect(handles.length).toBeGreaterThan(0);
  expect(handles.every((handle) => handle === state.connectionId)).toBe(true);
  expect(
    await page.evaluate(() => JSON.stringify({ ...sessionStorage, ...localStorage })),
  ).not.toContain('ghp_FAKE');
});

test('an expired handle opens direct reconnect, preserves the review, and survives the next F5', async ({
  page,
}) => {
  const state = await mockBackend(page, 'completed');
  await page.goto('/');
  await connect(page);
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.locator('.review-panel')).toBeVisible();
  state.connected = false;
  const handles: string[] = [];
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.startsWith('/api/v1/reviews'))
      handles.push(request.headers()['x-review-session'] || '');
  });
  await page.reload();
  await expect(page.getByRole('dialog')).toContainText('đã hết hạn');
  await expect(page.locator('.github-account')).not.toHaveClass(/connected/);
  await expect(page.getByRole('button', { name: /Ngắt kết nối/ })).toHaveCount(0);
  await expect(page.getByText('Đã kết nối @reviewer', { exact: true })).toHaveCount(0);
  await page.getByLabel('Mã truy cập GitHub').fill('ghp_FAKE_RECOVER_TOKEN');
  await page
    .getByRole('dialog')
    .getByRole('button', { name: 'Kết nối GitHub', exact: true })
    .click();
  await expect(page.getByRole('dialog')).toBeHidden();
  await expect(page.locator('.review-panel')).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.getItem('reviewdesk.active'))).toBe(
    'review-demo',
  );
  await page.reload();
  await expect(page.locator('.review-panel')).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(state.connected).toBe(true);
  expect(state.connectCalls).toBe(2);
  expect(handles.every(Boolean)).toBe(true);
});

test('a false connection status never displays the saved account as connected', async ({
  page,
}) => {
  await mockBackend(page);
  await page.addInitScript(() =>
    sessionStorage.setItem(
      'reviewdesk.connection',
      JSON.stringify({ id: 'stale-handle', login: 'reviewer' }),
    ),
  );
  await page.route('**/github/connection', (route) =>
    route.fulfill({ json: { connected: false, login: null } }),
  );
  await page.goto('/');
  await expect(page.getByRole('dialog')).toContainText('đã hết hạn');
  await expect(page.locator('.github-account')).not.toHaveClass(/connected/);
  await expect(page.getByLabel('Mã truy cập GitHub')).toBeEnabled();
  expect(
    await page.evaluate(() => JSON.parse(sessionStorage.getItem('reviewdesk.connection')!).expired),
  ).toBe(true);
});

test('a temporary verification outage offers retry without expiring the handle or asking for a new token', async ({
  page,
}) => {
  const state = await mockBackend(page, 'completed');
  await page.goto('/');
  await connect(page);
  await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
  await expect(page.locator('.review-panel')).toBeVisible();
  let offline = true;
  await page.route('**/github/connection', (route) =>
    route.request().method() === 'GET' && offline ? route.abort('failed') : route.fallback(),
  );
  await page.reload();
  await expect(
    page.getByRole('button', { name: 'Kiểm tra lại kết nối GitHub', exact: true }),
  ).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.locator('.github-account')).not.toHaveClass(/connected/);
  expect(
    await page.evaluate(
      () => JSON.parse(sessionStorage.getItem('reviewdesk.connection')!).expired === true,
    ),
  ).toBe(false);
  offline = false;
  await page.getByRole('button', { name: 'Kiểm tra lại kết nối GitHub', exact: true }).click();
  await expect(page.locator('.github-account')).toHaveClass(/connected/);
  await expect(page.locator('.review-panel')).toBeVisible();
  await expect(page.getByRole('alert')).toHaveCount(0);
  expect(state.connectCalls).toBe(1);
});

test('a late 401 from an old handle cannot expire a replacement connection', async ({ page }) => {
  const state = await mockBackend(page);
  await page.goto('/');
  await connect(page);
  const oldHandle = state.connectionId;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let started = false;
  await page.route('**/api/v1/late-auth-probe', async (route) => {
    started = true;
    await gate;
    await route.fulfill({ status: 401, json: { detail: 'Phiên cũ đã hết hạn.' } });
  });
  await page.evaluate(async () => {
    const modulePath = '/src/api.ts';
    const { request } = await import(modulePath);
    void request('/api/v1/late-auth-probe').catch(() => undefined);
  });
  await expect.poll(() => started).toBe(true);
  await page.locator('.topbar-github').click();
  await page.getByLabel('Mã truy cập GitHub').fill('ghp_FAKE_REPLACEMENT_TOKEN');
  await page.getByRole('button', { name: 'Kết nối bằng mã truy cập mới' }).click();
  await expect(page.getByRole('dialog')).toBeHidden();
  expect(state.connectionId).not.toBe(oldHandle);
  const lateResponse = page.waitForResponse('**/api/v1/late-auth-probe');
  release();
  await lateResponse;
  await expect(page.locator('.github-account')).toHaveClass(/connected/);
  expect(
    await page.evaluate(
      () => JSON.parse(sessionStorage.getItem('reviewdesk.connection')!).expired === true,
    ),
  ).toBe(false);
  await page.reload();
  await expect(page.locator('.github-account')).toHaveClass(/connected/);
  await expect(page.getByRole('dialog')).toHaveCount(0);
});

test('rejecting a replacement token preserves the existing valid connection', async ({ page }) => {
  const state = await mockBackend(page);
  await page.goto('/');
  await connect(page);
  const original = state.connectionId;
  state.reject = true;
  await page.locator('.topbar-github').click();
  await page.getByLabel('Mã truy cập GitHub').fill('ghp_FAKE_INVALID_REPLACEMENT');
  await page.getByRole('button', { name: 'Kết nối bằng mã truy cập mới' }).click();
  await expect(page.getByRole('dialog').getByRole('alert')).toContainText('Không xác thực được');
  await expect(page.getByLabel('Mã truy cập GitHub')).toHaveValue('');
  await page.keyboard.press('Escape');
  await expect(page.locator('.github-account')).toHaveClass(/connected/);
  expect(
    await page.evaluate(() => JSON.parse(sessionStorage.getItem('reviewdesk.connection')!).id),
  ).toBe(original);
  expect(state.connected).toBe(true);
});

test('native PR URL parsing rejects credentials, query parameters and unrelated hosts', () => {
  expect(parsePrUrl('https://github.com/team/project/pull/12/')).toEqual({
    kind: 'pr',
    owner: 'team',
    repo: 'project',
    pr_number: 12,
  });
  for (const value of [
    'https://github.com.evil.invalid/team/project/pull/12',
    'https://token@github.com/team/project/pull/12',
    'https://github.com/team/project/pull/12?secret=value',
    'https://github.com/team/project/pull/12#fragment',
    'https://github.com/team/project/pull/0',
  ])
    expect(parsePrUrl(value)).toBeNull();
});

test('finding confidence and nit remain visible and severity edits are submitted', async ({
  page,
}) => {
  const state = await mockBackend(page);
  await page.route('**/api/v1/reviews/review-demo', (route) =>
    route.fulfill({
      json: {
        ...state.session,
        issues: [{ ...makeSession().issues[0], severity: 'nit', confidence: 0.8 }],
      },
    }),
  );
  await page.goto('/');
  await connect(page);
  await page
    .getByLabel('Chọn tệp bản vá')
    .setInputFiles({ name: 'change.patch', mimeType: 'text/plain', buffer: Buffer.from(diff) });
  await page.getByLabel('Tin nhắn kiểm tra').fill('Review thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await page.getByLabel('Lọc mức độ').selectOption('nit');
  await expect(page.locator('.finding')).toHaveCount(1);
  await expect(page.locator('.finding')).toContainText('Độ tin cậy 80%');
  await page.locator('.finding').getByRole('button', { name: 'Chỉnh sửa' }).click();
  await page.getByLabel('Mức độ phát hiện 1', { exact: true }).selectOption('minor');
  await page.getByRole('button', { name: 'Lưu kết quả kiểm tra', exact: true }).click();
  await expect.poll(() => state.decision).not.toBeNull();
  expect((state.decision?.updates as { severity: string }[])[0].severity).toBe('minor');
});

test('GitHub review and failure check are explicit human choices', async ({ page }) => {
  const state = await mockBackend(page);
  await page.goto('/');
  await page.getByLabel('Tin nhắn kiểm tra').fill('https://github.com/team/review-agent/pull/3');
  await page.getByLabel('Tin nhắn kiểm tra').press('Enter');
  await expect(page.locator('.pending-snapshot')).toBeVisible();
  await page.getByLabel('Tin nhắn kiểm tra').fill('Review thay đổi này');
  await page.getByRole('button', { name: 'Gửi tin nhắn', exact: true }).click();
  await page.getByRole('button', { name: 'Mở phần gửi review' }).click();
  await expect(page.getByRole('radio', { name: 'Phê duyệt PR' })).toBeDisabled();
  await expect(page.locator('#approve-reason')).toContainText('còn 2 phát hiện');
  await page.getByRole('radio', { name: 'Yêu cầu sửa đổi', exact: true }).check();
  await expect(page.getByRole('status').filter({ hasText: 'Sẽ gửi lên GitHub' })).toContainText(
    '2 comment inline',
  );
  await page.getByText('Xem comment inline', { exact: true }).click();
  await expect(page.locator('.inline-preview')).toContainText('auth.py:2');
  await page.getByText('Tùy chọn thêm', { exact: true }).click();
  await page.getByLabel('Trạng thái check trên GitHub', { exact: true }).selectOption('failure');
  expect(state.decision).toBeNull();
  await page.getByRole('button', { name: 'Yêu cầu sửa đổi', exact: true }).click();
  await expect.poll(() => state.decision).not.toBeNull();
  expect(state.decision?.github_review).toBe('REQUEST_CHANGES');
  expect(state.decision?.github_check).toBe('failure');
  expect(state.decision?.publish_to_github).toBe(true);
});

for (const [label, event] of [
  ['Đăng comment inline', null],
  ['Gửi nhận xét tổng', 'COMMENT'],
  ['Phê duyệt PR', 'APPROVE'],
] as const) {
  test(`PR decision sends only the selected review event (${label})`, async ({ page }) => {
    const state = await mockBackend(page, 'awaiting_review');
    state.session.github_pr = {
      owner: 'team',
      repo: 'review-agent',
      pr_number: 3,
      head_sha: 'b'.repeat(40),
    };
    state.session.publishing_available = true;
    state.session.issues =
      event === 'APPROVE' ? [] : [{ ...makeSession().issues[0], severity: 'minor' }];
    await page.goto('/');
    await page.getByRole('button', { name: /Kiểm tra demo/ }).click();
    await page.getByRole('button', { name: 'Mở phần gửi review' }).click();
    await expect(page.getByRole('link', { name: /team\/review-agent · PR #3/ })).toBeVisible();
    await page.getByRole('radio', { name: label, exact: true }).check();
    expect(state.decision).toBeNull();
    await page.getByRole('button', { name: label, exact: true }).click();
    await expect
      .poll(() => state.decision)
      .toMatchObject({
        publish_to_github: true,
        github_review: event,
        github_check: null,
      });
    await expect(page.getByRole('button', { name: 'Nguồn & báo cáo' })).toHaveAttribute(
      'aria-current',
      'true',
    );
  });
}
