import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { readMin1Bars, USE_MIN1_API } from '../../api/min1Bars';
import type { BarsResponse, TerminalRow } from '../../api/types';
import { bjToChartTime, fmtTime } from '../../lib/format';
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
    <div data-testid="intraday">
      {bars.map((bar) => <time key={bar.t}>{fmtTime(bar.t)}</time>)}
      <span>昨收 {preClose}</span>
      <span>时间轴 {allMinutes.length} 根</span>
    </div>
  ),
}));

const code = '999993.SH';
const emptyCode = '999994.SH';
const date = '2026-12-01';
const barsPath = '/api/v1/securities/:code/bars';

function renderChart(securityCode = code) {
  const row: TerminalRow = {
    security_code: securityCode, name: securityCode === code ? '虚构股票甲' : '虚构股票乙',
    security_type: 'stock', in_watchlist: true, focus: false, quote: null, holding: null, suggestion: null,
    active_reason_count: 0, max_risk_level: null, data_status: 'unavailable', data_as_of: null,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ChartPanel row={row} suggestion={undefined} tradeDate={date} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function expectOnlyState(state: 'loading' | 'error' | 'empty') {
  for (const name of ['loading', 'error', 'empty']) {
    if (name === state) expect(screen.getByTestId(`min1-${name}`)).toBeVisible();
    else expect(screen.queryByTestId(`min1-${name}`)).not.toBeInTheDocument();
  }
  expect(screen.queryByTestId('intraday')).not.toBeInTheDocument();
}

afterEach(() => { source.useApi = undefined; });

it('默认从本地虚构样本读取连续竞价分钟并传给分时图', async () => {
  const onBars = vi.fn(() => new HttpResponse(null, { status: 500 }));
  server.use(http.get(barsPath, onBars));

  expect(USE_MIN1_API).toBe(false);
  const bars = await readMin1Bars(code);
  expect(bars).toMatchObject({ security_code: code, name: '虚构股票甲', freq: '1m', adjust: 'none', adjust_as_of: null });
  expect(bars.items).toHaveLength(3);
  for (const bar of bars.items) {
    expect(bar.t).toMatch(/^2026-12-01T\d{2}:\d{2}:00\+08:00$/);
    expect(minuteEnds()).toContain(bar.t.slice(11, 16));
  }
  expect(bars.items.map(({ is_final }) => is_final)).toEqual([true, true, false]);
  expect(bars.items[2].avg_price).toBe('11.333');

  renderChart();
  const chart = await screen.findByTestId('intraday');
  expect(within(chart).getByText('2026-12-01 09:31')).toBeVisible();
  expect(within(chart).getByText('昨收 9.90')).toBeVisible();
  expect(within(chart).getByText('时间轴 240 根')).toBeVisible();
  expect(onBars).not.toHaveBeenCalled();
});

it('成功返回空数组时展示缺口原因与消息', async () => {
  renderChart(emptyCode);
  const empty = await screen.findByTestId('min1-empty');
  expect(empty).toHaveTextContent('暂无分时数据');
  expect(empty).toHaveTextContent('尚未发布（虚构分时数据尚未发布）');
  expectOnlyState('empty');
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

it.each(['2026-12-01T10:31:00+08:00', '2026-12-01T02:31:00Z'])(
  '真实接口使用 1m 查询参数并以北京时间显示 %s',
  async (timestamp) => {
    const sample = await readMin1Bars(code);
    const urls: URL[] = [];
    server.use(http.get(barsPath, ({ request }) => {
      urls.push(new URL(request.url));
      return HttpResponse.json({
        ...sample, data_as_of: timestamp, items: [{ ...sample.items[0], t: timestamp, avg_price: null }],
      });
    }));

    const result = await readMin1Bars(code, undefined, true);
    expect(urls).toHaveLength(1);
    expect(urls[0].pathname).toBe(`/api/v1/securities/${code}/bars`);
    expect(Object.fromEntries(urls[0].searchParams)).toEqual({ freq: '1m', adjust: 'none', limit: '240' });
    expect(result.items[0]).toMatchObject({ t: '2026-12-01T10:31:00+08:00', avg_price: null, volume: '100', amount: '1000' });
    expect(bjToChartTime(result.items[0].t)).toBe(Date.parse('2026-12-01T10:31:00Z') / 1000);
    expect(fmtTime(result.items[0].t)).toBe('2026-12-01 10:31');
    expect(fmtTime(result.data_as_of)).toBe('2026-12-01 10:31');
  },
);

it.each([
  ['close', ''], ['volume', 100], ['t', '2026-12-01T10:31:00'],
  ['t', '2026-12-01T24:00:00+08:00'], ['is_final', undefined],
])('真实接口的 %s 无效时拒绝响应', async (field, value) => {
  const sample = await readMin1Bars(code);
  server.use(http.get(barsPath, () => HttpResponse.json({
    ...sample, items: [{ ...sample.items[0], [field]: value }],
  })));
  await expect(readMin1Bars(code, undefined, true)).rejects.toThrow(`分时响应字段无效：${field}`);
});
