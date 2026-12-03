import type { ReactNode } from 'react';
import { QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { USE_MIN1_API } from '../api/min1Bars';
import type { Bar, BarsResponse, TerminalRow } from '../api/types';
import { makeQueryClient } from '../app/queryClient';
import { buildIntradaySeries } from '../components/charts/intradaySeries';
import type { IntradayUnitStatus } from '../components/charts/intradayUnitStatus';
import { ChartPanel } from '../features/terminal/ChartPanel';
import { dayMinutes } from '../lib/market';
import { server } from '../mocks/server';
import { PriceChartPanel } from './stock/PriceChartPanel';

const source = vi.hoisted(() => ({ useApi: true }));
vi.mock('../api/min1Bars', async (importOriginal) => {
  const original = await importOriginal<typeof import('../api/min1Bars')>();
  return { ...original, get USE_MIN1_API() { return source.useApi; } };
});
vi.mock('../components/charts/KlineChart', () => ({ KlineChart: () => <div /> }));
vi.mock('../components/charts/IntradayChart', () => ({
  IntradayChart: ({ bars, preClose, allMinutes, unitStatus, empty }: {
    bars: Bar[]; preClose: string | null; allMinutes: string[]; unitStatus: IntradayUnitStatus; empty: ReactNode;
  }) => {
    if (!bars.length) return <div data-testid="chart-empty">{empty}</div>;
    const series = buildIntradaySeries(bars, preClose, allMinutes, unitStatus);
    const values = (points: { time: number; value?: number }[]) =>
      points.flatMap(({ value }) => value === undefined ? [] : [value]).join(',');
    return <div data-testid="intraday" data-first-minute={allMinutes[0]} data-prices={values(series.price)} data-volumes={values(series.volume)} data-averages={values(series.average)} />;
  },
}));

const code = '999993.SH';
const tradeDate = '2042-03-18';
const shareHeaders = { 'X-Volume-Unit': 'share' };
const terminalMinuteKey = (date = '') => ['terminal-min1-bars', code, USE_MIN1_API, date];
const latest: Bar = {
  t: `${tradeDate}T09:34:00+08:00`, open: '12.4', high: '12.6', low: '12.4', close: '12.5',
  pre_close: null, volume: '12345', amount: '154312.5', avg_price: null, is_final: false,
};
const earlier: Bar = { ...latest, t: `${tradeDate}T09:31:00+08:00`, close: '12.42', is_final: true };
const unitGap = { key: `bars.${code}.1m.${tradeDate}.unit`, reason: 'no_source', message: '单位待核' };
const response = {
  security_code: code, name: '合成分时证券', adjust: 'none', pre_close: null, next_before: null,
  adjust_as_of: null, items: [], data_status: 'unavailable', data_as_of: null, gaps: [],
};
const row: TerminalRow = {
  security_code: code, name: response.name, in_watchlist: true, focus: false, security_type: 'stock',
  quote: null, holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
  data_status: 'unavailable', data_as_of: null,
};

function serveMinute(minute: (securityCode: string) => Response, securityCodes = [code]) {
  server.use(
    ...securityCodes.map((securityCode) => http.get(`/api/v1/securities/${securityCode}/bars`, ({ request }) => {
      const freq = new URL(request.url).searchParams.get('freq');
      return freq === '1m' ? minute(securityCode) : HttpResponse.json({ ...response, security_code: securityCode, freq, adjust: 'qfq' });
    })),
    http.get('/api/v1/candidate-signals', () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get('/api/v1/signals', () => HttpResponse.json({ items: [], next_cursor: null })),
  );
}

function renderPanel(panel: ReactNode) {
  const client = makeQueryClient(true);
  const view = render(panel, {
    wrapper: ({ children }) => <QueryClientProvider client={client}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider>,
  });
  return { ...view, client };
}

function openMinute() {
  renderPanel(<PriceChartPanel code={code} />);
  fireEvent.click(within(screen.getByTestId('price-chart')).getByText('分时'));
}

function emptyMinute(reason?: string, message = '') {
  return HttpResponse.json({
    ...response,
    freq: '1m',
    gaps: reason ? [{ key: `bars.${code}.1m`, reason, message }] : [],
  });
}

it('分时标题按 t 取交易日、末价和北京时间，量额原值带单位', async () => {
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', items: [latest, earlier], data_status: 'partial', data_as_of: latest.t,
    gaps: [{ key: `bars.${code}.1m`, reason: 'no_source', message: '缺 2 分钟' }],
  }, { headers: shareHeaders }));
  openMinute();
  expect(await screen.findByTestId('intraday-trade-date')).toHaveTextContent(tradeDate);
  expect(screen.getByTestId('intraday-last-close')).toHaveTextContent(/^12\.50$/);
  const time = screen.getByTestId('intraday-last-time');
  expect(time).toHaveTextContent(/^09:34$/);
  expect(time).toHaveAttribute('title', `${tradeDate} 09:34`);
  expect(screen.getByTestId('intraday-last-volume')).toHaveTextContent(/^12345$/);
  expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent(/^股$/);
  const amount = screen.getByTestId('intraday-last-amount');
  expect(amount).toHaveTextContent(/^154312\.5$/);
  expect(amount.parentElement).toHaveTextContent('成交额 154312.5 元');
  expect(screen.queryByTestId('chart-empty')).not.toBeInTheDocument();
});

