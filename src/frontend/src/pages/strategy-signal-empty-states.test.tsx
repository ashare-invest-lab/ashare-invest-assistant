import { TodayPage } from "./today/TodayPage";
import { SuggestionIndex } from "./SuggestionIndex";
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { qk } from '../api/queries';
import type { TerminalResponse, TerminalRow } from '../api/types';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
import { TerminalPage } from '../features/terminal/TerminalPage';
import { INPUT_GAP, INSTANCE_LIST_INCOMPLETE, INSTANCE_READ_ERROR, NO_SIGNAL_YET } from '../lib/signalEmptyState';
import { server } from '../mocks/server';
import { CandidateSignalsPage } from './signals/CandidateSignalsPage';
import { StrategiesPage } from './strategies/StrategiesPage';
import { StrategyCardsPage } from './strategies/StrategyCardsPage';

vi.mock('../lib/env', () => ({ IS_MOCK: false }));
vi.mock('../features/terminal/ChartPanel', () => ({ ChartPanel: () => <div /> }));
vi.mock('../features/terminal/BottomPanel', () => ({ BottomPanel: () => <div /> }));

const DATE = '2026-12-11';
const OWNER = 'empty-states-owner';
const SYMBOL_A = '999991.SH';
const SYMBOL_B = '999992.SZ';
const empty = { items: [], next_cursor: null };
const notRunning = '当前没有运行中的策略实例，尚未生成候选信号';

const fail = (status = 500) =>
  HttpResponse.json({ error: { code: 'INTERNAL', message: '示例接口故障', details: null } }, { status });

const row = (security_code: string, name: string): TerminalRow => ({
  security_code, name, in_watchlist: true, focus: false, security_type: 'stock',
  quote: null, holding: null, suggestion: null, active_reason_count: 0,
  max_risk_level: null, data_status: 'unavailable', data_as_of: null,
});
const terminal: TerminalResponse = {
  account_id: null, server_time: '2026-12-11T10:01:00Z', trade_date: DATE,
  session: 'closed', account: null, rows: [row(SYMBOL_A, '虚构甲'), row(SYMBOL_B, '虚构乙')],
  truncated: false, unread_notifications: 0,
};
const today = {
  trade_date: DATE, account_id: null, session: 'closed', server_time: terminal.server_time,
  daily_report: { date: DATE, status: 'ready' }, focus: { items: [], more: false },
};
const instances = (...statuses: string[]) => ({
  items: statuses.map((status, index) => ({ id: `instance-${index}`, status })), next_cursor: null,
});
const report = (date: string, key: string) => ({
  date, gaps: [{ key, reason: 'no_source', message: '示例缺口' }],
});

const instanceRequests = vi.fn(() => HttpResponse.json(instances()));
const reportRequests = vi.fn<() => Response>(() => HttpResponse.json(report(DATE, 'pipeline.analysis')));
const cardRequests = vi.fn(() => HttpResponse.json(empty));

beforeEach(() => {
  instanceRequests.mockReset().mockImplementation(() => HttpResponse.json(instances()));
  reportRequests.mockReset().mockImplementation(() => HttpResponse.json(report(DATE, 'pipeline.analysis')));
  cardRequests.mockReset().mockImplementation(() => HttpResponse.json(empty));
  server.use(
    http.get('/api/v1/strategies', () => HttpResponse.json(empty)),
    http.get('/api/v1/strategy-instances', () => instanceRequests()),
    http.get('/api/v1/strategy-cards', () => cardRequests()),
    http.get('/api/v1/candidate-signals', () => HttpResponse.json(empty)),
    http.get('/api/v1/accounts', () => HttpResponse.json(empty)),
    http.get('/api/v1/me', () => HttpResponse.json({ id: OWNER, status: 'approved' })),
    http.get('/api/v1/today', () => HttpResponse.json(today)),
    http.get('/api/v1/daily-reports/:date', () => reportRequests()),
    http.get('/api/v1/terminal', () => HttpResponse.json(terminal)),
  );
});

function renderAt(path: string, client = makeQueryClient(true)) {
  const router = createMemoryRouter([
    { path: "/today", element: <TodayPage /> },
    { path: "/suggestions", element: <SuggestionIndex /> },
    { path: '/strategies', element: <StrategiesPage /> },
    { path: '/strategy-cards', element: <StrategyCardsPage /> },
    { path: '/candidate-signals', element: <CandidateSignalsPage /> },
    { path: '/terminal', element: <TerminalPage /> },
  ], { initialEntries: [path] });
  const view = render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
  return { router, client, unmount: view.unmount };
}

