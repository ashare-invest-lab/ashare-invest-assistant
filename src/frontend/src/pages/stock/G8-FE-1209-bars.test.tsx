import type { ReactNode } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { expect, it, vi } from 'vitest';
import type { BarFreq } from '../../api/enums';
import { dailyQfqUnavailable, useBarsWindow } from '../../api/marketQueries';
import type { Bar, BarsResponse, Gap } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { server } from '../../mocks/server';
import { PriceChartPanel } from './PriceChartPanel';

vi.mock('../../components/charts/IntradayChart', () => ({
  IntradayChart: ({ empty }: { empty: ReactNode }) => <div data-testid="chart-empty">{empty}</div>,
}));
vi.mock('../../components/charts/KlineChart', () => ({
  KlineChart: ({ bars, empty }: { bars: Bar[]; empty: ReactNode }) => bars.length
    ? <div data-testid="rendered-kline">{bars.map((bar) => `${bar.t}:${bar.close}`).join('|')}</div>
    : <div data-testid="chart-empty">{empty}</div>,
}));

const code = '999992.SH';
const barsPath = `/api/v1/securities/${code}/bars`;
const uncollected: Gap = { key: `bars.${code}.1m`, reason: 'no_source', message: '该时段无可见的本人分钟行情' };
const closed: Gap = { ...uncollected, message: '非交易日，无分钟线' };
const placeholder: Gap = { key: 'bars', reason: 'no_source', message: '行情读取源尚未接入' };
const suspended: Gap = { key: uncollected.key, reason: 'suspended', message: '示例：当日无交易' };
const unavailable: Gap = { key: uncollected.key, reason: 'data_licence_unavailable', message: '示例：许可不可用' };
const beforeOpen: Gap = { key: uncollected.key, reason: 'not_yet_published', message: '示例：盘前' };
const failed: Gap = { key: uncollected.key, reason: 'upstream_error', message: '示例：采集异常' };

function emptyBars(freq: BarFreq, gaps: Gap[], adjust: BarsResponse['adjust'] = freq === '1m' ? 'none' : 'qfq'): BarsResponse {
  return {
    security_code: code, name: '虚构股票', freq, adjust, pre_close: null, items: [],
    next_before: null, adjust_as_of: null, data_status: 'unavailable', data_as_of: null, gaps,
  };
}

function renderChart(initial: BarFreq) {
  render(
    <AppProviders client={makeQueryClient(true)}>
      <MemoryRouter><PriceChartPanel code={code} initial={initial} /></MemoryRouter>
    </AppProviders>,
  );
}

function mockEmptyMinute(gaps: Gap[]) {
  server.use(http.get(barsPath, () => HttpResponse.json(emptyBars('1m', gaps))));
  renderChart('1m');
}

// 会让它失败的错误实现：保留同时提到停牌和未开盘的固定分时前缀。
it('A7 普通分钟线无源显示未采集', async () => {
  mockEmptyMinute([uncollected]);
  expect((await screen.findByTestId('chart-empty')).textContent).toBe('无分时数据：暂无分时数据（未采集）');
  expect(screen.getByTestId('chart-gap-note')).toHaveTextContent(uncollected.message);
});

// 会让它失败的错误实现：所有原因写成未采集，或只看第一条 gap。
it.each([
  { gaps: [suspended], reason: '停牌：当日无行情' },
  { gaps: [beforeOpen], reason: '尚未开盘' },
  { gaps: [unavailable], reason: '你的数据证书不可用' },
  { gaps: [beforeOpen, unavailable, suspended], reason: '停牌：当日无行情' },
  { gaps: [beforeOpen, unavailable], reason: '你的数据证书不可用' },
  { gaps: [closed, beforeOpen], reason: '尚未开盘' },
  { gaps: [placeholder, closed], reason: '非交易日' },
  { gaps: [uncollected, placeholder], reason: '数据尚未接入' },
  { gaps: [uncollected, failed], reason: '采集异常' },
])('A8 分时空态的主原因是 $reason（#%#）', async ({ gaps, reason }) => {
  mockEmptyMinute(gaps);
  expect((await screen.findByTestId('chart-empty')).textContent).toBe(`无分时数据：${reason}`);
  for (const gap of gaps) {
    expect(screen.getByTestId('chart-gap-note')).toHaveTextContent(gap.message);
  }
});

// 会让它失败的错误实现：忽略 message 中的非交易日，或把所有 no_source 都说成非交易日。
it.each([
  { gap: closed, reason: '非交易日' },
  { gap: uncollected, reason: '暂无分时数据（未采集）' },
])('A9 按无源缺口的 message 显示 $reason', async ({ gap, reason }) => {
  mockEmptyMinute([gap]);
  expect((await screen.findByTestId('chart-empty')).textContent).toBe(`无分时数据：${reason}`);
});

// 会让它失败的错误实现：把读侧占位说成未采集，或周K不走共用空态原因。
it('A10 周K的读侧占位显示尚未接入', async () => {
  server.use(http.get(barsPath, ({ request }) => {
    const adjust = new URL(request.url).searchParams.get('adjust') === 'none' ? 'none' : 'qfq';
    return HttpResponse.json(emptyBars('w', [placeholder], adjust));
  }));
  renderChart('w');
  expect((await screen.findByTestId('chart-empty')).textContent).toBe('无周 K 数据：前复权/周 K 数据尚未接入');
});