it('分时响应带 X-Volume-Unit: share 时只显示股', async () => {
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', items: [{ ...latest, avg_price: '12.5001' }], data_status: 'fresh', data_as_of: latest.t,
  }, { headers: { 'X-Volume-Unit': 'share' } }));
  openMinute();
  expect(await screen.findByTestId('intraday-volume-unit')).toHaveTextContent(/^股$/);
  expect(screen.getByTestId('intraday-last-volume')).toHaveTextContent(/^12345$/);
  expect(screen.getByTestId('intraday-last-avg')).toHaveTextContent(/^12\.5001$/);
});

it.each(['unknown', 'ShArE', 'SHARE', 'Share', '  ShArE  '])('个股分时响应头 %j 显示单位待核', async (unitHeader) => {
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', items: [{ ...latest, avg_price: '12.5001' }], data_status: 'fresh', data_as_of: latest.t,
  }, { headers: { 'X-Volume-Unit': unitHeader } }));
  openMinute();
  expect(await screen.findByTestId('intraday-volume-unit')).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId('intraday-last-volume')).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId('intraday-last-avg')).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-volumes', '');
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-averages', '');
});

it.each([
  { scenario: '无头', unitHeader: null },
  { scenario: '空头', unitHeader: '' },
  { scenario: 'unknown', unitHeader: 'unknown' },
])('终端分时 $scenario 显示单位待核，304 按当次单位头展示并复用量额', async ({ unitHeader }) => {
  const key = terminalMinuteKey();
  const etag = 'W/"test-minute-bars"';
  const headers = new Headers({ ETag: etag });
  if (unitHeader !== null) headers.set('X-Volume-Unit', unitHeader);
  const bar = { ...latest, avg_price: '12.5001' };
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', items: [bar], data_status: 'fresh', data_as_of: latest.t,
  }, { headers }));
  const { client } = renderPanel(<ChartPanel row={row} suggestion={undefined} />);
  expect(await screen.findByTestId('intraday-volume-unit')).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId('intraday-last-volume')).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId('intraday-last-avg')).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-prices', '12.5');
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-volumes', '');
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-averages', '');
  expect(client.getQueryData(key)).toMatchObject({ volumeUnit: '单位待核' });

  serveMinute(() => new HttpResponse(null, { status: 304, headers: { ETag: etag, 'X-Volume-Unit': '  share  ' } }));
  await act(() => client.invalidateQueries({ queryKey: key }));

  expect(client.getQueryData(key)).toMatchObject({ volumeUnit: '股', items: [bar] });
  await waitFor(() => expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent(/^股$/));
  expect(screen.getByTestId('intraday-last-volume')).toHaveTextContent(/^12345$/);
  expect(screen.getByTestId('intraday-last-avg')).toHaveTextContent(/^12\.5001$/);
  expect(screen.getByTestId('intraday-last-amount')).toHaveTextContent(/^154312\.5$/);
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-volumes', '12345');
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-averages', '12.5001');

  serveMinute(() => new HttpResponse(null, { status: 304, headers: { ETag: etag, 'X-Volume-Unit': 'ShArE' } }));
  await act(() => client.invalidateQueries({ queryKey: key }));

  expect(client.getQueryData(key)).toMatchObject({ volumeUnit: '单位待核', items: [bar] });
  await waitFor(() => expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent(/^单位待核$/));
  expect(screen.getByTestId('intraday-last-volume')).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId('intraday-last-avg')).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId('intraday-last-amount')).toHaveTextContent(/^154312\.5$/);
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-volumes', '');
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-averages', '');
});

