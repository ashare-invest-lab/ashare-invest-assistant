import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import type { TerminalResponse, TerminalRow } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { SIGNAL_EVENTS, TERMINAL_ACCOUNT, TERMINAL_ROWS } from '../../mocks/fixtures';
import { errorBody } from '../../mocks/handlerUtils';
import { server } from '../../mocks/server';
import { mockLoginAs } from '../../mocks/session';
import { TerminalPage } from './TerminalPage';
import { AccountStrip, WatchTable } from './WatchTable';

// 与现有终端测试一致，仅替换依赖真实 canvas 的图表。
vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div>日 K 图</div> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div>分时图</div> }));

const rows = TERMINAL_ROWS.slice(0, 2);
const body: TerminalResponse = {
  account_id: TERMINAL_ACCOUNT.account_id,
  server_time: '2026-11-02T02:31:00Z', trade_date: '2026-11-02', session: 'morning',
  account: TERMINAL_ACCOUNT, rows, truncated: true, unread_notifications: 0,
};
beforeEach(() => {
  mockLoginAs('demo_user');
  server.use(http.get('/api/v1/terminal', () => HttpResponse.json(body)));
});
afterEach(() => vi.restoreAllMocks());

function renderTerminal() {
  const router = createMemoryRouter([
    { path: '/terminal', element: <TerminalPage /> },
    { path: '/suggestions/:id', element: <h1>候选信号详情</h1> },
  ], { initialEntries: ['/terminal'] });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
  return router;
}

function fixtureRow(id: number, data_status: TerminalRow['data_status'], t: string | null): TerminalRow {
  return {
    security_code: `fixture-quote-${id}`, name: `虚构行情 ${id}`, in_watchlist: true, focus: false,
    security_type: null, holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
    quote: t ? { price: '12.34', change_pct: null, amount: null, t } : null, data_status, data_as_of: t,
  };
}

describe('终端账户栏与当前列表行情状态', () => {
  it('五行均过期时置顶显示汇总，账户状态旁标出缺少当日盈亏基准', async () => {
    const outdated = Array.from({ length: 5 }, (_, i) => fixtureRow(i + 1, 'stale', '2026-11-02T10:30:00+08:00'));
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json({
      ...body, account: { ...TERMINAL_ACCOUNT, data_status: 'partial', pnl_day: null }, rows: outdated, truncated: false,
    })));
    renderTerminal();
    const summary = await screen.findByTestId('watch-status-summary');
    expect(summary).toHaveTextContent('当前列表行情状态 · 最新 0 · 已过期 5 · 不可用 0');
    const account = within(screen.getByTestId('account-strip'));
    const status = account.getByText('账户数据状态').parentElement;
    expect(status).toHaveTextContent('部分缺失');
    expect(status?.nextElementSibling).toHaveTextContent('当日盈亏—（缺少计算基准）');
    const table = screen.getByTestId('watch-table');
    expect(summary.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(await within(table).findAllByText(/虚构行情/)).toHaveLength(5);
  });

  it('混合状态汇总与列表数据列一致，fresh 旧报价计为过期', async () => {
    const mixed = [
      fixtureRow(1, 'fresh', '2026-11-02T10:30:45+08:00'),
      fixtureRow(2, 'fresh', '2026-11-02T10:30:00+08:00'),
      fixtureRow(3, 'stale', '2026-11-02T10:30:45+08:00'),
      fixtureRow(4, 'unavailable', null),
    ];
    render(<>
      <AccountStrip terminal={{ ...body, account: { ...TERMINAL_ACCOUNT, data_status: 'fresh', pnl_day: '35' }, rows: mixed }} />
      <WatchTable rows={mixed} loading={false} scope="all" onScope={() => undefined} selected={null} onSelect={() => undefined} onOpen={() => undefined}
        serverTime={body.server_time} session={body.session} tradeDate={body.trade_date} />
    </>);
    expect(screen.getByTestId('watch-status-summary')).toHaveTextContent('当前列表行情状态 · 最新 1 · 已过期 2 · 不可用 1');
    const account = within(screen.getByTestId('account-strip'));
    expect(account.getByText('当日盈亏').parentElement).toHaveTextContent('当日盈亏+35');
    expect(account.queryByText(/缺少计算基准/)).not.toBeInTheDocument();
    const table = within(screen.getByTestId('watch-table'));
    expect(await table.findAllByText('已过期')).toHaveLength(2);
    expect(table.getAllByText('最新')).toHaveLength(1);
    expect(table.getAllByText('不可用')).toHaveLength(1);
  });

  it('切换到空列表时只汇总当前范围，账户数据仍独立显示', async () => {
    const available = fixtureRow(1, 'fresh', '2026-11-02T10:30:45+08:00');
    server.use(http.get('/api/v1/terminal', ({ request }) => HttpResponse.json({
      ...body, rows: new URL(request.url).searchParams.get('scope') === 'all' ? [available] : [],
    })));
    renderTerminal();
    expect(await screen.findByTestId('watch-status-summary')).toHaveTextContent('最新 1 · 已过期 0 · 不可用 0');
    const table = within(screen.getByTestId('watch-table'));
    expect(await table.findByText(available.name, { exact: false })).toBeInTheDocument();
    fireEvent.click(screen.getByText('持仓', { exact: true }));
    expect(await table.findByText('暂无自选或持仓')).toBeInTheDocument();
    expect(screen.getByTestId('watch-status-summary')).toHaveTextContent('最新 0 · 已过期 0 · 不可用 0');
    expect(screen.getByTestId('account-strip')).toHaveTextContent('账户数据状态');
  });
});

