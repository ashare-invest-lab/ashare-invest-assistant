import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { delay, http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import type { StrategyInstance } from '../api/strategyTypes';
import type { Bar, DailyReport, Gap, MarketIndexQuote, MarketOverview, TView, TerminalRow, TodayResponse } from '../api/types';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
import { isPlannedMarketGap } from '../features/daily/gapFields';
import {
  INSTANCE_LIST_INCOMPLETE, INSTANCE_READ_ERROR, NO_SIGNAL_YET,
} from '../lib/signalEmptyState';
import { TERMINAL_ROWS } from '../mocks/fixtures';
import { MARKET_OVERVIEW } from '../mocks/marketFixtures';
import { server } from '../mocks/server';
import { mockLoginAs } from '../mocks/session';
import { todayViewReport } from '../mocks/todayFixtures';
import { MarketPage } from './market/MarketPage';
import { SuggestionIndex } from './SuggestionIndex';
import { TodayPage } from './today/TodayPage';
import { TViewCell } from './today/tView';
import { T_VIEW_UNAVAILABLE } from './today/tViewModel';
import { R2_TEXT, buildReportGaps } from './today/todayView';

vi.mock('../components/charts/KlineChart', () => ({ KlineChart: ({ bars }: { bars: Bar[] }) => <div data-testid="kline">{bars.length}</div> }));
vi.mock('../components/charts/IntradayChart', () => ({ IntradayChart: ({ bars }: { bars: Bar[] }) => <div data-testid="intraday">{bars.length}</div> }));

const DATE = '2026-11-30';
const CODE_A = '999991.SH';
const CODE_B = '999992.SH';
const CODE_C = '999993.SH';
const CODE_D = '999994.SH';
const CODE_E = '999995.SH';
const ACCOUNT: NonNullable<DailyReport['account']> = {
  total_assets: '100000.00', cash: '20000.00', position_pct: '80.00', pnl_day: '120.00', position_vs_regime: null,
};
const EMPTY_LIST = { items: [], more: false };
const BASE_HELD = TERMINAL_ROWS.find((r) => r.holding)!;
const HELD_ROW: TerminalRow = { ...BASE_HELD, security_code: CODE_A, name: '虚构甲', suggestion: null };
const WITH_SG_ROW: TerminalRow = {
  ...HELD_ROW,
  suggestion: BASE_HELD.suggestion ?? TERMINAL_ROWS.find((r) => r.suggestion)!.suggestion,
};

function mkGap(key: string, reason: Gap['reason'], message: string): Gap {
  return { key, reason, message };
}

function mkToday(overrides: Partial<TodayResponse> = {}): TodayResponse {
  return {
    account_id: null,
    server_time: '2026-11-30T10:40:00Z',
    trade_date: DATE,
    session: 'closed',
    market: { regime: null, regime_position_range: null, data_status: 'fresh' },
    focus: { items: [HELD_ROW], more: false },
    pending_plan_drafts: EMPTY_LIST,
    released_reasons: EMPTY_LIST,
    risk_flags: EMPTY_LIST,
    invalidations_today: EMPTY_LIST,
    daily_report: { date: DATE, status: 'ready' },
    reconciliation: { status: 'matched', as_of: null, diff_count: 0, important_count: 0 },
    unread_notifications: 0,
    alerts: EMPTY_LIST,
    plan_triggers: EMPTY_LIST,
    data_gaps: EMPTY_LIST,
    evidence: [],
    ...overrides,
  };
}

function mkInstance(status: StrategyInstance['status'], idSuffix: string): StrategyInstance {
  return {
    id: `inst-${idSuffix}`,
    strategy_id: 'strat-1',
    strategy_key: 'demo_strat',
    strategy_name: '虚构策略',
    strategy_version_id: 'ver-1',
    version_no: 1,
    account_id: 'acct-1',
    scope: 'account',
    security_code: null,
    horizon: 'swing',
    status,
    param_overrides: {},
    created_at: '2026-11-01T00:00:00Z',
    updated_at: '2026-11-01T00:00:00Z',
  } as unknown as StrategyInstance;
}

function mountPage(initialPath: string) {
  const router = createMemoryRouter([
    { path: '/today', element: <TodayPage /> },
    { path: '/suggestions', element: <SuggestionIndex /> },
    { path: '/market', element: <MarketPage /> },
    { path: '/strategies', element: <div>策略库页</div> },
    { path: '/strategy-cards', element: <div>知识卡页</div> },
    { path: '/strategy-instances', element: <div>策略实例页</div> },
    { path: '/settings/data-licence', element: <div>数据证书页</div> },
  ], { initialEntries: [initialPath] });
  return render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
}

beforeEach(() => {
  mockLoginAs('demo_user');
  server.use(http.get('/api/v1/watchlist', () => HttpResponse.json({ items: [], caps: { watchlist: 100, focus: 20 } })));
});

describe('/today 日报缺口同因去重与策略入口', () => {
  it('全局阻断折叠裸 stocks.<证券> 重述，保留单股日线与价格缺口，并在无全局阻断时保留该股无候选信号', async () => {
    const withGlobal = buildReportGaps([
      mkGap('pipeline.active_instances_missing', 'no_source', '无活跃实例'),
      mkGap(`stocks.${CODE_A}`, 'no_source', '无建议'),
      mkGap(`stocks.${CODE_B}`, 'no_source', '无建议'),
      mkGap(`pipeline.daily_bars_missing:${CODE_B}`, 'no_source', '缺日线'),
      mkGap(`account.${CODE_C}.price`, 'no_source', '缺现价'),
    ], 'S9', (code) => ({ [CODE_B]: '虚构乙', [CODE_C]: '虚构丙' }[code] ?? null));
    expect(withGlobal.general).toEqual([{ text: '还没有启用中的策略实例。', route: '/strategy-instances' }]);
    expect(withGlobal.securities).toEqual([
      { code: CODE_B, name: '虚构乙', lines: [{ text: '今日缺少日 K 数据，未参与分析。', route: undefined }] },
      { code: CODE_C, name: '虚构丙', lines: [{ text: '缺现价，按成本估算。' }] },
    ]);

    const withSourceGate = buildReportGaps([
      mkGap('pipeline.runtime_source_gate:f.main_net_20d:unverified', 'no_source', '未验证'),
      mkGap(`stocks.${CODE_A}`, 'no_source', '无建议'),
    ], 'S9', () => null);
    expect(withSourceGate.securities).toEqual([]);

    const withoutGlobal = buildReportGaps([
      mkGap(`stocks.${CODE_D}`, 'no_source', '无建议'),
    ], 'S9', () => null);
    expect(withoutGlobal.securities).toEqual([
      { code: CODE_D, name: null, lines: [{ text: '该股无候选信号。' }] },
    ]);

    const report = todayViewReport(DATE, [
      'pipeline.active_instances_missing',
      `stocks.${CODE_A}`,
      `stocks.${CODE_B}`,
      `pipeline.daily_bars_missing:${CODE_B}`,
    ], ACCOUNT);
    server.use(
      http.get('/api/v1/today', () => HttpResponse.json(mkToday())),
      http.get('/api/v1/daily-reports/:date', () => HttpResponse.json(report)),
      http.get('/api/v1/strategy-instances', () => HttpResponse.json({ items: [], next_cursor: null })),
    );
    mountPage('/today');
    const gapList = await screen.findByTestId('today-report-gaps');
    expect(within(gapList).getByTestId('report-gap-route')).toHaveAttribute('href', '/strategy-instances');
    expect(within(gapList).getByRole('link', { name: '去策略库 ›' })).toHaveAttribute('href', '/strategies');
    expect(within(gapList).getByRole('link', { name: '阅读策略知识卡 ›' })).toHaveAttribute('href', '/strategy-cards');
    expect(within(gapList).queryByTestId(`report-gap-sec-${CODE_A}`)).toBeNull();
    expect(within(gapList).getByTestId(`report-gap-sec-${CODE_B}`)).toHaveTextContent('今日缺少日 K 数据，未参与分析。');
    expect(gapList).not.toHaveTextContent('该股无候选信号。');
  });
});

describe('/today NoSignals 五态生命周期与零请求守卫', () => {
  it('确认零活跃（含暂停计数）与活跃零命中均准确分因且不含买卖字样', async () => {
    const report = todayViewReport(DATE, [], ACCOUNT);
    server.use(
      http.get('/api/v1/today', () => HttpResponse.json(mkToday())),
      http.get('/api/v1/daily-reports/:date', () => HttpResponse.json(report)),
      http.get('/api/v1/strategy-instances', () => HttpResponse.json({
        items: [mkInstance('paused', '1'), mkInstance('proposed', '2')], next_cursor: null,
      })),
    );
    const first = mountPage('/today');
    const noSig = await screen.findByTestId('today-no-signals');
    await waitFor(() => expect(noSig).toHaveTextContent('当前没有运行中的策略实例，另有 2 个已暂停或待确认实例'));
    expect(noSig.textContent?.startsWith(R2_TEXT)).toBe(true);
    expect(noSig.textContent).not.toMatch(/买入|卖出/);
    expect(within(noSig).getByRole('link', { name: '去策略库 ›' })).toHaveAttribute('href', '/strategies');
    expect(within(noSig).getByRole('link', { name: '阅读策略知识卡 ›' })).toHaveAttribute('href', '/strategy-cards');
    expect(within(noSig).getByRole('link', { name: '查看我的策略实例 ›' })).toHaveAttribute('href', '/strategy-instances');
    first.unmount();

    server.use(
      http.get('/api/v1/strategy-instances', () => HttpResponse.json({
        items: [mkInstance('active', '3'), mkInstance('active', '4')], next_cursor: null,
      })),
    );
    mountPage('/today');
    const activeNoSig = await screen.findByTestId('today-no-signals');
    await waitFor(() => expect(activeNoSig).toHaveTextContent(`已有 2 个运行中的策略实例，${NO_SIGNAL_YET}`));
    expect(activeNoSig.textContent?.startsWith(R2_TEXT)).toBe(true);
    expect(activeNoSig.textContent).not.toMatch(/买入|卖出/);
  });

  it('禁止在实例查询 pending、500 或 truncated 且 0 活跃时误报零活跃或展示策略库误导入口', async () => {
    const report = todayViewReport(DATE, [], ACCOUNT);
    server.use(
      http.get('/api/v1/today', () => HttpResponse.json(mkToday())),
      http.get('/api/v1/daily-reports/:date', () => HttpResponse.json(report)),
      http.get('/api/v1/strategy-instances', async () => {
        await delay('infinite');
        return HttpResponse.json({ items: [], next_cursor: null });
      }),
    );
    const pendingView = mountPage('/today');
    const pendingBox = await screen.findByTestId('today-no-signals');
    expect(pendingBox).toHaveTextContent(`${R2_TEXT}（正在核对策略实例状态…）`);
    expect(pendingBox).not.toHaveTextContent('没有运行中的策略实例');
    expect(within(pendingBox).queryByRole('link', { name: /去策略库/ })).toBeNull();
    pendingView.unmount();

    server.use(
      http.get('/api/v1/strategy-instances', () => HttpResponse.json(
        { error: { code: 'INTERNAL_ERROR', message: '失败', details: null } }, { status: 500 },
      )),
    );
    const errorView = mountPage('/today');
    const errorBox = await screen.findByTestId('today-no-signals');
    await waitFor(() => expect(errorBox).toHaveTextContent(`${R2_TEXT}（${INSTANCE_READ_ERROR}）`));
    expect(errorBox).not.toHaveTextContent('没有运行中的策略实例');
    expect(within(errorBox).queryByRole('link', { name: /去策略库/ })).toBeNull();
    errorView.unmount();

    server.use(
      http.get('/api/v1/strategy-instances', ({ request }) => {
        const cursor = new URL(request.url).searchParams.get('cursor');
        const page = cursor ? Number(cursor) : 1;
        return HttpResponse.json({ items: [mkInstance('paused', `p${page}`)], next_cursor: String(page + 1) });
      }),
    );
    mountPage('/today');
    const truncBox = await screen.findByTestId('today-no-signals');
    await waitFor(() => expect(truncBox).toHaveTextContent(`${R2_TEXT}（${INSTANCE_LIST_INCOMPLETE}）`));
    expect(truncBox).not.toHaveTextContent('没有运行中的策略实例');
    expect(within(truncBox).queryByRole('link', { name: /去策略库/ })).toBeNull();
    expect(within(truncBox).getByRole('link', { name: '查看我的策略实例 ›' })).toHaveAttribute('href', '/strategy-instances');
  });

  it('非 S9 或已有候选信号时禁止请求 /strategy-instances', async () => {
    const instanceCalls = vi.fn();
    server.use(
      http.get('/api/v1/today', () => HttpResponse.json(mkToday({ focus: { items: [WITH_SG_ROW], more: false } }))),
      http.get('/api/v1/daily-reports/:date', () => HttpResponse.json(todayViewReport(DATE, [], ACCOUNT))),
      http.get('/api/v1/strategy-instances', () => {
        instanceCalls();
        return HttpResponse.json({ items: [], next_cursor: null });
      }),
    );
    const withSignalView = mountPage('/today');
    await screen.findByTestId('today-account');
    expect(screen.queryByTestId('today-no-signals')).toBeNull();
    await delay(30);
    expect(instanceCalls).toHaveBeenCalledTimes(0);
    withSignalView.unmount();

    server.use(
      http.get('/api/v1/today', () => HttpResponse.json(mkToday({ daily_report: { date: DATE, status: 'not_yet' } }))),
    );
    mountPage('/today');
    await screen.findByTestId('today-status-bar');
    expect(screen.queryByTestId('today-no-signals')).toBeNull();
    await delay(30);
    expect(instanceCalls).toHaveBeenCalledTimes(0);
  });
});

describe('顶栏 /suggestions 空态五态分因与筛选零请求守卫', () => {
  it('未筛选空列表覆盖五态（pending/error/confirmedZeroActive/active>0/truncated）且非确认零活跃不误导', async () => {
    server.use(
      http.get('/api/v1/suggestions', () => HttpResponse.json({ items: [], next_cursor: null })),
      http.get('/api/v1/strategy-instances', async () => {
        await delay('infinite');
        return HttpResponse.json({ items: [], next_cursor: null });
      }),
    );
    const v1 = mountPage('/suggestions');
    expect(await screen.findByText('正在核对策略实例状态…')).toBeVisible();
    expect(screen.queryByText(/没有运行中的策略实例/)).toBeNull();
    v1.unmount();

    server.use(
      http.get('/api/v1/strategy-instances', () => HttpResponse.json(
        { error: { code: 'INTERNAL_ERROR', message: '失败', details: null } }, { status: 500 },
      )),
    );
    const v2 = mountPage('/suggestions');
    expect(await screen.findByText(INSTANCE_READ_ERROR)).toBeVisible();
    expect(screen.queryByRole('link', { name: /去策略库/ })).toBeNull();
    v2.unmount();

    server.use(
      http.get('/api/v1/strategy-instances', () => HttpResponse.json({
        items: [mkInstance('paused', 's1')], next_cursor: null,
      })),
    );
    const v3 = mountPage('/suggestions');
    expect(await screen.findByText('当前没有运行中的策略实例，尚未生成候选信号卡')).toBeVisible();
    expect(screen.getByText(/另有 1 个已暂停或待确认实例/)).toBeVisible();
    expect(screen.getByRole('link', { name: '去策略库 ›' })).toHaveAttribute('href', '/strategies');
    expect(screen.getByRole('link', { name: '阅读策略知识卡 ›' })).toHaveAttribute('href', '/strategy-cards');
    expect(screen.getByRole('link', { name: '查看我的策略实例 ›' })).toHaveAttribute('href', '/strategy-instances');
    v3.unmount();

    server.use(
      http.get('/api/v1/strategy-instances', () => HttpResponse.json({
        items: [mkInstance('active', 's2'), mkInstance('active', 's3')], next_cursor: null,
      })),
    );
    const v4 = mountPage('/suggestions');
    expect(await screen.findByText('已有 2 个运行中的策略实例，当前暂无生效的候选信号卡')).toBeVisible();
    expect(screen.getByText(new RegExp(NO_SIGNAL_YET))).toBeVisible();
    v4.unmount();

    server.use(
      http.get('/api/v1/strategy-instances', ({ request }) => {
        const cursor = new URL(request.url).searchParams.get('cursor');
        const page = cursor ? Number(cursor) : 1;
        return HttpResponse.json({ items: [mkInstance('paused', `sp${page}`)], next_cursor: String(page + 1) });
      }),
    );
    mountPage('/suggestions');
    expect(await screen.findByText(INSTANCE_LIST_INCOMPLETE)).toBeVisible();
    expect(screen.queryByText(/没有运行中的策略实例/)).toBeNull();
    expect(screen.queryByRole('link', { name: /去策略库/ })).toBeNull();
    expect(screen.getByRole('link', { name: '查看我的策略实例 ›' })).toHaveAttribute('href', '/strategy-instances');
  });

  it('带筛选条件的空 /suggestions 保留筛选空态且禁止请求 /strategy-instances', async () => {
    const instanceCalls = vi.fn();
    server.use(
      http.get('/api/v1/suggestions', () => HttpResponse.json({ items: [], next_cursor: null })),
      http.get('/api/v1/strategy-instances', () => {
        instanceCalls();
        return HttpResponse.json({ items: [], next_cursor: null });
      }),
    );
    mountPage(`/suggestions?status=invalidated&security_code=${CODE_A}`);
    expect(await screen.findByText('当前筛选没有候选信号卡')).toBeVisible();
    await delay(30);
    expect(instanceCalls).toHaveBeenCalledTimes(0);
  });
});

describe('TViewCell 常规 unavailable 行内降噪与非常规 reason 盒式保留', () => {
  const baseUnavailable: TView = {
    vwap: null, dev_pct: null, volume_ratio: null, base_qty: null, sellable_qty: null,
    as_of: null, data_status: 'unavailable', gaps: [],
  };

  it('仅含 no_source / user_input_missing 时同行紧凑展示，含证书或上游错误时走盒式 GapNote', () => {
    const compact = render(
      <TViewCell
        code={CODE_A}
        t={{
          ...baseUnavailable,
          gaps: [
            mkGap('t_view.intraday', 'no_source', '盘后暂无分时'),
            mkGap('t_view.cost', 'user_input_missing', '待补录成本'),
          ],
        }}
      />,
    );
    const cell = screen.getByTestId(`t-view-${CODE_A}`);
    expect(cell).toHaveAttribute('data-state', 'unavailable');
    expect(cell).toHaveTextContent(T_VIEW_UNAVAILABLE);
    const inlineGaps = within(cell).getByTestId(`t-view-${CODE_A}-gaps`);
    expect(inlineGaps.tagName).toBe('SPAN');
    expect(inlineGaps).toHaveTextContent('（盘后暂无分时；待补录成本）');
    expect(within(cell).queryByRole('note')).toBeNull();
    compact.unmount();

    const router = createMemoryRouter([{
      path: '/',
      element: (
        <div>
          <TViewCell
            code={CODE_B}
            t={{
              ...baseUnavailable,
              gaps: [
                mkGap('t_view.intraday', 'no_source', '缺分时'),
                mkGap('t_view.licence', 'data_licence_unavailable', '缺少本人数据证书'),
              ],
            }}
          />
          <TViewCell
            code={CODE_C}
            t={{ ...baseUnavailable, gaps: [mkGap('t_view.intraday', 'upstream_error', '上游读取异常')] }}
          />
        </div>
      ),
    }]);
    render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
    const licCell = screen.getByTestId(`t-view-${CODE_B}`);
    expect(within(licCell).getByRole('note')).toBeVisible();
    expect(within(licCell).getByTestId('gap-licence-link')).toHaveAttribute('href', '/settings/data-licence');
    const errCell = screen.getByTestId(`t-view-${CODE_C}`);
    expect(within(errCell).getByRole('note')).toHaveTextContent('上游读取异常');
  });
});

describe('/market G1 F25 一级直显、BJ 二级折叠与 /today /market 双未验证常显', () => {
  const indexA: MarketIndexQuote = {
    security_code: CODE_A, name: '虚构指数甲', price: '3100.00', change_pct: '0.50', amount: '10000',
    t: '2026-11-30T15:00:00+08:00',
  };
  const baseMarket: MarketOverview = {
    ...MARKET_OVERVIEW,
    trade_date: DATE,
    data_status: 'partial',
    indices: [indexA],
    gaps: [],
  };

  it('本人池无北交所时仅折叠独立门闩，沪深缺涨跌幅仍直显', async () => {
    const key = 'market.breadth.bj_gate';
    const gate = 'BJ 门闩待 T-A172 §10 可信证据';
    const absent = gate + '（本人池无北交所标的，沪深口径照常统计）';
    expect(isPlannedMarketGap(mkGap(key, 'no_source', gate))).toBe(false);
    expect(isPlannedMarketGap(mkGap(key, 'upstream_error', absent))).toBe(false);
    expect(isPlannedMarketGap(mkGap('market.breadth', 'no_source', absent))).toBe(false);
    const gaps = [mkGap(key, 'no_source', absent), mkGap('market.breadth', 'no_source', '沪深缺涨跌幅比较值')];
    server.use(http.get('/api/v1/market/overview', () => HttpResponse.json({ ...baseMarket, gaps })));
    mountPage('/market');
    const note = await screen.findByTestId('market-gap-note');
    expect(within(note).getByText(/沪深缺涨跌幅比较值/)).toBeVisible();
    const details = within(note).getByTestId('market-gap-tier-planned');
    expect(within(details).getByText(/本人池无北交所标的/)).not.toBeVisible();
  });

  it('isPlannedMarketGap 移出 F25 market.regime 并保留 BJ 本人池无北交所标的折叠', () => {
    expect(isPlannedMarketGap(mkGap('market.regime', 'no_source', 'F25/G-02 参数未批准，未生成市场环境结论'))).toBe(false);
    expect(isPlannedMarketGap(mkGap('market.regime', 'no_source', '大盘环境（参数未验证｜仅供展示）：指数预热不足'))).toBe(false);
    expect(isPlannedMarketGap(mkGap('market.breadth.bj_gate', 'no_source', 'BJ 门闩待 T-A172 §10 可信证据（本人池无北交所标的）'))).toBe(true);
    expect(isPlannedMarketGap(mkGap('market.breadth.bj_gate', 'no_source', 'BJ 门闩待 T-A172 §10 可信证据'))).toBe(false);
    expect(isPlannedMarketGap(mkGap('market.breadth.bj_gate', 'upstream_error', '本人池无北交所标的'))).toBe(false);
    expect(isPlannedMarketGap(mkGap('market.regime', 'no_source', '未生成市场环境结论（虚构夹具）'))).toBe(false);
    expect(isPlannedMarketGap(mkGap('market.regime', 'upstream_error', 'F25/G-02 参数未批准，上游异常'))).toBe(false);
    expect(isPlannedMarketGap(mkGap('market.breadth', 'no_source', 'F25/G-02 参数未批准'))).toBe(false);
  });

  it('折叠 BJ 门闩与可见指数卡重述至默认闭合二级区，保留单一 role=note 且展开可读', async () => {
    const body: MarketOverview = {
      ...baseMarket,
      gaps: [
        mkGap('market.breadth.bj_gate', 'no_source', 'BJ 门闩待 T-A172 §10 可信证据（本人池无北交所标的）'),
        mkGap(`market.indices.${CODE_A}`, 'no_source', '指数卡缺口已就近展示'),
      ],
    };
    server.use(http.get('/api/v1/market/overview', () => HttpResponse.json(body)));
    mountPage('/market');
    const note = await screen.findByTestId('market-gap-note');
    expect(screen.getAllByRole('note')).toHaveLength(1);
    expect(note).toHaveTextContent('市场主链行情正常，待接入参数或分卡说明已折叠');
    const details = within(note).getByTestId('market-gap-tier-planned') as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(within(details).getByText(/本人池无北交所标的/)).not.toBeVisible();
    await userEvent.click(within(details).getByText('待接入参数或分卡已展示说明（2 项）'));
    expect(details.open).toBe(true);
    expect(within(details).getByText(/本人池无北交所标的/)).toBeVisible();
    expect(within(details).getByText(/指数卡缺口已就近展示/)).toBeVisible();
    expect(details.querySelectorAll('[data-reason="no_source"]')).toHaveLength(2);
    const regimePanel = screen.getByTestId('regime-panel');
    expect(within(regimePanel).getByText('参数未验证｜仅供展示')).toBeVisible();
    expect(within(regimePanel).getByText('宽度阈值 0.50 / 0.40（参数未验证）')).toBeVisible();
    expect(within(regimePanel).getByText('工程覆盖保护门槛（95%，参数未验证）')).toBeVisible();
  });

  it('F25 market.regime 缺口一级直显不可折叠，同时保留 BJ 二级折叠', async () => {
    const body: MarketOverview = {
      ...baseMarket,
      gaps: [
        mkGap('market.regime', 'upstream_error', '上游环境服务超时，未生成市场环境结论'),
        mkGap('market.regime', 'no_source', '大盘环境（参数未验证｜仅供展示）：沪深300指数预热不足（20日 5/20、60日 5/45）'),
        mkGap('market.breadth', 'no_source', '市场宽度缺源'),
        mkGap('market.turnover_total', 'no_source', '两市成交额缺源'),
        mkGap(`market.indices.${CODE_A}`, 'data_licence_unavailable', '指数甲缺少本人证书'),
        mkGap(`market.indices.${CODE_E}`, 'no_source', '未展示指数戊缺源'),
        mkGap('market.breadth.bj_gate', 'no_source', 'BJ 门闩待 T-A172 §10 可信证据（本人池无北交所标的）'),
      ],
    };
    server.use(http.get('/api/v1/market/overview', () => HttpResponse.json(body)));
    mountPage('/market');
    const note = await screen.findByTestId('market-gap-note');
    const details = within(note).getByTestId('market-gap-tier-planned') as HTMLDetailsElement;
    expect(details.open).toBe(false);

    // 确认 F25 market.regime 与真实运行/证书/未展示指数缺口均在一级直显可见，而非藏在闭合 <details> 中
    expect(within(note).getByText(/上游环境服务超时，未生成市场环境结论/)).toBeVisible();
    expect(within(note).getByText(/沪深300指数预热不足/)).toBeVisible();
    expect(within(note).getByText(/市场宽度缺源/)).toBeVisible();
    expect(within(note).getByText(/两市成交额缺源/)).toBeVisible();
    expect(within(note).getByText(/指数甲缺少本人证书/)).toBeVisible();
    expect(within(note).getByText(/未展示指数戊缺源/)).toBeVisible();
    expect(within(note).getByTestId('gap-licence-link')).toBeVisible();
    expect(within(details).getByText('待接入参数或分卡已展示说明（1 项）')).toBeVisible();
    expect(within(details).getByText(/本人池无北交所标的/)).not.toBeVisible();
  });

  it('/today 在大盘环境未知与已知态均常显双未验证提示，空值保持未知不补算', async () => {
    server.use(
      http.get('/api/v1/today', () => HttpResponse.json(mkToday())),
      http.get('/api/v1/daily-reports/:date', () => HttpResponse.json(todayViewReport(DATE, [], ACCOUNT))),
    );
    const v1 = mountPage('/today');
    const regNull = await screen.findByTestId('today-regime');
    expect(regNull).toHaveTextContent('大盘环境：未知');
    expect(within(regNull).getByText('参数未验证｜仅供展示')).toBeVisible();
    expect(within(regNull).getByText('宽度阈值 0.50 / 0.40（参数未验证）')).toBeVisible();
    expect(within(regNull).getByText('工程覆盖保护门槛（95%，参数未验证）')).toBeVisible();
    v1.unmount();

    server.use(
      http.get('/api/v1/today', () => HttpResponse.json(mkToday({
        market: { regime: 'uptrend', regime_position_range: { min_pct: '60', max_pct: '90' }, data_status: 'fresh' },
      }))),
    );
    mountPage('/today');
    const regKnown = await screen.findByTestId('today-regime');
    expect(regKnown).toHaveTextContent('大盘环境：上行');
    expect(regKnown).toHaveTextContent('参考仓位区间 60–90%');
    expect(within(regKnown).getByText('参数未验证｜仅供展示')).toBeVisible();
    expect(within(regKnown).getByText('宽度阈值 0.50 / 0.40（参数未验证）')).toBeVisible();
    expect(within(regKnown).getByText('工程覆盖保护门槛（95%，参数未验证）')).toBeVisible();
  });
});