it('终端 share 命中单位缺口时保留价格，量和均价显示单位待核', async () => {
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', items: [earlier, { ...latest, volume: null, amount: null }],
    data_status: 'partial', data_as_of: latest.t, gaps: [unitGap],
  }, { headers: shareHeaders }));
  renderPanel(<ChartPanel row={row} suggestion={undefined} tradeDate="2042-03-19" />);
  expect(await screen.findByTestId('intraday-trade-date')).toHaveTextContent(tradeDate);
  expect(screen.getByTestId('intraday-last-close')).toHaveTextContent(/^12\.50$/);
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-first-minute', earlier.t);
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-prices', '12.42,12.5');
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-volumes', '');
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-averages', '');
  expect(screen.getByTestId('intraday-last-volume')).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId('intraday-last-avg')).toHaveTextContent(/^单位待核$/);
  const amount = screen.getByTestId('intraday-last-amount');
  expect(amount).toHaveTextContent(/^—$/);
  expect(amount.parentElement).toHaveTextContent('成交额 — 元');
  expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent(/^单位待核$/);
});

it('分时空白成交额显示破折号，share 的零量和零额均显示 0', async () => {
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', items: [{ ...latest, volume: '  ', amount: '' }],
    data_status: 'fresh', data_as_of: latest.t,
  }));
  const first = renderPanel(<PriceChartPanel code={code} />);
  fireEvent.click(within(screen.getByTestId('price-chart')).getByText('分时'));
  expect(await screen.findByTestId('intraday-last-volume')).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId('intraday-last-amount')).toHaveTextContent(/^—$/);
  expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent(/^单位待核$/);
  first.unmount();

  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', items: [{ ...latest, volume: '0.0000', amount: '0' }],
    data_status: 'fresh', data_as_of: latest.t,
  }, { headers: shareHeaders }));
  openMinute();
  expect(await screen.findByTestId('intraday-last-volume')).toHaveTextContent(/^0$/);
  expect(screen.getByTestId('intraday-last-avg')).toHaveTextContent(/^—$/);
  expect(screen.getByTestId('intraday-last-amount')).toHaveTextContent(/^0$/);
  expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent(/^股$/);
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-volumes', '0');
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-averages', '');
  expect(screen.queryByText('单位待核')).not.toBeInTheDocument();
});

it('终端 share 跨日按最新零量日显示读数，待核日仅绘制价格', async () => {
  const nextDate = '2042-03-19';
  const zero = { ...earlier, t: `${nextDate}T09:31:00+08:00`, volume: '0.0000', amount: '0' };
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', items: [zero, { ...latest, volume: null }],
    data_status: 'partial', data_as_of: zero.t, gaps: [unitGap],
  }, { headers: shareHeaders }));
  renderPanel(<ChartPanel row={row} suggestion={undefined} />);
  expect(await screen.findByTestId('intraday-trade-date')).toHaveTextContent(nextDate);
  expect(screen.getByTestId('intraday-last-close')).toHaveTextContent(/^12\.42$/);
  expect(screen.getByTestId('intraday-last-volume')).toHaveTextContent(/^0$/);
  expect(screen.getByTestId('intraday-last-avg')).toHaveTextContent(/^—$/);
  expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent(/^股$/);
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-prices', '12.5,12.42');
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-volumes', '0');
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-averages', '');
});

it.each([
  ['E1 无授权', 'data_licence_unavailable', '', '无授权'],
  ['E2 非交易日', 'no_source', '非交易日，无分钟线', '非交易日'],
  ['E3 未开盘', 'not_yet_published', '今日尚未开盘', '未开盘'],
  ['E4 停牌', 'suspended', '', '停牌'],
  ['E5 未采集', 'no_source', '暂无可见行', '未采集'],
  ['采集异常', 'upstream_error', '', '采集异常'],
  ['未知原因', 'unknown_reason', '', '未采集'],
  ['无 gap', undefined, '', '未采集'],
])('PriceChartPanel 切分时空态 · %s', async (_name, reason, message, title) => {
  serveMinute(() => emptyMinute(reason, message));
  openMinute();
  const empty = await screen.findByTestId('chart-empty');
  expect(empty.firstElementChild?.firstElementChild).toHaveTextContent(new RegExp(`^${title}$`));
  expect(empty).not.toHaveTextContent('无分时数据（停牌或尚未开盘）');
  expect(screen.queryByTestId('intraday-last-close')).not.toBeInTheDocument();
});

