import type { ReactNode } from 'react';
import { QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import type { Bar, TerminalRow } from '../api/types';
import { makeQueryClient } from '../app/queryClient';
import { ChartPanel } from '../features/terminal/ChartPanel';
import { server } from '../mocks/server';
import { PriceChartPanel } from './stock/PriceChartPanel';

vi.mock('../components/charts/KlineChart', () => ({ KlineChart: () => <div /> }));
vi.mock('../components/charts/IntradayChart', () => ({
  IntradayChart: ({ bars, allMinutes, empty }: { bars: Bar[]; allMinutes: string[]; empty: ReactNode }) =>
    bars.length
      ? <div data-testid="intraday" data-first-minute={allMinutes[0]} />
      : <div data-testid="chart-empty">{empty}</div>,
}));

const code = '999993.SH';
const tradeDate = '2042-03-18';
const latest: Bar = {
  t: `${tradeDate}T09:34:00+08:00`, open: '12.4', high: '12.6', low: '12.4', close: '12.5',
  pre_close: null, volume: '12345', amount: '154312.5', avg_price: null, is_final: false,
};
const earlier: Bar = { ...latest, t: `${tradeDate}T09:31:00+08:00`, close: '12.42', is_final: true };
const response = {
  security_code: code, name: '合成分时证券', adjust: 'none', pre_close: null, next_before: null,
  adjust_as_of: null, items: [], data_status: 'unavailable', data_as_of: null, gaps: [],
};
const row: TerminalRow = {
  security_code: code, name: response.name, in_watchlist: true, focus: false, security_type: 'stock',
  quote: null, holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
  data_status: 'unavailable', data_as_of: null,
};

function serveMinute(minute: () => Response) {
  server.use(
    http.get(`/api/v1/securities/${code}/bars`, ({ request }) => {
      const freq = new URL(request.url).searchParams.get('freq');
      return freq === '1m' ? minute() : HttpResponse.json({ ...response, freq, adjust: 'qfq' });
    }),
    http.get('/api/v1/candidate-signals', () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get('/api/v1/signals', () => HttpResponse.json({ items: [], next_cursor: null })),
  );
}

function renderPanel(panel: ReactNode) {
  render(<QueryClientProvider client={makeQueryClient(true)}><MemoryRouter>{panel}</MemoryRouter></QueryClientProvider>);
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
  }));
  openMinute();
  expect(await screen.findByTestId('intraday-trade-date')).toHaveTextContent(tradeDate);
  expect(screen.getByTestId('intraday-last-close')).toHaveTextContent(/^12\.50$/);
  const time = screen.getByTestId('intraday-last-time');
  expect(time).toHaveTextContent(/^09:34$/);
  expect(time).toHaveAttribute('title', `${tradeDate} 09:34`);
  expect(screen.getByTestId('intraday-last-volume')).toHaveTextContent(/^12345$/);
  expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent('股（源单位为手，按 1 手 = 100 股换算，待核实）');
  const amount = screen.getByTestId('intraday-last-amount');
  expect(amount).toHaveTextContent(/^154312\.5$/);
  expect(amount.parentElement).toHaveTextContent('成交额 154312.5 元');
  expect(screen.queryByTestId('chart-empty')).not.toBeInTheDocument();
});

it('终端末根量额为 null 时留空，单位保留，按 bar 日绘图', async () => {
  serveMinute(() => HttpResponse.json({
    ...response, freq: '1m', items: [earlier, { ...latest, volume: null, amount: null }],
    data_status: 'fresh', data_as_of: latest.t,
  }));
  renderPanel(<ChartPanel row={row} suggestion={undefined} tradeDate="2042-03-19" />);
  expect(await screen.findByTestId('intraday-trade-date')).toHaveTextContent(tradeDate);
  expect(screen.getByTestId('intraday-last-close')).toHaveTextContent(/^12\.50$/);
  expect(screen.getByTestId('intraday')).toHaveAttribute('data-first-minute', earlier.t);
  expect(screen.getByTestId('intraday-last-volume')).toBeEmptyDOMElement();
  expect(screen.getByTestId('intraday-last-amount')).toBeEmptyDOMElement();
  expect(screen.getByTestId('intraday-volume-unit')).toHaveTextContent('股');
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
  expect(await screen.findByTestId('chart-empty')).toHaveTextContent(/^未采集$/);
  expect(screen.queryByTestId('intraday-last-close')).not.toBeInTheDocument();
});

it('分时 HTTP 404 进入 ErrorBox', async () => {
  serveMinute(() => HttpResponse.json({ error: { code: 'NOT_FOUND', message: '证券不存在' } }, { status: 404 }));
  openMinute();
  expect(await screen.findByRole('alert')).toHaveAttribute('data-code', 'NOT_FOUND');
  expect(screen.queryByText('未采集')).not.toBeInTheDocument();
});
