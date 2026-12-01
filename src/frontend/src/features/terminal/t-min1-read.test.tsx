import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { ENUMS } from '../../api/enums';
import { min1PollInterval, readMin1Bars, setMin1Scenario, USE_MIN1_API, type Min1Scenario } from '../../api/min1Bars';
import type { BarsResponse, Gap, TerminalRow } from '../../api/types';
import { fmtClock, fmtTime } from '../../lib/format';
import { minuteEnds } from '../../lib/market';
import { server } from '../../mocks/server';
import { ChartPanel } from './ChartPanel';

const source = vi.hoisted(() => ({ useApi: undefined as boolean | undefined }));
vi.mock('../../api/min1Bars', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/min1Bars')>();
  return { ...original, get USE_MIN1_API() { return source.useApi ?? original.USE_MIN1_API; } };
});
vi.mock('../../api/marketQueries', () => ({ useBarsWindow: () => ({}) }));
vi.mock('../../api/queries', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/queries')>(),
  useCandidateSignals: () => ({}),
  useSecuritySignals: () => ({}),
}));
vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => null }));
vi.mock('../../components/charts/IntradayChart', () => ({
  IntradayChart: ({ bars, preClose, allMinutes }: {
    bars: BarsResponse['items']; preClose: string | null; allMinutes: string[];
  }) => (
    <div data-testid="intraday" data-pre-close={JSON.stringify(preClose)} data-first-minute={allMinutes[0]}>
      {bars.map((bar) => <time key={bar.t}>{fmtTime(bar.t)}</time>)}
      <span>时间轴 {allMinutes.length} 根</span>
    </div>
  ),
}));

const code = '999993.SH';
const nonFixtureCode = '999995.SH';
const date = '2041-05-07';
const barsPath = '/api/v1/securities/:code/bars';