it('终端 1m 空态显示 E5 未采集', async () => {
  serveMinute(() => emptyMinute('no_source', '暂无可见行'));
  renderPanel(<ChartPanel row={row} suggestion={undefined} />);
  expect(within(await screen.findByTestId('min1-empty')).getByText('未采集', { exact: true })).toBeVisible();
  expect(screen.queryByTestId('intraday-last-close')).not.toBeInTheDocument();
});

it('分时 HTTP 404 进入 ErrorBox', async () => {
  serveMinute(() => HttpResponse.json({ error: { code: 'NOT_FOUND', message: '证券不存在' } }, { status: 404 }));
  openMinute();
  expect(await screen.findByRole('alert')).toHaveAttribute('data-code', 'NOT_FOUND');
  expect(screen.queryByText('未采集')).not.toBeInTheDocument();
});

const closedAt = `${tradeDate}T15:00:00+08:00`;
const closed = { tradeDate, serverTime: `${tradeDate}T15:20:00+08:00`, session: 'closed' };

function closedMinute(securityCode: string, lastClose: string): BarsResponse {
  return {
    ...response, security_code: securityCode, freq: '1m', adjust: 'none', pre_close: '12.10',
    items: dayMinutes(tradeDate).map((t) => t === closedAt
      ? { ...earlier, t, open: lastClose, high: lastClose, low: lastClose, close: lastClose }
      : { ...earlier, t }),
    data_status: 'fresh', data_as_of: closedAt,
  };
}

function notFoundMinute() {
  return HttpResponse.json({ error: { code: 'NOT_FOUND', message: '证券不存在' } }, { status: 404 });
}

function expectNoMinuteChart() {
  expect(screen.queryByTestId('intraday')).not.toBeInTheDocument();
  expect(screen.queryByTestId('intraday-last-close')).not.toBeInTheDocument();
  expect(screen.queryByTestId('intraday-trade-date')).not.toBeInTheDocument();
}

it('终端 ChartPanel 分时 HTTP 404 只显示加载失败', async () => {
  serveMinute(notFoundMinute);
  const { client } = renderPanel(<ChartPanel row={row} suggestion={undefined} />);
  expect(await screen.findByTestId('min1-error')).toHaveTextContent(/^分时加载失败$/);
  const query = client.getQueryState(terminalMinuteKey());
  expect(query?.error).toMatchObject({ status: 404, code: 'NOT_FOUND' });
  expect(query?.data).toBeUndefined();
  expectNoMinuteChart();
  expect(screen.queryByTestId('min1-empty')).not.toBeInTheDocument();
  expect(screen.queryByTestId('chart-gap-note')).not.toBeInTheDocument();
  expect(screen.queryByText(/未采集|无授权|未开盘|停牌/)).not.toBeInTheDocument();
});

it('终端 ChartPanel 分时重新请求 HTTP 404 时隐藏已缓存的图', async () => {
  serveMinute(() => HttpResponse.json(closedMinute(code, '12.50'), { headers: shareHeaders }));
  const { client } = renderPanel(<ChartPanel row={row} suggestion={undefined} {...closed} />);
  expect(await screen.findByTestId('intraday')).toBeInTheDocument();

  serveMinute(notFoundMinute);
  await act(() => client.invalidateQueries({ queryKey: terminalMinuteKey(tradeDate) }));

  expect(await screen.findByTestId('min1-error')).toHaveTextContent(/^分时加载失败$/);
  expectNoMinuteChart();
});

it('终端正常收盘显示交易日、末价、北京时间与量单位', async () => {
  serveMinute(() => HttpResponse.json(closedMinute(code, '12.50'), { headers: shareHeaders }));
  renderPanel(<ChartPanel row={row} suggestion={undefined} {...closed} />);
  expect(await screen.findByTestId('intraday-trade-date')).toHaveTextContent(tradeDate);
  expect(screen.getByTestId('intraday-last-close')).toHaveTextContent(/^12\.50$/);
  const time = screen.getByTestId('intraday-last-time');
  expect(time).toHaveTextContent(/^15:00$/);
  expect(time).toHaveAttribute('title', `${tradeDate} 15:00`);
  expect(time.parentElement).toHaveTextContent('北京时间 15:00');
  expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent(/^股$/);
  expect(screen.getByTestId('intraday')).toBeInTheDocument();
  expect(screen.queryByTestId('min1-status')).not.toBeInTheDocument();
  expect(screen.queryByTestId('min1-empty')).not.toBeInTheDocument();
  expect(screen.queryByText(/停牌|未开盘/)).not.toBeInTheDocument();
});

