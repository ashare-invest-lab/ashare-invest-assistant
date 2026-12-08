/** T-F14 通知中心 + SSE /stream（契约 §7.8、§8、§5.1）。示例数据，不发外网请求。 */
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
import { routes } from '../app/routes';
import { streamConfig } from '../app/streamContext';
import { applyStreamEvent, parseStreamMessage } from '../app/streamEvents';
import { ENUMS } from '../api/enums';
import { qk, useTerminal } from '../api/queries';
import type { Notification, NotificationTarget, Paged, TerminalResponse, TerminalRow } from '../api/types';
import { startEventStream, type StreamState } from '../lib/eventStream';
import { notificationRoute } from '../lib/notificationTarget';
import { SseParser, type SseMessage } from '../lib/sseParser';
import { NOTIFICATIONS, STRATEGIES, TERMINAL_ROWS, suggestionOf, uid } from '../mocks/fixtures';
import { markNotificationRead, findNotification } from '../mocks/notificationStore';
import { server } from '../mocks/server';
import { aggregateFixtureAsOf } from '../test/aggregateFixtureAsOf';
import { dropStreamConnections, pushStreamEvent, streamConnectionCount, streamRequests } from '../mocks/streamHandlers';
import { apiFetch } from '../test/apiFetch';
import { preloadRoutes } from '../test/preloadRoutes';
import { advance, fakeClock, waitForQueryCommit } from '../test/timing';

beforeAll(() => preloadRoutes(routes), 30_000);

vi.mock('../components/charts/KlineChart', () => ({ KlineChart: () => <div data-testid="kline" /> }));
vi.mock('../components/charts/IntradayChart', () => ({ IntradayChart: () => <div data-testid="intraday" /> }));
vi.mock('../lib/env', () => ({ IS_MOCK: false }));

const API = '/api/v1';
const getJson = async <T,>(path: string) => (await (await apiFetch(`${API}${path}`)).json()) as T;

function renderAt(path: string, client: QueryClient = makeQueryClient(true)) {
  Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1440 });
  Object.defineProperty(window, 'innerHeight', { configurable: true, writable: true, value: 900 });
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
  return router;
}

const unreadOf = () => Number(screen.getByTestId('unread-badge').getAttribute('data-count'));
const fixtureUnread = NOTIFICATIONS.filter((n) => n.read_at === null).length;

function sampleNotification(n: number, over: Partial<Notification> = {}): Notification {
  return {
    id: uid(n), kind: 'invalidation', severity: 'important', title: `演示证券触及失效条件（示例 ${n}）`, body: null,
    version: 1, merged_count: 1, updated_at: '2026-11-02T10:40:00+08:00', refs: [],
    created_at: '2026-11-02T10:40:00+08:00', read_at: null, security_code: '600002.SH', name: '演示医药',
    target: { type: 'candidate_signal', id: uid(n + 1), route: `/candidate-signals/${uid(n + 1)}` }, ...over,
  };
}

// ---------------------------------------------------------------- SSE 解析
describe('SseParser（text/event-stream 增量解析）', () => {
  const collect = (chunks: string[]) => {
    const out: SseMessage[] = [];
    const p = new SseParser((m) => out.push(m));
    for (const c of chunks) p.push(c);
    return { out, p };
  };

  it('任意切块都得到同样的事件；id / event / data 齐全', () => {
    const text = 'id: 7\nevent: notification\ndata: {"a":1}\n\nevent: heartbeat\ndata: {}\n\n';
    const whole = collect([text]).out;
    expect(whole).toEqual([{ id: '7', event: 'notification', data: '{"a":1}' }, { id: '7', event: 'heartbeat', data: '{}' }]);
    for (let cut = 1; cut < text.length; cut++) expect(collect([text.slice(0, cut), text.slice(cut)]).out).toEqual(whole);
    expect(collect(text.split('')).out).toEqual(whole);
  });

  it('CRLF / CR 行尾（含跨块的 CR LF）、多行 data、注释行、无冒号字段', () => {
    const { out } = collect(['event: report\r', '\ndata: line1\r\ndata: line2\r\r', ': 注释\n\ndata\n\n']);
    expect(out).toEqual([{ id: null, event: 'report', data: 'line1\nline2' }, { id: null, event: 'message', data: '' }]);
  });

  it('只有注释或空 data 的块不派发；retry 只接受纯数字；id 含 NUL 忽略', () => {
    const { out, p } = collect([': keepalive\n\n', 'retry: 2500\n\n', 'retry: x\n\n', 'id: a\u0000b\ndata: 1\n\n']);
    expect(p.retry).toBe(2500);
    expect(out).toEqual([{ id: null, event: 'message', data: '1' }]);
  });
});

