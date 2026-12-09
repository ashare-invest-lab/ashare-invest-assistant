import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { beforeEach, expect, it, vi } from 'vitest';
import type { Gap } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { isQuoteSuspended } from '../../lib/quoteSuspension';
import { dailyBars, QUOTES } from '../../mocks/fixtures';
import { securityProfile } from '../../mocks/marketFixtures';
import { server } from '../../mocks/server';
import { mockLoginAs } from '../../mocks/session';
import { StockPage } from './StockPage';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div data-testid="kline" /> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div data-testid="intraday" /> }));

const code = '600000.SH';
const quote = QUOTES.find((item) => item.security_code === code)!;
const suspendedGap: Gap = { key: 'quotes', reason: 'suspended', message: '当日无成交（示例）' };
const noSourceGap: Gap = { key: 'quotes', reason: 'no_source', message: '停牌字样不代表停牌证据（示例）' };

async function renderStockChart(suspended: boolean | null) {
  server.use(http.get(`/api/v1/securities/${code}`, () =>
    HttpResponse.json({ ...securityProfile(code), suspended })));
  const router = createMemoryRouter([{ path: '/stocks/:code', element: <StockPage /> }], {
    initialEntries: [`/stocks/${code}`],
  });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
  return within(await screen.findByTestId('price-chart'));
}

function deferSuspendedQuote() {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const onQuote = vi.fn(async () => {
    await pending;
    return HttpResponse.json({ items: [{ ...quote, gaps: [suspendedGap] }] });
  });
  server.use(http.get('/api/v1/quotes', onQuote));
  return { release, onQuote };
}

beforeEach(() => mockLoginAs('demo_user'));

// 会让它失败的错误实现：照页头旧口径读取档案停牌字段。
it('A2 档案为 null 时按行情停牌缺口默认日K', async () => {
  server.use(http.get('/api/v1/quotes', () => HttpResponse.json({ items: [{ ...quote, gaps: [suspendedGap] }] })));
  const chart = await renderStockChart(null);
  expect(await chart.findByTestId('kline')).toBeInTheDocument();
  expect(chart.getByRole('radio', { name: '日K' })).toBeChecked();
});

// 会让它失败的错误实现：对两个来源取或、解析 message 或采用其他证券的缺口。
it('A3 档案标记停牌但本证券行情无停牌缺口时保持分时', async () => {
  server.use(http.get('/api/v1/quotes', () => HttpResponse.json({
    items: [
      { ...quote, security_code: '999991.SH', gaps: [suspendedGap] },
      { ...quote, gaps: [noSourceGap] },
    ],
  })));
  const chart = await renderStockChart(true);
  expect(await screen.findByTestId('quote-gap-note')).toHaveTextContent(noSourceGap.message);
  expect(await chart.findByTestId('intraday')).toBeInTheDocument();
  expect(chart.getByRole('radio', { name: '分时' })).toBeChecked();
});

// 会让它失败的错误实现：只在挂载时计算初始周期，或为页头与图表分别发请求。
it('A4 行情晚到时，先显示分时再自动切到日K', async () => {
  const { release, onQuote } = deferSuspendedQuote();
  try {
    const chart = await renderStockChart(null);
    expect(await chart.findByTestId('intraday')).toBeInTheDocument();
    expect(chart.getByRole('radio', { name: '分时' })).toBeChecked();
    release();
    expect(await chart.findByTestId('kline')).toBeInTheDocument();
    expect(chart.getByRole('radio', { name: '日K' })).toBeChecked();
    expect(onQuote).toHaveBeenCalledOnce();
  } finally {
    release();
  }
});

// 会让它失败的错误实现：用晚到的停牌默认周期覆盖用户手动选中的周K。
it('A5 手动切到周K后，晚到的停牌行情不会改变周期', async () => {
  const { release } = deferSuspendedQuote();
  try {
    const chart = await renderStockChart(null);
    await chart.findByTestId('intraday');
    fireEvent.click(chart.getByText('周K'));
    await waitFor(() => expect(chart.getByTestId('kline-window')).toHaveTextContent('根周 K'));
    release();
    expect(await screen.findByTestId('suspended-tag')).toBeInTheDocument();
    expect(chart.getByRole('radio', { name: '周K' })).toBeChecked();
  } finally {
    release();
  }
});

