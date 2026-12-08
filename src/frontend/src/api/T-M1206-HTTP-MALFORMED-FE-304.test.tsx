import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter, Route, Routes } from 'react-router';
import { TerminalPage } from '../features/terminal/TerminalPage';
import { quoteFreshnessAt } from '../lib/quoteDisplay';
import { SECURITY_CODES } from '../mocks/fixtures';
import { securityProfile } from '../mocks/marketFixtures';
import { server } from '../mocks/server';
import { StockPage } from '../pages/stock/StockPage';
import { TodayPage } from '../pages/today/TodayPage';
import { actOnQueryUpdate } from '../test/timing';
import { aggregateSource, type Aggregate } from './aggregateQuoteSource';
import { mk } from './marketQueries';
import { qk } from './queries';
import type { BarsResponse, QuoteItem, TerminalResponse, TerminalRow, TodayResponse } from './types';

vi.mock('../features/terminal/ChartPanel', () => ({ ChartPanel: () => null }));
vi.mock('../features/terminal/BottomPanel', () => ({ BottomPanel: () => null }));
vi.mock('../features/terminal/SuggestionPanel', () => ({ SuggestionPanel: () => null }));
vi.mock('../features/watchlist/WatchlistSection', () => ({ WatchlistSection: () => null }));
vi.mock('../features/watchlist/WatchlistToggle', () => ({ WatchlistToggle: () => null }));
vi.mock('../features/research/AddToResearch', () => ({ AddToResearch: () => null }));
vi.mock('../pages/stock/PriceChartPanel', () => ({ PriceChartPanel: () => null }));
vi.mock('../pages/stock/StockTabs', () => ({
  AnnouncementsTab: () => null, FactorsTab: () => null, FinancialsTab: () => null, FundFlowTab: () => null,
}));

// 合成证券与合成报价。固定接收时点，复用现有 HTTP 校验。
const code = '999994.SH';
const name = '虚构证券';
const day = '2041-05-07';
const oldAt = `${day}T10:00:00+08:00`;
const newAt = `${day}T10:01:00+08:00`;
const observedAt = `${day}T10:02:00+08:00`;
const oldTag = 'W/"S"';
const newTag = 'W/"B"';

type Endpoint = 'terminal' | 'today' | 'quotes';

function body(endpoint: Endpoint, t: string, price: string) {
  const quote = { price, change_pct: '0.10', amount: '200.50', t };
  const status = { data_as_of: t, data_status: 'fresh' } as const;
  if (endpoint === 'quotes') {
    return { items: [{ ...quote, ...status, security_code: code, name, volume: '100', gaps: [] } satisfies QuoteItem] };
  }
  const row = {
    ...status, security_code: code, name, quote, security_type: 'stock', in_watchlist: true, focus: true,
    holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
  } satisfies TerminalRow;
  const shared = {
    ...status, account_id: null, server_time: t, trade_date: day, session: 'morning' as const,
    stale_threshold_s: 30, unread_notifications: 0, gaps: [],
  };
  if (endpoint === 'terminal') {
    return { ...shared, account: null, rows: [row], truncated: false } satisfies TerminalResponse;
  }
  const empty = { items: [], more: false };
  return {
    ...shared, focus: { items: [row], more: false },
    market: { regime: null, regime_position_range: null, data_status: 'unavailable' },
    daily_report: { date: day, status: 'not_yet' },
    reconciliation: { status: 'not_imported', as_of: null, diff_count: 0, important_count: 0 },
    pending_plan_drafts: empty, released_reasons: empty, risk_flags: empty, invalidations_today: empty,
    alerts: empty, plan_triggers: empty, data_gaps: empty, evidence: [],
  } satisfies TodayResponse;
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(observedAt) });
  server.use(
    http.get(`/api/v1/securities/${code}`, () => HttpResponse.json({
      ...securityProfile(SECURITY_CODES[0])!, security_code: code, name,
    })),
    http.get(`/api/v1/securities/${code}/bars`, ({ request }) => {
      const intraday = new URL(request.url).searchParams.get('freq') === '1m';
      return HttpResponse.json({
        security_code: code, name, freq: intraday ? '1m' : 'd', adjust: intraday ? 'none' : 'qfq',
        adjust_as_of: null, pre_close: null, next_before: null, items: [],
        data_status: 'unavailable', data_as_of: null, gaps: [],
      } satisfies BarsResponse);
    }),
    http.get('/api/v1/horizon-assessments', () => new HttpResponse(null, { status: 404 })),
  );
});