// ---------------------------------------------------------------- §5.1 跳转
describe('Notification.target 跳转（§5.1）', () => {
  const t = (type: NotificationTarget['type'], id: string | null, route: string | null): NotificationTarget => ({ type, id, route });
  const id = uid(1);

  it('§5.1 九种类型：服务端 route 形状正确时原样跳转', () => {
    const cases: [NotificationTarget['type'], string][] = [
      ['suggestion', `/suggestions/${id}`],
      ['candidate_signal', `/candidate-signals/${id}`],
      ['plan_draft', `/plan-drafts/${id}`],
      ['plan', `/plans/${id}`],
      ['daily_report', '/daily-reports/2026-10-30'],
      ['import_batch', `/portfolio/import?batch=${id}`],
      ['reconciliation', `/portfolio?tab=reconciliation&account_id=${id}`],
      ['strategy_version', `/strategies/${uid(2)}?version=${id}`],
    ];
    expect(cases.map((c) => c[0]).sort()).toEqual(ENUMS.notification_target_type.filter((x) => x !== 'none').sort());
    for (const [type, route] of cases) expect([type, notificationRoute(t(type, type === 'daily_report' ? '2026-10-30' : id, route))]).toEqual([type, route]);
    expect(notificationRoute(t('none', null, null))).toBeNull();
  });

  it('route 缺失、站外或形状不符：按 type + id 拼；strategy_version 拼不出（缺 strategy_id）就不跳', () => {
    expect(notificationRoute(t('suggestion', id, null))).toBe(`/suggestions/${id}`);
    expect(notificationRoute(t('suggestion', id, 'https://example.invalid/x'))).toBe(`/suggestions/${id}`);
    expect(notificationRoute(t('suggestion', id, '//evil.invalid/suggestions/1'))).toBe(`/suggestions/${id}`);
    expect(notificationRoute(t('plan', id, `/suggestions/${id}`))).toBe(`/plans/${id}`);
    expect(notificationRoute(t('import_batch', id, null))).toBe(`/portfolio/import?batch=${id}`);
    expect(notificationRoute(t('reconciliation', id, null))).toBe(`/portfolio?tab=reconciliation&account_id=${id}`);
    expect(notificationRoute(t('daily_report', '2026-10-30', null))).toBe('/daily-reports/2026-10-30');
    expect(notificationRoute(t('strategy_version', id, null))).toBeNull();
    expect(notificationRoute(t('strategy_version', id, `/strategies/${id}`))).toBeNull();
    expect(notificationRoute(t('none', null, '/today'))).toBeNull();
  });

  it('示例通知全部按 §5.1 形状（含修正后的 strategy_version 深链）', () => {
    for (const n of NOTIFICATIONS) if (n.target.type !== 'none') expect([n.id, notificationRoute(n.target)]).toEqual([n.id, n.target.route]);
    const sv = NOTIFICATIONS.find((n) => n.target.type === 'strategy_version')!;
    expect(sv.target.route).toBe(`/strategies/${uid(501)}?version=${STRATEGIES.demo_reversal.version_id}`);
  });
});