// 会让它失败的错误实现：停牌标记仍看档案，或昨收回退和标记采用不同口径。
it.each([
  { profileSuspended: null, gap: suspendedGap, showTag: true, preClose: quote.price! },
  { profileSuspended: true, gap: noSourceGap, showTag: false, preClose: '—' },
])('A18 档案停牌字段为 $profileSuspended 时，停牌标记与昨收回退都跟随行情', async ({ profileSuspended, gap, showTag, preClose }) => {
  server.use(
    http.get('/api/v1/quotes', () => HttpResponse.json({ items: [{ ...quote, gaps: [gap] }] })),
    http.get(`/api/v1/securities/${code}/bars`, ({ request }) => {
      const freq = new URL(request.url).searchParams.get('freq');
      return HttpResponse.json({
        ...dailyBars(code), freq, adjust: freq === '1m' ? 'none' : 'qfq', pre_close: null, items: [],
      });
    }),
  );
  await renderStockChart(profileSuspended);
  expect(await screen.findByTestId('quote-gap-note')).toHaveTextContent(gap.message);
  const head = within(screen.getByTestId('stock-head'));
  expect(!!head.queryByTestId('suspended-tag')).toBe(showTag);
  expect(head.getByText('昨收').parentElement?.querySelector('b')?.textContent).toBe(preClose);
});

// 会让它失败的错误实现：假设接口结果和 gaps 始终存在，或把空 gaps 判为停牌。
it('缺少行情项或 gaps 时不会判为停牌', () => {
  const withoutGaps = { ...quote };
  Reflect.deleteProperty(withoutGaps, 'gaps');
  expect(isQuoteSuspended(null)).toBe(false);
  expect(isQuoteSuspended(undefined)).toBe(false);
  expect(isQuoteSuspended(withoutGaps)).toBe(false);
  expect(isQuoteSuspended({ ...quote, gaps: [] })).toBe(false);
});

// ---------- A18b–A18d（契约 §2A，编排者 12-09 10:47 追加）----------
// 注：A18 补测由前端手写（Codex 两次因沙箱报 "No space left on device" 未能写入）。
const dailyFor = (preClose: string | null) => {
  const d = dailyBars(code)!;
  const items = d.items.map((b, i) => (i === d.items.length - 1 ? { ...b, t: quote.t ?? b.t, pre_close: preClose } : b));
  return { ...d, items };
};
function mockBarsAndQuote(gaps: Gap[], preClose: string | null) {
  server.use(
    http.get('/api/v1/quotes', () => HttpResponse.json({ items: [{ ...quote, gaps }] })),
    http.get(`/api/v1/securities/${code}/bars`, ({ request }) => {
      const freq = new URL(request.url).searchParams.get('freq');
      return HttpResponse.json(freq === 'd' ? { ...dailyFor(preClose), freq, adjust: 'qfq' } : { ...dailyFor(preClose), freq, adjust: 'none', items: [], pre_close: null });
    }),
  );
}
const headOf = () => within(screen.getByTestId('stock-head'));
const statValue = (label: string) => headOf().getByText(label).parentElement?.querySelector('b')?.textContent;
const changeAmountText = () => {
  const q = screen.getByTestId('stock-head').querySelector('.sh-quote');
  return q?.children[q.children.length - 1] ? (Array.from(q.querySelectorAll('span.mono'))[1]?.textContent ?? '') : '';
};

// 会让它失败的错误实现：把 data_status=unavailable 或 gaps 非空当成停牌。
it('A18b① 档案为 null、行情缺口为空时不显示停牌标记', async () => {
  mockBarsAndQuote([], null);
  await renderStockChart(null);
  await waitFor(() => expect(screen.getByTestId('stock-head')).toBeInTheDocument());
  expect(headOf().queryByTestId('suspended-tag')).not.toBeInTheDocument();
});