describe('T-F51 交易终端', () => {
  it('默认选中首只证券，单击切换图表和信号卡', async () => {
    renderTerminal();
    expect(await screen.findByTestId('quote-head')).toHaveTextContent(rows[0].name);
    expect(screen.getByText(/服务器时间 2026-11-02 10:31/)).toHaveTextContent('列表已截断');
    expect(screen.getByTestId('account-strip')).toHaveTextContent('总资产');
    const table = screen.getByTestId('watch-table');
    const second = await within(table).findByText(rows[1].name, { exact: false });
    fireEvent.click(second);
    await waitFor(() => expect(screen.getByTestId('quote-head')).toHaveTextContent(rows[1].security_code));
    expect(screen.getByText(`候选信号卡 · ${rows[1].name}`)).toBeInTheDocument();
  });

  it('双击证券行打开对应的候选信号详情', async () => {
    const user = userEvent.setup();
    const router = renderTerminal();
    const first = await within(screen.getByTestId('watch-table')).findByText(rows[0].name, { exact: false });
    await user.dblClick(first);
    expect(await screen.findByRole('heading', { name: '候选信号详情' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(`/suggestions/${rows[0].suggestion!.id}`);
  });

  it('切换范围后显示对应列表，原选中证券消失时回退到首只', async () => {
    server.use(http.get('/api/v1/terminal', ({ request }) => {
      const scope = new URL(request.url).searchParams.get('scope');
      return HttpResponse.json({ ...body, rows: scope === 'all' ? rows : [rows[1]], truncated: false });
    }));
    renderTerminal();
    expect(await screen.findByTestId('quote-head')).toHaveTextContent(rows[0].security_code);
    fireEvent.click(screen.getByText('持仓', { exact: true }));
    await waitFor(() => expect(screen.getByTestId('quote-head')).toHaveTextContent(rows[1].security_code));
    expect(screen.queryByText(/列表已截断/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('自选', { exact: true }));
    expect(await within(screen.getByTestId('watch-table')).findByText(rows[1].name, { exact: false })).toBeInTheDocument();
  });

  it('点击底部规则事件同步选中的证券', async () => {
    const event = { ...SIGNAL_EVENTS[0], security_code: rows[1].security_code, name: rows[1].name, message: '测试证券的规则事件' };
    server.use(http.get('/api/v1/signals', () => HttpResponse.json({ items: [event], next_cursor: null })));
    renderTerminal();
    expect(await screen.findByTestId('quote-head')).toHaveTextContent(rows[0].security_code);
    fireEvent.click(await screen.findByText(event.message));
    await waitFor(() => expect(screen.getByTestId('quote-head')).toHaveTextContent(rows[1].security_code));
  });

  it('底部规则事件按当前证券请求，切换证券后显示对应事件', async () => {
    const requested: (string | null)[] = [];
    server.use(http.get('/api/v1/signals', ({ request }) => {
      const params = new URL(request.url).searchParams;
      if (params.get('limit') !== '50') return HttpResponse.json({ items: [], next_cursor: null });
      const code = params.get('security_code');
      requested.push(code);
      const row = rows.find((r) => r.security_code === code);
      if (!row) return HttpResponse.json(errorBody('VALIDATION_ERROR', '缺少有效证券代码'), { status: 400 });
      const event = { ...SIGNAL_EVENTS[0], security_code: row.security_code, name: row.name, message: `测试规则事件 ${code}` };
      return HttpResponse.json({ items: [event], next_cursor: null });
    }));
    renderTerminal();
    const panel = within(screen.getByTestId('bottom-panel'));
    const first = `测试规则事件 ${rows[0].security_code}`;
    expect(await panel.findByText(first)).toBeInTheDocument();
    fireEvent.click(within(screen.getByTestId('watch-table')).getByText(rows[1].name, { exact: false }));
    expect(await panel.findByText(`测试规则事件 ${rows[1].security_code}`)).toBeInTheDocument();
    expect(panel.queryByText(first)).not.toBeInTheDocument();
    expect(requested).toEqual(rows.map((r) => r.security_code));
  });

  it('空列表提示选择证券，账户为空时显示未选择账户', async () => {
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json({ ...body, rows: [], account: null })));
    const fetchSpy = vi.spyOn(globalThis, 'fetch');
    renderTerminal();
    await screen.findByText(/服务器时间 2026-11-02 10:31/);
    expect(await screen.findByText('请选择左侧的一只证券')).toBeInTheDocument();
    expect(screen.getByText('未选择账户')).toBeInTheDocument();
    expect(screen.queryByTestId('quote-head')).not.toBeInTheDocument();
    expect(fetchSpy).not.toHaveBeenCalledWith(expect.stringMatching(/\/api\/v1\/signals(?:\?|$)/), expect.anything());
  });

  it('终端请求失败给出错误提示并保留工具栏', async () => {
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json(errorBody('INTERNAL_ERROR', '读取失败'), { status: 500 })));
    renderTerminal();
    expect(await screen.findByRole('alert')).toHaveTextContent('服务内部错误，请稍后重试');
    expect(screen.getByRole('button', { name: /恢复默认布局/ })).toBeEnabled();
  });

  it('侧栏和底部面板可收起、展开，恢复默认布局重新展开各栏', async () => {
    // jsdom 没有布局测量，为真实分栏组件提供容器尺寸。
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(1200);
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(800);
    const user = userEvent.setup();
    renderTerminal();
    await screen.findByTestId('quote-head');
    for (const [name, title] of [['切换左栏', '展开左栏'], ['切换右栏', '展开右栏'], ['切换底部面板', '展开底部面板']]) {
      const button = screen.getByRole('button', { name });
      await user.click(button);
      await user.unhover(button);
      await user.hover(button);
      await waitFor(() => expect(screen.getAllByRole('tooltip').some((tip) => tip.textContent === title)).toBe(true));
      await user.unhover(button);
      await user.click(button);
    }
    await user.click(screen.getByRole('button', { name: '切换左栏' }));
    await user.click(screen.getByRole('button', { name: /恢复默认布局/ }));
    await user.hover(screen.getByRole('button', { name: '切换左栏' }));
    await waitFor(() => expect(screen.getAllByRole('tooltip').some((tip) => tip.textContent === '收起左栏')).toBe(true));
  });
});