describe('策略库与知识卡', () => {
  it('正式模板为空时展示三张草稿研究卡及可达的只读入口', async () => {
    cardRequests.mockImplementation(() => HttpResponse.json({
      items: ['甲', '乙', '丙'].map((name, index) => ({
        id: `card-${index}`, key: `research-${index}`, name: `研究卡${name}`,
        category: '示例研究', horizons: [], completeness: 'draft', current_version_no: 1,
        source_kind: 'builtin', performance: null,
      })),
      next_cursor: null,
    }));
    renderAt('/strategies');
    const blank = await screen.findByTestId('strategies-empty');
    expect(within(blank).getByText('当前暂无可启用的正式/观察期策略模板')).toBeVisible();
    expect(await within(blank).findByText(/策略知识卡中已有 3 张研究卡/)).toBeVisible();
    expect(screen.getByTestId('strategies-cards-entry')).toHaveAttribute('href', '/strategy-cards');
    fireEvent.click(within(blank).getByTestId('strategies-to-cards'));
    expect(await screen.findByRole('heading', { name: '策略知识卡' })).toBeVisible();
    expect(await screen.findByRole('heading', { name: /研究卡甲/ })).toBeVisible();
  });

  it('存在不可启用模板时维持禁用开关，知识卡请求次数为零', async () => {
    server.use(
      http.get('/api/v1/strategies', () => HttpResponse.json({
        items: [{
          id: 'draft-template', key: 'draft-template', name: '示例模板', horizons: ['short'],
          current_version: { id: 'draft-version', version_no: 1, lifecycle: 'draft' },
          health: null, risk_level: 'normal',
        }],
        next_cursor: null,
      })),
      http.get('/api/v1/accounts', () => HttpResponse.json({
        items: [{ id: 'example-account' }], next_cursor: null,
      })),
    );
    renderAt('/strategies');
    expect(await screen.findByTestId('not-runnable-draft-template')).toBeVisible();
    expect(within(screen.getByTestId('enable-draft-template')).getByRole('switch')).toBeDisabled();
    expect(cardRequests).not.toHaveBeenCalled();
  });

  it('知识卡接口失败时保留策略库空态和阅读入口', async () => {
    cardRequests.mockImplementation(() => fail());
    const { client } = renderAt('/strategies');
    await waitFor(() => expect(client.getQueriesData({ queryKey: ['strategy-cards'] })).toHaveLength(1));
    await waitFor(() => {
      const [record] = client.getQueriesData({ queryKey: ['strategy-cards'] });
      expect(client.getQueryState(record[0])?.status).toBe('error');
    });
    const blank = screen.getByTestId('strategies-empty');
    expect(blank).toHaveTextContent('当前暂无可启用的正式/观察期策略模板');
    expect(within(blank).getByTestId('strategies-to-cards')).toHaveAttribute('href', '/strategy-cards');
    expect(screen.queryByText('示例接口故障')).toBeNull();
  });
});