const weeklyBar: Bar = {
  t: '2026-11-13', open: '10', high: '10', low: '10', close: '10',
  pre_close: null, volume: '100', amount: '1000', avg_price: null, is_final: true,
};

// 会让它失败的错误实现：两处周期条件只放开其中一处，或仍渲染 qfq 窗口。
it('A12 周K前复权无源时显示不复权周K和回落图例', async () => {
  const calls: string[] = [];
  server.use(http.get(barsPath, ({ request }) => {
    const params = new URL(request.url).searchParams;
    const adjust = params.get('adjust');
    calls.push(`${params.get('freq')}:${adjust}`);
    return HttpResponse.json(adjust === 'none'
      ? { ...emptyBars('w', [], 'none'), data_status: 'fresh', data_as_of: '2026-11-13T18:00:00+08:00', items: [weeklyBar] }
      : emptyBars('w', [placeholder]));
  }));
  renderChart('w');
  expect(await screen.findByTestId('rendered-kline')).toHaveTextContent('2026-11-13:10');
  expect(screen.getByTestId('chart-adjust-label')).toHaveTextContent('已回落');
  expect(calls).toEqual(['w:qfq', 'w:none']);
});

// 会让它失败的错误实现：把周K请求失败当成无来源并请求不复权数据。
it('A14 周K HTTP 500 时显示错误框且不请求不复权', async () => {
  const calls: string[] = [];
  server.use(http.get(barsPath, ({ request }) => {
    const params = new URL(request.url).searchParams;
    calls.push(`${params.get('freq')}:${params.get('adjust')}`);
    return new HttpResponse(null, { status: 500 });
  }));
  renderChart('w');
  expect(await screen.findByRole('alert')).toHaveTextContent('加载失败');
  expect(screen.queryByTestId('chart-empty')).not.toBeInTheDocument();
  expect(calls).toEqual(['w:qfq']);
});

// 会让它失败的错误实现：把分时纳入前复权回落，或在分时额外开启 K 线请求。
it('A15 分时只请求不复权分钟线且不参与回落', async () => {
  const calls: string[] = [];
  server.use(http.get(barsPath, ({ request }) => {
    const params = new URL(request.url).searchParams;
    calls.push(`${params.get('freq')}:${params.get('adjust')}`);
    return HttpResponse.json(emptyBars('1m', [placeholder], 'none'));
  }));
  renderChart('1m');
  expect(await screen.findByTestId('chart-empty')).toHaveTextContent('无分时数据：数据尚未接入');
  expect(calls).toEqual(['1m:none']);
  expect(dailyQfqUnavailable(emptyBars('1m', [placeholder], 'qfq'))).toBe(false);
});

// 会让它失败的错误实现：周K请求收到日K空响应时也触发不复权回落。
it('周K请求收到日K空响应时不回落', async () => {
  const calls: string[] = [];
  server.use(http.get(barsPath, ({ request }) => {
    calls.push(new URL(request.url).searchParams.get('adjust')!);
    return HttpResponse.json(emptyBars('d', [placeholder]));
  }));
  renderChart('w');
  expect(await screen.findByTestId('chart-empty')).toBeInTheDocument();
  expect(screen.getByTestId('chart-adjust-label')).toHaveTextContent('前复权');
  expect(calls).toEqual(['qfq']);
});

// ---------- A14 补强（原 A14 用例在「去掉 !qfq.isError」变异下存活：500 时没有数据，dailyQfqUnavailable 本就为假）----------
// 场景：qfq 周K 先成功返回「明确无来源空」，随后重取失败（缓存里仍留着那份空响应、查询进入 error）。
// 手写补强（Codex 沙箱报 No space left on device）。
function ProbeWindow({ freq }: { freq: 'd' | 'w' }) {
  const q = useBarsWindow(code, freq, 120);
  return <div data-testid="probe">{q.isError ? 'error' : 'ok'}|{q.fallbackToNone ? 'fallback' : 'nofallback'}</div>;
}

// 会让它失败的错误实现：删掉 fallbackToNone 里的 !qfq.isError，把「有旧的无来源空响应 + 本次请求失败」当成可回落。
it.each(['w', 'd'] as const)('A14b %s：qfq 有无来源空响应但随后请求失败，不回落到不复权', async (freq) => {
  const calls: string[] = [];
  let fail = false;
  server.use(http.get(barsPath, ({ request }) => {
    const params = new URL(request.url).searchParams;
    calls.push(`${params.get('freq')}:${params.get('adjust')}`);
    if (fail && params.get('adjust') === 'qfq') return new HttpResponse(null, { status: 500 });
    return HttpResponse.json(emptyBars(freq, [placeholder], (params.get('adjust') ?? 'qfq') as BarsResponse['adjust']));
  }));
  const client = makeQueryClient(true);
  render(
    <AppProviders client={client}>
      <MemoryRouter><ProbeWindow freq={freq} /></MemoryRouter>
    </AppProviders>,
  );
  await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('ok|fallback'));
  fail = true;
  await client.refetchQueries();
  await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('error|'));
  expect(screen.getByTestId('probe')).toHaveTextContent('error|nofallback');
});
