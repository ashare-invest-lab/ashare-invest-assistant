import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { qk } from '../../api/queries';
import type { BarsResponse, TerminalResponse } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { SIGNAL_EVENTS, SUGGESTIONS, TERMINAL_ACCOUNT, TERMINAL_ROWS } from '../../mocks/fixtures';
import { errorBody } from '../../mocks/handlerUtils';
import { server } from '../../mocks/server';
import { mockLoginAs } from '../../mocks/session';
import { waitForQueryCommit } from '../../test/timing';
import { TerminalPage } from './TerminalPage';

// 与现有终端测试一致，仅替换依赖真实 canvas 的图表。
vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div>日 K 图</div> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div>分时图</div> }));

const securities = [
  { security_code: '999992.SH', name: '虚构证券甲' },
  { security_code: '999993.SH', name: '虚构证券乙' },
  { security_code: '999994.SH', name: '虚构证券丙' },
];
const terminalRows = securities.map((security, index) => ({ ...TERMINAL_ROWS[index], ...security }));
const rows = terminalRows.slice(0, 2);
const body: TerminalResponse = {
  account_id: TERMINAL_ACCOUNT.account_id,
  server_time: '2026-11-02T02:31:00Z', trade_date: '2026-11-02', session: 'morning',
  account: TERMINAL_ACCOUNT, rows, truncated: true, unread_notifications: 0,
};
beforeEach(() => {
  mockLoginAs('demo_user');
  server.use(
    http.get('/api/v1/terminal', () => HttpResponse.json(body)),
    http.get('/api/v1/suggestions/:id', ({ params }) => {
      const row = rows.find((item) => item.suggestion?.id === params.id);
      const card = SUGGESTIONS.find((item) => item.id === params.id);
      if (!row || !card) return HttpResponse.json(errorBody('NOT_FOUND', '找不到候选信号卡'), { status: 404 });
      return HttpResponse.json({ ...card, security_code: row.security_code, name: row.name });
    }),
    http.get('/api/v1/securities/:code/bars', ({ params, request }) => {
      const row = rows.find((item) => item.security_code === params.code);
      if (!row) return HttpResponse.json(errorBody('NOT_FOUND', '找不到证券'), { status: 404 });
      const intraday = new URL(request.url).searchParams.get('freq') === '1m';
      return HttpResponse.json({
        security_code: row.security_code, name: row.name, freq: intraday ? '1m' : 'd',
        adjust: intraday ? 'none' : 'qfq', pre_close: null, adjust_as_of: null, next_before: null,
        items: [], data_status: 'unavailable', data_as_of: null, gaps: [],
      } satisfies BarsResponse);
    }),
  );
});
afterEach(() => vi.restoreAllMocks());

function renderTerminal(client = makeQueryClient(true)) {
  const router = createMemoryRouter([
    { path: '/terminal', element: <TerminalPage /> },
    { path: '/suggestions/:id', element: <h1>候选信号详情</h1> },
  ], { initialEntries: ['/terminal'] });
  render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
  return router;
}

describe('T-F51 交易终端', () => {
  it.each([
    ['0.25', '+0.25'], ['-0.25', '-0.25'], ['0.00', '0.00'], [null, '—（缺少计算基准）'],
  ])('当日盈亏 %s 在账户栏显示为 %s', async (value, expected) => {
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json({ ...body, rows: [],
      account: { ...TERMINAL_ACCOUNT, pnl_day: value } })));
    const client = makeQueryClient(true);
    renderTerminal(client);
    await waitForQueryCommit(client, qk.terminal('all'));
    const strip = within(screen.getByTestId('account-strip'));
    const amount = strip.getByText('当日盈亏').parentElement?.querySelector('b');
    expect(amount?.textContent).toBe(expected);
  });

  it('按证券区分无卡、卡内无结论和已有策略动作', async () => {
    const first = rows[0].suggestion!;
    const summary = { ...first, actions: [], consensus: 'none' };
    const card = { ...SUGGESTIONS.find(s => s.id === first.id)!,
      security_code: rows[0].security_code, name: rows[0].name, strategies: [],
      consensus: { status: 'none', actions: {} } };
    const missing = { ...terminalRows[2], suggestion: null };
    server.use(
      http.get('/api/v1/terminal', () => HttpResponse.json({ ...body,
        rows: [{ ...rows[0], suggestion: summary }, rows[1], missing] })),
      http.get('/api/v1/suggestions/:id', () => HttpResponse.json(card)),
    );
    renderTerminal();
    const watch = within(await screen.findByTestId('watch-table'));
    expect(await watch.findByText('本卡暂无策略结论')).toBeInTheDocument();
    expect(watch.getByText('暂无候选信号卡')).toBeInTheDocument();
    expect(watch.getAllByText(rows[1].suggestion!.actions[0].strategy_name.slice(0, 2)).length).toBeGreaterThan(0);
    expect(await screen.findByTestId('consensus-bar')).toHaveTextContent('本卡暂无策略结论');
  });
  it('账户金额未知时保留缺因与行情，券商余额参考明确标示', async () => {
    const reason = '最新成交未提供末余额，较早的现金不能代表成交后资金。';
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json({ ...body,
      account: { ...TERMINAL_ACCOUNT, post_close_snapshot_holdings: 1, cash_available: null, total_assets: null, pnl_day: null, position_pct: null, data_status: 'partial' },
      gaps: [{ key: 'cash', reason: 'user_input_missing', message: reason }] })));
    renderTerminal();
    const strip = await screen.findByTestId('account-strip');
    expect(await within(strip).findByText(reason)).toBeInTheDocument();
    expect(within(strip).getByText('可用资金').parentElement).toHaveTextContent('可用资金—');
    expect(within(strip).getByText('总资产').parentElement).toHaveTextContent('总资产—');
    expect(within(strip).getByText('总资产').parentElement).toHaveTextContent('1 只持仓按盘后快照估值');
    expect(await screen.findByTestId('quote-head')).toHaveTextContent(rows[0].name);
  });

  it('余额时点与可用资金、覆盖时点独立展示', async () => {
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json({ ...body, rows: [],
      account: { ...TERMINAL_ACCOUNT, cash: '0', cash_available: null, cash_as_of: '2041-05-09T15:00:00+08:00' } })));
    renderTerminal();
    const strip = await screen.findByTestId('account-strip');
    expect(strip).toHaveTextContent('本账户现金余额0');
    expect(strip).toHaveTextContent('最新已证余额 2041-05-09 15:00');
    expect(strip).toHaveTextContent('可用资金—');
    expect(strip).not.toHaveTextContent('已核至');
  });

  it.each([1, 0, null])('总资产采用账户级盘后估值家数 %s', async (count) => {
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json({ ...body, rows: [],
      account: { ...TERMINAL_ACCOUNT, total_assets: '2100', post_close_snapshot_holdings: count } })));
    renderTerminal();
    const strip = await screen.findByTestId('account-strip');
    const asset = within(strip).getByText('总资产').parentElement;
    expect(asset).toHaveTextContent('2,100');
    if (!count) expect(asset).not.toHaveTextContent('盘后快照');
    else expect(asset).toHaveTextContent(`${count} 只持仓按盘后快照估值`);
  });

  it.each([['trade_balance', '按成交末余额参考'], ['snapshot_balance', '按快照余额参考']])('注明余额来源 %s', async (basis, label) => {
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json({ ...body,
      account: { ...TERMINAL_ACCOUNT, cash_available: '0', cash_available_basis: basis } })));
    renderTerminal();
    expect((await screen.findByText(label)).parentElement).toHaveTextContent(`可用资金0${label}`);
  });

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