// ---------------------------------------------------------------- §7.8 mock
describe('示例接口 /notifications*（§7.8）', () => {
  it('unread / kind 筛选；非法取值 400', async () => {
    const all = await getJson<Paged<Notification>>('/notifications');
    expect(all.items).toHaveLength(NOTIFICATIONS.length);
    const unread = await getJson<Paged<Notification>>('/notifications?unread=true');
    expect(unread.items.every((n) => n.read_at === null)).toBe(true);
    expect(unread.items).toHaveLength(fixtureUnread);
    const imp = await getJson<Paged<Notification>>('/notifications?kind=import');
    expect(imp.items.map((n) => n.kind)).toEqual(['import', 'import']);
    expect((await apiFetch(`${API}/notifications?kind=nope`)).status).toBe(400);
    expect((await apiFetch(`${API}/notifications?unread=1`)).status).toBe(400);
  });

  it('已读 / 全部已读幂等：204，重复调用不改已读时间，未知 id 404', async () => {
    const id = NOTIFICATIONS.find((n) => n.read_at === null)!.id;
    markNotificationRead(id, '2026-11-02T10:00:00+08:00');
    for (let i = 0; i < 2; i++) expect((await apiFetch(`${API}/notifications/${id}/read`, { method: 'POST' })).status).toBe(204);
    expect(findNotification(id)!.read_at).toBe('2026-11-02T10:00:00+08:00');
    const wasRead = NOTIFICATIONS.find((n) => n.read_at !== null)!;
    for (let i = 0; i < 2; i++) expect((await apiFetch(`${API}/notifications/read-all`, { method: 'POST' })).status).toBe(204);
    expect(findNotification(wasRead.id)!.read_at).toBe(wasRead.read_at);
    expect((await getJson<{ count: number }>('/notifications/unread-count')).count).toBe(0);
    expect((await apiFetch(`${API}/notifications/${uid(99_999)}/read`, { method: 'POST' })).status).toBe(404);
  });

  it('/stream：未登录 401；登录后 text/event-stream，带 Last-Event-ID 补发其后事件', async () => {
    pushStreamEvent('report', { date: '2026-10-30' });
    pushStreamEvent('report', { date: '2026-10-31' });
    const ctrl = new AbortController();
    const r = await fetch(`${API}/stream`, { headers: { 'Last-Event-ID': '1' }, signal: ctrl.signal });
    expect(r.headers.get('Content-Type')).toContain('text/event-stream');
    const reader = r.body!.getReader();
    const { value } = await reader.read();
    const text = new TextDecoder().decode(value);
    expect(text).toContain('id: 2\nevent: report\ndata: {"date":"2026-10-31"}');
    expect(text).not.toContain('2026-10-30');
    ctrl.abort();
    await waitFor(() => expect(streamConnectionCount()).toBe(0));
    expect(streamRequests).toEqual(['1']);
  });
});