describe('候选信号列表', () => {
  it('列表失败优先显示加载失败，实例请求次数为零', async () => {
    server.use(http.get('/api/v1/candidate-signals', () => fail()));
    renderAt('/candidate-signals?state=blocked');
    expect(await screen.findByText('候选信号列表加载失败，请稍后重试')).toBeVisible();
    expect(screen.queryByText('当前筛选条件下没有候选信号')).toBeNull();
    expect(instanceRequests).not.toHaveBeenCalled();
  });

  it('筛选为空时不读实例，清空四个筛选恢复未筛选诊断', async () => {
    instanceRequests.mockImplementation(() => HttpResponse.json(instances('paused', 'proposed')));
    const { router } = renderAt(`/candidate-signals?state=blocked&horizon=short&security_code=${SYMBOL_A}&instance_id=example&view=keep`);
    expect(await screen.findByText('当前筛选条件下没有候选信号')).toBeVisible();
    expect(instanceRequests).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('signals-clear-filters'));
    const blank = await screen.findByText(/当前没有运行中的策略实例/);
    expect(blank).toHaveTextContent('另有 2 个已暂停或待确认实例');
    expect(router.state.location.search).toBe('?view=keep');
    expect(screen.getByRole('link', { name: /查看我的策略实例/ })).toHaveAttribute('href', '/strategy-instances');
    expect(screen.getByRole('link', { name: /去策略库/ })).toHaveAttribute('href', '/strategies');
    expect(screen.getByRole('link', { name: /阅读策略知识卡/ })).toHaveAttribute('href', '/strategy-cards');
    expect(reportRequests).not.toHaveBeenCalled();
  });

  it('活跃但零命中且同日日报有输入缺口时，展示证据与日报链接', async () => {
    instanceRequests.mockImplementation(() => HttpResponse.json(instances('active')));
    renderAt('/candidate-signals');
    expect(await screen.findByText('已有 1 个运行中的策略实例，当前暂无命中的候选信号')).toBeVisible();
    expect(await screen.findByText(INPUT_GAP)).toBeVisible();
    expect(screen.getByRole('link', { name: /查看当日日报缺口/ })).toHaveAttribute('href', `/daily-reports/${DATE}`);
    expect(reportRequests).toHaveBeenCalledTimes(1);
  });

  it.each([
    { kind: '昨日日报', response: () => HttpResponse.json(report('2026-12-10', 'pipeline.analysis')), status: 'success' },
    { kind: '日报 404', response: () => fail(404), status: 'error' },
    { kind: '仅六维占位缺口', response: () => HttpResponse.json(report(DATE, 'stocks.f.pe_ttm_pit')), status: 'success' },
  ])('$kind 不能作为今日求值输入缺口的证据', async ({ response, status }) => {
    instanceRequests.mockImplementation(() => HttpResponse.json(instances('active')));
    reportRequests.mockImplementation(response);
    const { client } = renderAt('/candidate-signals');
    await waitFor(() => expect(client.getQueryState([...qk.dailyReport(DATE), OWNER])?.status).toBe(status));
    expect(await screen.findByText(NO_SIGNAL_YET)).toBeVisible();
    expect(screen.queryByText(INPUT_GAP)).toBeNull();
    expect(reportRequests).toHaveBeenCalledTimes(1);
  });

  it('截断但已见活跃实例时只展示已知下界，仍可核对日报', async () => {
    let page = 0;
    instanceRequests.mockImplementation(() => HttpResponse.json({
      items: [{ id: `instance-${page}`, status: page === 0 ? 'active' : 'paused' }],
      next_cursor: String(++page),
    }));
    renderAt('/candidate-signals');
    expect(await screen.findByText('已有 1+ 个运行中的策略实例，当前暂无命中的候选信号')).toBeVisible();
    expect(await screen.findByText(INPUT_GAP)).toBeVisible();
    expect(screen.queryByText(INSTANCE_LIST_INCOMPLETE)).toBeNull();
  });

  it('未就绪的同日日报不触发缺口请求', async () => {
    instanceRequests.mockImplementation(() => HttpResponse.json(instances('active')));
    server.use(http.get('/api/v1/today', () => HttpResponse.json({
      ...today, daily_report: { date: DATE, status: 'generating' },
    })));
    const { client } = renderAt('/candidate-signals');
    await waitFor(() => expect(client.getQueryState(qk.today)?.status).toBe('success'));
    expect(await screen.findByText(NO_SIGNAL_YET)).toBeVisible();
    expect(reportRequests).not.toHaveBeenCalled();
  });

  it('未批准的当前用户不能借用其他用户的同日缓存', async () => {
    instanceRequests.mockImplementation(() => HttpResponse.json(instances('active')));
    server.use(http.get('/api/v1/me', () => HttpResponse.json({ id: OWNER, status: 'pending' })));
    const client = makeQueryClient(true);
    client.setQueryData([...qk.dailyReport(DATE), 'other-owner'], report(DATE, 'pipeline.analysis'));
    renderAt('/candidate-signals', client);
    await waitFor(() => expect(client.getQueryState(qk.me)?.status).toBe('success'));
    expect(await screen.findByText(NO_SIGNAL_YET)).toBeVisible();
    expect(screen.queryByText(INPUT_GAP)).toBeNull();
    expect(reportRequests).not.toHaveBeenCalled();
  });
});