// 会让它失败的错误实现：页头仍读档案停牌字段，或档案与行情两来源取「或」。
it('A18b② 档案标记停牌但行情缺口为空时不显示停牌标记', async () => {
  mockBarsAndQuote([], null);
  await renderStockChart(true);
  await screen.findByTestId('stock-head');
  expect(headOf().queryByTestId('suspended-tag')).not.toBeInTheDocument();
});

// 会让它失败的错误实现：gaps 非空即停牌，或按 message 含「停牌」字样判断。
it('A18b③ 只有含停牌字样的无源缺口时不显示停牌标记', async () => {
  mockBarsAndQuote([noSourceGap], null);
  await renderStockChart(null);
  expect(await screen.findByTestId('quote-gap-note')).toHaveTextContent(noSourceGap.message);
  expect(headOf().queryByTestId('suspended-tag')).not.toBeInTheDocument();
});

// 会让它失败的错误实现：正文改用 bars 缺口判断停牌，导致标记与默认周期结论不一致。
it('A18c① 行情有停牌缺口时显示标记并选中日K', async () => {
  mockBarsAndQuote([suspendedGap], null);
  const chart = await renderStockChart(null);
  expect(await screen.findByTestId('suspended-tag')).toBeInTheDocument();
  expect(chart.getByRole('radio', { name: '日K' })).toBeChecked();
});

// 会让它失败的错误实现：正文固定选日K，或页头、正文仍读取档案停牌字段。
it('A18c② 行情无停牌缺口时隐藏标记并选中分时', async () => {
  mockBarsAndQuote([noSourceGap], null);
  const chart = await renderStockChart(true);
  await screen.findByTestId('quote-gap-note');
  expect(headOf().queryByTestId('suspended-tag')).not.toBeInTheDocument();
  expect(await chart.findByTestId('intraday')).toBeInTheDocument();
  expect(chart.getByRole('radio', { name: '分时' })).toBeChecked();
});

// 会让它失败的错误实现：行情到达前采用档案判定先显示标记，或到达后漏更新标记或周期。
it('A18c③ 停牌行情晚于档案时从无标记分时切到有标记日K', async () => {
  const { release } = deferSuspendedQuote();
  try {
    const chart = await renderStockChart(true);
    expect(await chart.findByTestId('intraday')).toBeInTheDocument();
    expect(headOf().queryByTestId('suspended-tag')).not.toBeInTheDocument();
    expect(chart.getByRole('radio', { name: '分时' })).toBeChecked();
    release();
    expect(await screen.findByTestId('suspended-tag')).toBeInTheDocument();
    expect(await chart.findByTestId('kline')).toBeInTheDocument();
    expect(chart.getByRole('radio', { name: '日K' })).toBeChecked();
  } finally {
    release();
  }
});

// 会让它失败的错误实现：涨跌额仍按档案停牌字段决定是否显示。
it('A18d① 行情有停牌缺口且现价和昨收齐全时隐藏涨跌额', async () => {
  mockBarsAndQuote([suspendedGap], '9.50');
  await renderStockChart(null);
  expect(await screen.findByTestId('suspended-tag')).toBeInTheDocument();
  await waitFor(() => expect(statValue('昨收')).not.toBe('—'));
  expect(changeAmountText()).not.toMatch(/^[+-]\d/);
});

// 会让它失败的错误实现：仅因档案标记停牌就隐藏涨跌额，或始终隐藏涨跌额。
it('A18d② 档案标记停牌但行情无停牌缺口时照常显示涨跌额', async () => {
  mockBarsAndQuote([noSourceGap], '9.50');
  await renderStockChart(true);
  await screen.findByTestId('quote-gap-note');
  await waitFor(() => expect(statValue('昨收')).not.toBe('—'));
  expect(changeAmountText()).toMatch(/^[+-]\d/);
});