it('终端切换五只证券时显示同一交易日、各自末价与量单位', async () => {
  const prices = new Map([
    ['999991.SH', '11.51'], ['999992.SH', '12.52'], ['999993.SH', '13.53'],
    ['999994.SH', '14.54'], ['999995.SH', '15.55'],
  ]);
  serveMinute((securityCode) => HttpResponse.json(
    closedMinute(securityCode, prices.get(securityCode)!), { headers: shareHeaders },
  ), [...prices.keys()]);
  const { rerender } = renderPanel(<ChartPanel row={undefined} suggestion={undefined} {...closed} />);

  for (const [securityCode, price] of prices) {
    rerender(<ChartPanel row={{ ...row, security_code: securityCode }} suggestion={undefined} {...closed} />);
    expect(screen.queryByTestId('intraday-last-close')).not.toBeInTheDocument();
    expect(await screen.findByTestId('intraday-trade-date')).toHaveTextContent(tradeDate);
    expect(screen.getByTestId('intraday-last-close').textContent).toBe(price);
    expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent(/^股$/);
  }
});

it('终端真停牌显示停牌和 suspended 证据', async () => {
  const message = '当日整日停牌';
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', gaps: [{ key: `bars.${code}.1m.${tradeDate}`, reason: 'suspended', message }],
  }));
  renderPanel(<ChartPanel row={row} suggestion={undefined} {...closed} />);
  expect(within(await screen.findByTestId('min1-empty')).getByText('停牌', { exact: true })).toBeVisible();
  expect(screen.getByTestId('min1-status')).toHaveTextContent('不可用');
  expect(screen.getByTestId('chart-gap-note')).toBeVisible();
  expect(screen.getByTestId('chart-gap-note')).toHaveTextContent(message);
  expectNoMinuteChart();
});

it('终端无源显示未采集和 no_source 证据', async () => {
  const message = '行情读取源尚未接入';
  serveMinute(() => emptyMinute('no_source', message));
  renderPanel(<ChartPanel row={row} suggestion={undefined} {...closed} />);
  expect(within(await screen.findByTestId('min1-empty')).getByText('未采集', { exact: true })).toBeVisible();
  expect(screen.getByTestId('chart-gap-note')).toBeVisible();
  expect(screen.getByTestId('chart-gap-note')).toHaveTextContent(message);
  expect(screen.queryByText(/停牌|未开盘/)).not.toBeInTheDocument();
  expectNoMinuteChart();
});

it('终端盘中 E7 分时已过期时保留交易日、末价与量单位', async () => {
  const serverTime = `${tradeDate}T09:40:00+08:00`;
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', pre_close: '12.10', data_status: 'stale', data_as_of: latest.t,
    items: dayMinutes(tradeDate).slice(0, 4).map((t) => t === latest.t ? latest : { ...earlier, t }),
  }, { headers: shareHeaders }));
  const freshRow: TerminalRow = {
    ...row, data_status: 'fresh', data_as_of: serverTime,
    quote: { price: '12.63', change_pct: null, amount: null, t: serverTime },
  };
  renderPanel(<ChartPanel row={freshRow} suggestion={undefined} tradeDate={tradeDate} serverTime={serverTime} session="morning" staleThresholdS={30} />);
  expect(await screen.findByTestId('min1-status')).toHaveTextContent('已过期');
  expect(screen.getByTestId('quote-head')).toHaveTextContent('最新');
  expect(screen.getByTestId('intraday-trade-date')).toHaveTextContent(tradeDate);
  expect(screen.getByTestId('intraday-last-close')).toHaveTextContent(/^12\.50$/);
  expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent(/^股$/);
  expect(screen.getByTestId('intraday')).toBeInTheDocument();
  expect(screen.queryByText(/停牌|未开盘/)).not.toBeInTheDocument();
});

it('终端分时 E6 显示部分缺失和缺口说明', async () => {
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', pre_close: '12.10', items: [earlier, latest], data_status: 'partial', data_as_of: latest.t,
    gaps: [{ key: `bars.${code}.1m.${tradeDate}T09:32/09:33`, reason: 'no_source', message: '缺 2 分钟' }],
  }, { headers: shareHeaders }));
  renderPanel(<ChartPanel row={row} suggestion={undefined} tradeDate={tradeDate} serverTime={`${tradeDate}T09:35:00+08:00`} session="morning" />);
  expect(await screen.findByTestId('min1-status')).toHaveTextContent('部分缺失');
  expect(screen.getByTestId('chart-gap-note')).toHaveTextContent('缺 2 分钟');
  expect(screen.getByTestId('intraday')).toBeInTheDocument();
});