function renderChart(securityCode = code, tradeDate = date, session = 'morning') {
  const row: TerminalRow = {
    security_code: securityCode, name: '虚构股票', security_type: 'stock',
    in_watchlist: true, focus: false, holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
    data_status: 'fresh', data_as_of: `${date}T10:31:00+08:00`,
    quote: { price: '10.04', change_pct: '1.41', amount: '1500', t: `${date}T10:31:00+08:00` },
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ChartPanel row={row} suggestion={undefined} tradeDate={tradeDate} session={session} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

function expectOnlyState(state: 'loading' | 'error' | 'empty') {
  for (const name of ['loading', 'error', 'empty']) {
    if (name === state) expect(screen.getByTestId(`min1-${name}`)).toBeVisible();
    else expect(screen.queryByTestId(`min1-${name}`)).not.toBeInTheDocument();
  }
  expect(screen.queryByTestId('intraday')).not.toBeInTheDocument();
}

afterEach(() => {
  source.useApi = undefined;
  setMin1Scenario();
  vi.unstubAllEnvs();
});

describe('F1 可切换分时 mock', () => {
  it('同一读取入口可切换 E1–E9 并返回契约状态和缺口', async () => {
    const key = `bars.${code}.1m`;
    const scenarios: { scenario: Min1Scenario; count: number; status: BarsResponse['data_status']; gap?: Partial<Gap> }[] = [
      { scenario: 'E1', count: 0, status: 'unavailable', gap: { key, reason: 'data_licence_unavailable' } },
      { scenario: 'E2', count: 0, status: 'unavailable', gap: { key, reason: 'no_source', message: '非交易日，无分钟线' } },
      { scenario: 'E3', count: 0, status: 'unavailable', gap: { key, reason: 'not_yet_published', message: '今日尚未开盘' } },
      { scenario: 'E4', count: 0, status: 'unavailable', gap: { key: `${key}.${date}`, reason: 'suspended' } },
      { scenario: 'E5', count: 61, status: 'stale' },
      { scenario: 'E6', count: 0, status: 'unavailable', gap: { key, reason: 'no_source', message: '分钟线尚未采集' } },
      { scenario: 'E7', count: 56, status: 'partial', gap: { key: `${key}.${date}T09:41/09:45`, reason: 'no_source', message: '缺 5 分钟' } },
      { scenario: 'E8', count: 61, status: 'stale' },
      { scenario: 'E9', count: 61, status: 'fresh' },
    ];
    for (const { scenario, count, status, gap } of scenarios) {
      setMin1Scenario(scenario);
      const result = await readMin1Bars(code);
      expect(result.items, scenario).toHaveLength(count);
      expect(result.data_status, scenario).toBe(status);
      expect(result.data_as_of, scenario).toBe(count > 0 ? `${date}T10:31:00+08:00` : null);
      if (gap) expect(result.gaps[0], scenario).toMatchObject(gap);
      else expect(result.gaps, scenario).toEqual([]);
      if (scenario === 'E5') {
        expect(result.items[1].avg_price).not.toBeNull();
        expect(result.items[2].volume).toBeNull();
        expect(result.items.slice(2).every(({ avg_price }) => avg_price === null)).toBe(true);
      }
      if (scenario === 'E7') {
        expect(result.pre_close).toBeNull();
        expect(result.gaps[1]).toMatchObject({ key: `${key}.pre_close`, reason: 'no_source' });
        expect(result.items.map(({ t }) => t.slice(11, 16))).toEqual(minuteEnds().slice(0, 61).filter((_, i) => i < 10 || i > 14));
        expect(result.items.slice(0, 10).every(({ avg_price }) => avg_price !== null)).toBe(true);
        expect(result.items.slice(10).every(({ avg_price }) => avg_price === null)).toBe(true);
      }
      if (scenario === 'E9') {
        expect(result.items.slice(0, -1).every(({ is_final }) => is_final)).toBe(true);
        expect(result.items.at(-1)?.is_final).toBe(false);
        expect(result.items[2].avg_price).toBe('10.013');
      }
    }
  });

  it('默认本地读取不发 bars 请求，盘前按响应交易日绘图', async () => {
    const onBars = vi.fn(() => new HttpResponse(null, { status: 500 }));
    server.use(http.get(barsPath, onBars));
    expect(USE_MIN1_API).toBe(false);

    renderChart(code, '2041-05-08', 'pre_open');
    const chart = await screen.findByTestId('intraday');
    expect(chart).toHaveAttribute('data-first-minute', `${date}T09:31:00+08:00`);
    expect(within(chart).getByText(`${date} 09:31`)).toBeVisible();
    expect(within(chart).getByText('时间轴 240 根')).toBeVisible();
    expect(onBars).not.toHaveBeenCalled();
  });

  it.each(['999994.SH', nonFixtureCode])('默认未切换时 %s 显示未采集且不画图', async (securityCode) => {
    const bars = await readMin1Bars(securityCode);
    expect(bars.data_status).toBe('unavailable');
    expect(bars.items).toHaveLength(0);

    renderChart(securityCode);
    expect(within(await screen.findByTestId('min1-empty')).getByText('未采集', { exact: true })).toBeVisible();
    expectOnlyState('empty');
  });
});

it('生产模式下真实路径的证券不走 mock，显示未采集且不画图', async () => {
  vi.stubEnv('MODE', 'production');
  vi.stubEnv('DEV', false);
  vi.stubEnv('VITE_USE_MOCK', 'true');
  vi.resetModules();
  const production = await vi.importActual<typeof import('../../api/min1Bars')>('../../api/min1Bars');
  expect(production.USE_MIN1_API).toBe(true);
  source.useApi = production.USE_MIN1_API;

  const onBars = vi.fn(() => HttpResponse.json({
    security_code: nonFixtureCode, name: '虚构股票', freq: '1m', adjust: 'none',
    pre_close: null, items: [], next_before: null, adjust_as_of: null,
    data_status: 'unavailable', data_as_of: null,
    gaps: [{ key: `bars.${nonFixtureCode}.1m`, reason: 'no_source', message: '行情读取源尚未接入' }],
  }));
  server.use(http.get(barsPath, onBars));

  const client = renderChart(nonFixtureCode);
  expect(within(await screen.findByTestId('min1-empty')).getByText('未采集', { exact: true })).toBeVisible();
  expectOnlyState('empty');
  expect(onBars).toHaveBeenCalledOnce();
  const results = client.getQueriesData<BarsResponse>({ queryKey: ['terminal-min1-bars'] }).map(([, bars]) => bars);
  expect(results).toMatchObject([{ data_status: 'unavailable', items: [] }]);
  expect(within(screen.getByTestId('quote-head')).getByText('(+1.41%)')).toBeVisible();
});

it('价头涨跌不用分钟线或 mock 的前收', async () => {
  setMin1Scenario('E9');
  renderChart();
  const chart = await screen.findByTestId('intraday');
  expect(chart).toHaveAttribute('data-pre-close', '"9.90"');
  const head = within(screen.getByTestId('quote-head'));
  expect(head.getByText('(+1.41%)')).toBeVisible();
  expect(head.queryByText(/\+0\.14/)).not.toBeInTheDocument();
});

it('F4 顶层昨收为空时原样传给图表，涨跌幅显示占位', async () => {
  setMin1Scenario('E7');
  renderChart();
  const chart = await screen.findByTestId('intraday');
  expect(chart).toHaveAttribute('data-pre-close', 'null');
  const head = within(screen.getByTestId('quote-head'));
  expect(head.getByText('—')).toBeVisible();
  expect(head.queryByText(/1\.41%/)).not.toBeInTheDocument();
});

it('F10 readMin1Bars 的 E9 输出符合 1m 分时契约', async () => {
  setMin1Scenario('E9');
  const result = await readMin1Bars(code);
  expect(result).toMatchObject({ freq: '1m', adjust: 'none', adjust_as_of: null });
  expect(result.items.map(({ t, pre_close }) => ({ t, pre_close }))).toEqual(
    minuteEnds().slice(0, 61).map((clock) => ({ t: `${date}T${clock}:00+08:00`, pre_close: null })),
  );
});

const emptyScenarios: [Min1Scenario, string][] = [
  ['E1', '无授权'], ['E2', '非交易日'], ['E3', '未开盘'], ['E4', '停牌'], ['E6', '未采集'],
];
it.each(emptyScenarios)('F6 %s 空响应显示%s且不画图', async (scenario, text) => {
  setMin1Scenario(scenario);
  renderChart('999994.SH');
  expect(within(await screen.findByTestId('min1-empty')).getByText(text, { exact: true })).toBeVisible();
  expectOnlyState('empty');
});

it('F6 显式采集失败的空响应显示采集异常', async () => {
  setMin1Scenario('E6');
  const empty = await readMin1Bars(code);
  source.useApi = true;
  server.use(http.get(barsPath, () => HttpResponse.json({
    ...empty, gaps: [{ key: `bars.${code}.1m`, reason: 'upstream_error', message: '虚构采集记录：本次运行失败' }],
  })));
  renderChart();
  expect(within(await screen.findByTestId('min1-empty')).getByText('采集异常', { exact: true })).toBeVisible();
  expectOnlyState('empty');
});

it.each([
  { scenario: 'E7', status: 'partial', label: '部分缺失' },
  { scenario: 'E8', status: 'stale', label: '已过期' },
] as const)('F7 $scenario 显示 $status 角标和北京时间', async ({ scenario, status, label }) => {
  setMin1Scenario(scenario);
  renderChart();
  const tag = await screen.findByTestId('min1-status');
  expect(tag).toBeVisible();
  expect(tag).toHaveAttribute('data-status', status);
  expect(tag).toHaveTextContent(label);
  expect(screen.getByTestId('min1-as-of')).toHaveTextContent(/^10:31$/);
});

it.each(ENUMS.market_session)('F8 %s 仅 HTTP 模式的指定盘中时段轮询', (session) => {
  const active = ['morning', 'afternoon', 'closing_auction'];
  expect(min1PollInterval(session, true)).toBe(active.includes(session) ? 60_000 : false);
  expect(min1PollInterval(session, false)).toBe(false);
  expect(min1PollInterval(undefined, true)).toBe(false);
});

it('真实接口路径在响应前显示加载，收到 HTTP 503 后显示失败', async () => {
  source.useApi = true;
  let finish = () => {};
  const wait = new Promise<void>((resolve) => { finish = resolve; });
  server.use(http.get(barsPath, async () => {
    await wait;
    return new HttpResponse(null, { status: 503 });
  }));

  renderChart();
  try {
    expectOnlyState('loading');
    expect(screen.getByTestId('min1-loading')).toHaveTextContent('分时加载中');
  } finally {
    finish();
  }
  expect(await screen.findByTestId('min1-error')).toHaveTextContent('分时加载失败');
  expectOnlyState('error');
});

it.each([`${date}T10:31:00+08:00`, `${date}T02:31:00Z`])(
  'F7 真实接口用 1m 参数读取，%s 显示为北京 10:31',
  async (timestamp) => {
    const sample = await readMin1Bars(code);
    const urls: URL[] = [];
    server.use(http.get(barsPath, ({ request }) => {
      urls.push(new URL(request.url));
      const first = { ...sample.items[0], volume: null, pre_close: '9.90', avg_price: null };
      const second = { ...sample.items.at(-1), t: timestamp, amount: null, avg_price: null };
      return HttpResponse.json({ ...sample, data_as_of: timestamp, items: [second, first] });
    }));

    const result = await readMin1Bars(code, undefined, true);
    expect(urls).toHaveLength(1);
    expect(urls[0].pathname).toBe(`/api/v1/securities/${code}/bars`);
    expect(Object.fromEntries(urls[0].searchParams)).toEqual({ freq: '1m', adjust: 'none', limit: '240' });
    expect(result.items).toMatchObject([
      { t: `${date}T09:31:00+08:00`, pre_close: null, volume: null, avg_price: null },
      { t: `${date}T10:31:00+08:00`, pre_close: null, amount: null, avg_price: null, is_final: false },
    ]);
    expect(result.data_as_of).toBe(result.items[1].t);
    expect(fmtClock(timestamp).text).toBe('10:31');
    expect(fmtClock(result.data_as_of).text).toBe('10:31');
  },
);

it.each([
  ['close', ''], ['volume', 100], ['t', `${date}T10:31:00`], ['t', `${date}T10:31:01+08:00`],
  ['t', `${date}T24:00:00+08:00`], ['is_final', undefined],
])('真实接口的 %s 无效时拒绝响应', async (field, value) => {
  const sample = await readMin1Bars(code);
  server.use(http.get(barsPath, () => HttpResponse.json({
    ...sample, items: [{ ...sample.items[0], [field]: value }],
  })));
  await expect(readMin1Bars(code, undefined, true)).rejects.toThrow(`分时响应字段无效：${field}`);
});