describe('终端与共享实例诊断', () => {
  it('终端失败时左表和右卡分别报告加载错误', async () => {
    server.use(http.get('/api/v1/terminal', () => fail()));
    renderAt('/terminal');
    expect(await screen.findByText('终端列表加载失败，请稍后重试')).toBeVisible();
    expect(screen.getByText('终端数据加载失败，无法读取候选信号卡')).toBeVisible();
    expect(instanceRequests).not.toHaveBeenCalled();
  });

  it('卡片详情读取失败不显示无卡，已全部有卡时不查询实例', async () => {
    server.use(
      http.get('/api/v1/terminal', () => HttpResponse.json({
        ...terminal,
        rows: [{
          ...terminal.rows[0],
          suggestion: {
            id: 'existing-card', created_at: terminal.server_time, status: 'open',
            consensus: 'none', actions: [], executability_status: 'unknown',
            divergent_dimensions: [], top_score: null,
          },
        }],
      })),
      http.get('/api/v1/suggestions/existing-card', () => fail()),
    );
    renderAt('/terminal');
    expect(await screen.findByText(/候选信号卡加载失败/)).toBeVisible();
    expect(screen.queryByText('暂无候选信号卡')).toBeNull();
    expect(instanceRequests).not.toHaveBeenCalled();
    expect(reportRequests).not.toHaveBeenCalled();
  });

  it('区分默认空表和持仓、自选范围为空', async () => {
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json({ ...terminal, rows: [] })));
    renderAt('/terminal');
    expect(await screen.findByText('暂无自选或持仓')).toBeVisible();
    fireEvent.click(screen.getByText('持仓', { exact: true }));
    expect(await screen.findByText('当前筛选（持仓）为空')).toBeVisible();
    fireEvent.click(screen.getByText('自选', { exact: true }));
    expect(await screen.findByText('当前筛选（自选）为空')).toBeVisible();
    expect(instanceRequests).not.toHaveBeenCalled();
  });

  it('只有已暂停实例时，左表与右卡给出已确认的零活跃状态', async () => {
    instanceRequests.mockImplementation(() => HttpResponse.json(instances('paused')));
    renderAt('/terminal');
    const panel = await screen.findByTestId('suggestion-empty-no-instance');
    expect(panel).toHaveTextContent(notRunning);
    expect(within(panel).getByRole('link', { name: /阅读策略知识卡/ })).toBeVisible();
    expect(within(panel).getByRole('link', { name: /去策略库/ })).toBeVisible();
    expect(within(screen.getByTestId('watch-table')).getAllByText('未启用策略').length).toBeGreaterThan(0);
    expect(reportRequests).not.toHaveBeenCalled();
  });

  it('同股可见输入缺口时提示证据，切到乙股时甲股缺口不能沿用', async () => {
    instanceRequests.mockImplementation(() => HttpResponse.json(instances('active')));
    reportRequests.mockImplementation(() => HttpResponse.json(report(DATE, `pipeline.daily_bars_missing:${SYMBOL_A}`)));
    renderAt('/terminal');
    const pane = await screen.findByTestId('suggestion-empty-no-hit');
    expect(await within(pane).findByText(INPUT_GAP)).toBeVisible();
    expect(within(pane).getByRole('link', { name: /查看当日日报缺口/ })).toHaveAttribute('href', `/daily-reports/${DATE}`);
    const watch = within(screen.getByTestId('watch-table'));
    expect(watch.getAllByText('暂无候选信号卡').length).toBeGreaterThan(0);
    fireEvent.click(watch.getByText('虚构乙'));
    await waitFor(() => expect(screen.getByTestId('suggestion-empty-no-hit')).toHaveTextContent(NO_SIGNAL_YET));
    expect(screen.queryByText(INPUT_GAP)).toBeNull();
  });

  it('实例读取失败时两个入口都不能误报零活跃', async () => {
    instanceRequests.mockImplementation(() => fail());
    const candidate = renderAt('/candidate-signals');
    expect(await screen.findByText(INSTANCE_READ_ERROR)).toBeVisible();
    expect(screen.queryByText(notRunning)).toBeNull();
    candidate.unmount();
    renderAt('/terminal');
    expect(await screen.findByText(INSTANCE_READ_ERROR)).toBeVisible();
    expect(screen.queryByText('未启用策略')).toBeNull();
    expect(screen.queryByTestId('suggestion-empty-no-instance')).toBeNull();
    expect(reportRequests).not.toHaveBeenCalled();
  });

  it('实例截断且未见活跃时，三处保持未决并且不查询日报', async () => {
    let page = 0;
    instanceRequests.mockImplementation(() => HttpResponse.json({
      items: [{ id: `paused-${page}`, status: 'paused' }], next_cursor: String(++page),
    }));
    const candidate = renderAt('/candidate-signals');
    expect(await screen.findByText(INSTANCE_LIST_INCOMPLETE)).toBeVisible();
    expect(screen.queryByText(notRunning)).toBeNull();
    expect(instanceRequests).toHaveBeenCalledTimes(10);
    candidate.unmount();
    renderAt('/terminal');
    expect(await screen.findByText(INSTANCE_LIST_INCOMPLETE, {}, { timeout: 5000 })).toBeVisible();
    const watch = within(screen.getByTestId('watch-table'));
    expect(watch.getAllByText('暂无候选信号卡').every((cell) => cell.title === INSTANCE_LIST_INCOMPLETE)).toBe(true);
    expect(watch.queryByText('未启用策略')).toBeNull();
    expect(screen.queryByTestId('suggestion-empty-no-instance')).toBeNull();
    expect(screen.queryByTestId('suggestion-empty-no-hit')).toBeNull();
    expect(reportRequests).not.toHaveBeenCalled();
  });
});