// ---------------------------------------------------------------- 页面
describe('通知中心页面', () => {
  it.each(['future_level', '__proto__'])('T-F54r2：通知中心未知严重度 %s 使用中性“未知”标签', async (severity) => {
    const n = { ...sampleNotification(990), severity };
    server.use(http.get(`${API}/notifications`, () => HttpResponse.json({ items: [n], next_cursor: null })));
    const router = renderAt('/notifications');
    const item = await screen.findByTestId(`nc-item-${n.id}`);
    expect(item).toHaveTextContent(n.title);
    const tag = within(item).getByText('未知', { exact: true });
    expect(tag).toHaveClass('ant-tag');
    for (const color of ['blue', 'orange', 'red', 'has-color']) expect(tag).not.toHaveClass(`ant-tag-${color}`);
    expect(tag.style.color).toBe('');
    expect(tag.style.backgroundColor).toBe('');
    expect(router.state.errors).toBeNull();
  });

  it.each([
    ['future_level', 'system', '系统'],
    ['__proto__', '__proto__', '未知'],
  ])('T-F54r2：通知面板和终端以类型显示 %s / %s，严重度未知只回退颜色', async (severity, kind, text) => {
    const n = { ...sampleNotification(991), severity, kind };
    server.use(http.get(`${API}/notifications`, () => HttpResponse.json({ items: [n], next_cursor: null })));
    const router = renderAt('/terminal');
    const bottom = await screen.findByTestId('bottom-panel');
    fireEvent.click(within(bottom).getByRole('tab', { name: /^通知/ }));
    await within(bottom).findByText(n.title);
    fireEvent.click(screen.getByRole('button', { name: /^通知$/ }));
    const panel = await screen.findByTestId('notification-panel');
    await within(panel).findByText(n.title);
    for (const container of [bottom, panel]) {
      const tag = within(container).getByText(text, { exact: true });
      expect(tag).toHaveClass('ant-tag');
      for (const color of ['blue', 'orange', 'red', 'has-color']) expect(tag).not.toHaveClass(`ant-tag-${color}`);
      expect(tag.style.color).toBe('');
      expect(tag.style.backgroundColor).toBe('');
    }
    expect(router.state.errors).toBeNull();
  });

  it('列表：严重度、类型、标题、证券与跳转目标；默认全部，?unread=1 只看未读', async () => {
    renderAt('/notifications');
    const first = NOTIFICATIONS[0];
    const item = await screen.findByTestId(`nc-item-${first.id}`);
    expect(item.textContent).toContain(first.title);
    expect(item.textContent).toContain('重要');
    expect(screen.getAllByTestId(/^nc-item-/)).toHaveLength(NOTIFICATIONS.length);
    expect(screen.getByTestId('stream-status').getAttribute('data-state')).toBe('off');
    fireEvent.click(within(screen.getByTestId('nc-filter-unread')).getByText(/^未读/));
    await waitFor(() => expect(screen.getAllByTestId(/^nc-item-/)).toHaveLength(fixtureUnread));
  });

  it('?kind= 筛选；没有结果时给出提示', async () => {
    renderAt('/notifications?kind=import');
    await waitFor(() => expect(screen.getAllByTestId(/^nc-item-/)).toHaveLength(2));
  });

  it('筛选无结果：提示“没有符合条件的通知”', async () => {
    renderAt('/notifications?kind=system&unread=1');
    expect((await screen.findByTestId('nc-empty')).textContent).toBe('没有符合条件的通知');
  });

  it('标为已读 → 未读数减 1；全部标为已读 → 0 且按钮禁用', async () => {
    renderAt('/notifications');
    await waitFor(() => expect(unreadOf()).toBe(fixtureUnread));
    const id = NOTIFICATIONS.find((n) => n.read_at === null)!.id;
    fireEvent.click(await screen.findByTestId(`nc-read-${id}`));
    await waitFor(() => expect(unreadOf()).toBe(fixtureUnread - 1));
    await waitFor(() => expect(screen.getByTestId(`nc-item-${id}`).className).toContain('read'));
    fireEvent.click(screen.getByTestId('nc-read-all'));
    await waitFor(() => expect(unreadOf()).toBe(0));
    await waitFor(() => expect(screen.getByTestId('nc-read-all').closest('button')!.disabled).toBe(true));
    expect(screen.queryAllByTestId(/^nc-read-0/)).toHaveLength(0);
  });

  it('点击通知：标为已读并按 §5.1 跳转', async () => {
    const router = renderAt('/notifications');
    const n = NOTIFICATIONS.find((x) => x.target.type === 'reconciliation')!;
    fireEvent.click(within(await screen.findByTestId(`nc-item-${n.id}`)).getByText(n.title));
    await waitFor(() => expect(router.state.location.pathname + router.state.location.search).toBe(n.target.route));
    expect(findNotification(n.id)!.read_at).not.toBeNull();
  });

  it('通知偏好 / 通知渠道：标“待契约”，不请求未定义结构的接口', async () => {
    let hits = 0;
    server.use(
      http.all(`*${API}/notification-preferences`, () => { hits += 1; return HttpResponse.json({}); }),
      http.all(`*${API}/channels`, () => { hits += 1; return HttpResponse.json({}); }),
    );
    renderAt('/notifications?tab=preferences');
    const pref = await screen.findByTestId('nc-pref-placeholder');
    expect(pref.textContent).toContain('待契约');
    expect(pref.textContent).toContain('/notification-preferences');
    fireEvent.click(screen.getByRole('tab', { name: '通知渠道' }));
    const ch = await screen.findByTestId('nc-channel-placeholder');
    expect(ch.textContent).toContain('待契约');
    for (const c of ENUMS.channel) expect(screen.getByTestId('nc-channel-enum').textContent).toContain(c);
    expect(hits).toBe(0);
  });

  it('“通知中心”不再是占位页', async () => {
    renderAt('/notifications');
    await screen.findByTestId('notifications-page');
    expect(screen.queryByTestId('placeholder')).toBeNull();
  });
});