it.each([
  { page: '终端', endpoint: 'terminal', path: '/terminal', key: qk.terminal('all'), area: 'watch-table' },
  { page: '今日', endpoint: 'today', path: '/today', key: qk.today, area: 'today-focus' },
  { page: '个股', endpoint: 'quotes', path: `/stocks/${code}`, key: mk.quote(code), area: 'stock-head' },
] as const)('$page 在 B 替换实体后收到 A 的 304，保留 B 的展示数据与成功态', async ({ endpoint, path, key, area }) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } });
  const conditionalHeaders: (string | null)[] = [];
  let finishA!: () => void;
  const delayedA = new Promise<void>(resolve => { finishA = resolve; });
  server.use(http.get(`/api/v1/${endpoint}`, async ({ request }) => {
    conditionalHeaders.push(request.headers.get('If-None-Match'));
    if (conditionalHeaders.length === 1) return HttpResponse.json(body(endpoint, oldAt, '10.10'), { headers: { ETag: oldTag } });
    if (conditionalHeaders.length === 2) {
      await delayedA;
      return new HttpResponse(null, { status: 304, headers: {
        ETag: oldTag, Date: new Date(observedAt).toUTCString(), 'X-Terminal-Session-Checked-At': observedAt,
      } });
    }
    return HttpResponse.json(body(endpoint, newAt, '11.20'), { headers: { ETag: newTag } });
  }));

  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/terminal" element={<TerminalPage />} />
        <Route path="/today" element={<TodayPage />} />
        <Route path="/stocks/:code" element={<StockPage />} />
      </Routes>
    </MemoryRouter>
  </QueryClientProvider>);
  const prices = within(await screen.findByTestId(area));
  expect(await prices.findByText('10.10')).toBeInTheDocument();

  const query = client.getQueryCache().find({ queryKey: key, exact: true });
  const read = query?.options.queryFn;
  if (typeof read !== 'function') throw new Error('找不到页面查询函数');
  let pendingA!: Promise<void>;
  act(() => { pendingA = client.refetchQueries({ queryKey: key, exact: true }); });
  try {
    await waitFor(() => expect(conditionalHeaders).toEqual([null, oldTag]));
    // 同键 refetch 会合并或取消在途请求。让 B 独立运行同一个生产 queryFn，再经原结构共享提交到页面。
    await actOnQueryUpdate(async () => {
      const result = await read({ client, queryKey: key, signal: new AbortController().signal, meta: query?.meta });
      client.setQueryData(key, result);
    });
    expect(conditionalHeaders).toEqual([null, oldTag, oldTag]);
    expect(await prices.findByText('11.20')).toBeInTheDocument();
    const displayed = client.getQueryData(key);
    const snapshot = endpoint === 'quotes' ? undefined : client.getQueryData<Aggregate>(key);
    const source = snapshot && aggregateSource(client, key, snapshot);
    if (endpoint !== 'quotes') expect(source?.snapshot.server_time).toBe(newAt);

    finishA();
    await actOnQueryUpdate(() => pendingA);

    expect({
      alerts: screen.queryAllByRole('alert').map(alert => alert.textContent),
      warnings: screen.queryAllByText(/刷新失败|待核/).map(warning => warning.textContent),
      status: query?.state.status,
      error: query?.state.error,
    }).toEqual({ alerts: [], warnings: [], status: 'success', error: null });
    expect(prices.getByText('11.20')).toBeInTheDocument();
    expect(prices.queryByText('10.10')).not.toBeInTheDocument();
    expect(client.getQueryData(key)).toBe(displayed);
    expect(quoteFreshnessAt(client).now).toBeUndefined();
    if (snapshot) expect(aggregateSource(client, key, snapshot)).toBe(source);
  } finally {
    finishA();
    await pendingA;
  }
});