it.each(['/strategies', '/suggestions', '/candidate-signals', '/terminal', '/today'])(
  '%s 仅显式影子实例有常显研究警示、策略链接和数据日期',
  async (path) => {
    const research = {
      id: 'research-example', strategy_key: 'example', strategy_name: '示例研究',
      lifecycle: 'simulating', shadow_research: true, action: 'reduce', t_leg: null,
      status: 'active', data_as_of: terminal.server_time, as_of_date: DATE,
    };
    const ordinary = { ...research, id: 'ordinary', strategy_key: 'other', shadow_research: false };
    const actions = [research, ordinary];
    const suggestion = {
      id: 'example', status: 'active', created_at: terminal.server_time, name: '示例',
      security_code: SYMBOL_A, consensus: 'single', actions, top_score: null,
      executability_status: 'blocked', divergent_dimensions: [],
    };
    const focus = { ...row(SYMBOL_A, '虚构甲'), suggestion };
    const emptyList = { items: [], more: false };
    const signals = actions.map((r) => ({
      ...r, security_code: SYMBOL_A, name: '虚构甲', state: 'blocked', horizon: 'short',
      proposed_action: 'reduce', reason_ids: [], created_at: terminal.server_time,
      confidence: { level: 'low', value: 0 }, score: null,
    }));
    server.use(
      http.get('/api/v1/strategy-instances', () => HttpResponse.json({ ...empty, items: actions })),
      http.get('/api/v1/suggestions', () => HttpResponse.json({ ...empty, items: [suggestion] })),
      http.get('/api/v1/candidate-signals', () => HttpResponse.json({ ...empty, items: signals })),
      http.get('/api/v1/terminal', () => HttpResponse.json({ ...terminal, rows: [focus] })),
      http.get('/api/v1/watchlist', () => HttpResponse.json({ items: [], caps: { watchlist: 100, focus: 10 } })),
      http.get('/api/v1/today', () => HttpResponse.json({
        ...today, focus: { ...emptyList, items: [focus] },
        market: { regime: null, regime_position_range: null, data_status: 'fresh' },
        pending_plan_drafts: emptyList, released_reasons: emptyList, risk_flags: emptyList,
        invalidations_today: emptyList, alerts: emptyList, plan_triggers: emptyList,
        data_gaps: emptyList, evidence: [], unread_notifications: 0,
        reconciliation: { status: 'not_imported', as_of: null, diff_count: 0, important_count: 0 },
        daily_report: { date: DATE, status: 'not_yet' },
      })),
    );
    renderAt(path);
    const badge = await screen.findByTestId('shadow-research', {}, { timeout: 5000 });
    expect(within(badge).getByText('影子/研究｜研究用、未经实盘验证')).toBeVisible();
    expect(badge).toHaveTextContent(DATE);
    expect(within(badge).getByRole('link')).toHaveAttribute('href', '/strategies#shadow-example');
    expect(badge.closest('details')).toBeNull();
    expect(screen.getAllByTestId('shadow-research')).toHaveLength(1);
  },
);