// ---------------------------------------------------------------- SSE 客户端
describe('SSE /stream 客户端（§8）', () => {
  beforeEach(() => {
    Object.assign(streamConfig, { enabled: true, retryMs: 20, maxRetryMs: 80, idleTimeoutMs: 2_000 });
  });
  afterEach(() => {
    Object.assign(streamConfig, { enabled: false, retryMs: undefined, maxRetryMs: undefined, idleTimeoutMs: undefined });
  });

  it('连上后停用未读数 / 终端轮询；推送 notification → 列表与未读数即时更新', async () => {
    const qc = makeQueryClient(true);
    renderAt('/notifications', qc);
    await waitFor(() => expect(screen.getByTestId('stream-status').getAttribute('data-state')).toBe('open'));
    expect(screen.getByTestId('stream-status')).toHaveTextContent('实时推送已连接');
    const page = screen.getByTestId('notifications-page');
    expect(page).not.toHaveTextContent('仅在示例模式启用');
    expect(page).not.toHaveTextContent('示例数据');
    await waitFor(() => expect(unreadOf()).toBe(fixtureUnread));
    const obs = qc.getQueryCache().find({ queryKey: ['notifications', 'unread-count'] })!.observers[0];
    expect(obs.options.refetchInterval).toBe(false);
    const n = sampleNotification(960);
    act(() => void pushStreamEvent('notification', n));
    expect(await screen.findByTestId(`nc-item-${n.id}`)).toBeTruthy();
    await waitFor(() => expect(unreadOf()).toBe(fixtureUnread + 1));
  });

  it('断线：显示重连中并退回轮询；重连带 Last-Event-ID，补发断线期间的事件', async () => {
    const qc = makeQueryClient(true);
    renderAt('/notifications', qc);
    await waitFor(() => expect(screen.getByTestId('stream-status').getAttribute('data-state')).toBe('open'));
    act(() => void pushStreamEvent('report', { date: '2026-10-30' }));
    await waitFor(() => expect(streamConnectionCount()).toBe(1));
    streamConfig.retryMs = 300;
    act(() => {
      dropStreamConnections();
    });
    await waitFor(() => expect(screen.getByTestId('stream-status').getAttribute('data-state')).toBe('retrying'));
    expect(qc.getQueryCache().find({ queryKey: ['notifications', 'unread-count'] })!.observers[0].options.refetchInterval).toBe(false);
    const missed = sampleNotification(970);
    act(() => void pushStreamEvent('notification', missed));
    await waitFor(() => expect(screen.getByTestId('stream-status').getAttribute('data-state')).toBe('open'), { timeout: 3_000 });
    expect(streamRequests).toEqual([null, '1']);
    expect(await screen.findByTestId(`nc-item-${missed.id}`)).toBeTruthy();
  });

  it('401：停止重连，状态为已停止', async () => {
    const states: StreamState[] = [];
    let calls = 0;
    fakeClock();
    server.use(http.get(`*${API}/stream`, () => { calls += 1; return HttpResponse.json({ error: { code: 'AUTH_REQUIRED', message: '请先登录', details: null, request_id: 'x' } }, { status: 401 }); }));
    const h = startEventStream({ onMessage: () => undefined, onState: (s) => states.push(s), retryMs: 10 });
    await waitFor(() => expect(h.state()).toBe('closed'));
    // 推进远超 retryMs 的时间，确认没有再次连接
    await advance(1000);
    expect(calls).toBe(1);
    expect(states).toEqual(['connecting', 'closed']);
  });

  it('心跳超时：主动断开并重连；非 2xx 退避重连', async () => {
    // 注入 fetch：只发一条注释后不再发数据；中止时结束流（不经 undici，避免中止后的套接字收尾干扰其他用例）
    let calls = 0;
    const fakeFetch = ((_url: RequestInfo | URL, init?: RequestInit) => {
      calls += 1;
      if (calls === 1) return Promise.resolve(new Response(null, { status: 503 }));
      const body = new ReadableStream<Uint8Array>({
        start(c) {
          c.enqueue(new TextEncoder().encode(': open\n\n'));
          init?.signal?.addEventListener('abort', () => c.error(new DOMException('aborted', 'AbortError')));
        },
      });
      return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
    }) as typeof fetch;
    const opened: boolean[] = [];
    const h = startEventStream({ onMessage: () => undefined, onOpen: (i) => opened.push(i.reconnect), retryMs: 10, maxRetryMs: 20, idleTimeoutMs: 60, fetchImpl: fakeFetch });
    await waitFor(() => expect(calls).toBeGreaterThanOrEqual(3), { timeout: 3_000 });
    h.stop();
    expect(h.state()).toBe('closed');
    expect(opened.slice(0, 2)).toEqual([false, true]);
  });
});

// ---------------------------------------------------------------- 事件写入缓存
describe('SSE 事件写入查询缓存', () => {
  it('未知事件类型、坏 JSON 丢弃', () => {
    expect(parseStreamMessage({ id: '1', event: 'whatever', data: '{}' })).toBeNull();
    expect(parseStreamMessage({ id: '1', event: 'quote', data: '{' })).toBeNull();
    expect(parseStreamMessage({ id: '1', event: 'report', data: '{"date":"2026-10-30"}' })).toEqual({ id: '1', type: 'report', data: { date: '2026-10-30' } });
  });

  it('quote 就地更新终端行情；notification 让通知相关查询失效', () => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((r) => r.quote)!;
    const detail = suggestionOf(row.security_code)!;
    expect(row.suggestion?.id).toBe(detail.id);
    qc.setQueryData(['suggestion', detail.id], detail);
    const term = { rows: TERMINAL_ROWS } as unknown as TerminalResponse;
    qc.setQueryData(['terminal', 'all'], term);
    applyStreamEvent(qc, { id: '1', type: 'quote', data: { items: [{ security_code: row.security_code, name: row.name, price: '9.99', change_pct: '1.23', amount: '100', t: '2026-11-02T10:41:00+08:00' }], data_as_of: '2026-11-02T10:41:00+08:00' } });
    const after = qc.getQueryData<TerminalResponse>(['terminal', 'all'])!;
    expect(after.rows.find((r) => r.security_code === row.security_code)!.quote!.price).toBe('9.99');
    // A3：同码建议的截至早于本次 10:41 的报价。
    expect(after.rows.find((r) => r.security_code === row.security_code)!.data_as_of).toBe(detail.data_as_of);
    qc.setQueryData(['notifications', 'unread-count'], { count: 1 });
    applyStreamEvent(qc, { id: '2', type: 'notification', data: sampleNotification(980) });
    expect(qc.getQueryState(['notifications', 'unread-count'])!.isInvalidated).toBe(true);
  });

  it.each([
    { source: '原 200 证明服务端计龄 stale', status: 'stale', baseline: 'morning', aged: false, expected: 'fresh' },
    { source: '盘前原 200 的昨价 stale', status: 'stale', baseline: 'pre_open', aged: false, expected: 'stale' },
    { source: '前端计龄 stale', status: 'stale', baseline: null, aged: true, expected: 'fresh' },
    { source: '不可用', status: 'unavailable', baseline: null, aged: false, expected: 'unavailable' },
  ] as const)('开盘报价同步行情与 data_as_of，按 $source 重算行情状态', async ({ status, baseline, aged, expected }) => {
    const qc = makeQueryClient(true);
    const key = qk.terminal('all');
    const observedAt = '2026-12-02T09:30:24+08:00';
    vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(observedAt) });
    const previous = '2026-12-01T15:00:00+08:00';
    const first = '2026-12-02T09:30:23+08:00';
    const suggestion: NonNullable<TerminalRow['suggestion']> = {
      id: uid(981), created_at: '2026-12-01T14:58:00+08:00', status: 'active', consensus: 'single',
      actions: [], executability_status: 'executable', divergent_dimensions: [], top_score: null,
    };
    const detail = { id: suggestion.id, security_code: '999991.SH', data_as_of: '2026-12-01T14:59:00+08:00' };
    const row: TerminalRow & { quoteStaleByAge?: true } = {
      security_code: detail.security_code, name: '虚构证券甲', security_type: 'stock',
      in_watchlist: true, focus: true, holding: null, suggestion, active_reason_count: 0, max_risk_level: null,
      quote: { price: '10.00', change_pct: '0.00', amount: '100', t: baseline === 'morning' ? '2026-12-02T09:30:01+08:00' : previous },
      data_status: status, data_as_of: baseline ? detail.data_as_of : previous,
      ...(aged ? { quoteStaleByAge: true } : {}),
    };
    const snapshot: TerminalResponse = {
      server_time: baseline === 'morning' ? '2026-12-02T09:30:21+08:00' : '2026-12-02T09:29:51+08:00',
      trade_date: '2026-12-02', session: baseline ?? 'pre_open',
      stale_threshold_s: 15, account_id: null, account: null, gaps: [], rows: [row], truncated: false, unread_notifications: 0,
      ...aggregateFixtureAsOf([row]),
    };
    let view: ReturnType<typeof renderHook> | undefined;
    try {
      if (baseline) {
        server.use(http.get(`${API}/terminal`, () => HttpResponse.json(snapshot)));
        view = renderHook(() => useTerminal('all'), {
          wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
        });
        await waitForQueryCommit(qc, key);
        expect(qc.getQueryData(key)).toEqual(snapshot);
      } else {
        qc.setQueryData(qk.suggestion(detail.id), detail);
        qc.setQueryData(key, snapshot);
      }
      expect(qc.getQueryData<TerminalResponse>(key)!.rows[0].suggestion?.id).toBe(detail.id);
      act(() => {
        applyStreamEvent(qc, { type: 'heartbeat', id: null, data: { at: observedAt } });
        applyStreamEvent(qc, { type: 'quote', id: null, data: {
          data_as_of: first,
          items: [{ security_code: row.security_code, name: row.name, t: first, price: '10.20', change_pct: '2.0', amount: '1200' }],
        } });
      });
      const updated = qc.getQueryData<TerminalResponse>(key)!.rows[0];
      expect(updated.quote?.t).toBe(first);
      expect(updated.quote?.price).toBe('10.20');
      // A3：此行仍含原建议，行截至取较早的建议时点。
      expect(updated.data_as_of).toBe(detail.data_as_of);
      expect(updated.data_status).toBe(expected);
    } finally {
      view?.unmount();
      qc.clear();
    }
  });
});
