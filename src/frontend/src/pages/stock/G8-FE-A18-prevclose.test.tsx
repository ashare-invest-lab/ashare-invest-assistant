import { render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { beforeEach, expect, it, vi } from 'vitest';
import type { Bar, Gap, QuoteItem } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { dailyBars, QUOTES, STALE_QUOTE_EXAMPLE } from '../../mocks/fixtures';
import { securityProfile } from '../../mocks/marketFixtures';
import { server } from '../../mocks/server';
import { mockLoginAs } from '../../mocks/session';
import { StockPage } from './StockPage';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div data-testid="kline" /> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div data-testid="intraday" /> }));

const code = '600000.SH';
const quoteFixture = QUOTES.find((item) => item.security_code === code)!;
const barsFixture = dailyBars(code)!;
const closeTime = '2026-12-07T15:00:00+08:00';
const suspendedGap: Gap = { key: 'quotes', reason: 'suspended', message: '2026-12-08 停牌' };
const suspendedWithoutClose = {
  ...quoteFixture,
  price: null, change_pct: null, volume: null, amount: null, t: null, data_as_of: null,
  data_status: 'unavailable', gaps: [suspendedGap],
} satisfies QuoteItem;
const suspendedWithClose = {
  ...suspendedWithoutClose,
  price: '12.34', t: closeTime, data_as_of: closeTime, formal_close_at: closeTime, data_status: 'stale',
} satisfies QuoteItem & { formal_close_at: string };
const ordinaryClose = { ...STALE_QUOTE_EXAMPLE.item, security_code: code, name: quoteFixture.name };

async function renderHeader(quote: QuoteItem, profileSuspended: boolean | null = null, dailyItems: Bar[] = []) {
  server.use(
    http.get('/api/v1/quotes', () => HttpResponse.json({ items: [quote] })),
    http.get(`/api/v1/securities/${code}`, () => HttpResponse.json({
      ...securityProfile(code), suspended: profileSuspended, total_shares: '1000000000', float_shares: '500000000',
    })),
    http.get(`/api/v1/securities/${code}/bars`, ({ request }) => {
      const freq = new URL(request.url).searchParams.get('freq');
      return HttpResponse.json({
        ...barsFixture, freq, adjust: freq === '1m' ? 'none' : 'qfq', pre_close: null, items: freq === 'd' ? dailyItems : [],
      });
    }),
  );
  const router = createMemoryRouter([{ path: '/stocks/:code', element: <StockPage /> }], {
    initialEntries: [`/stocks/${code}`],
  });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
  const header = await screen.findByTestId('stock-head');
  await within(header).findByTestId('quote-gap-note');
  return header;
}

const statValue = (label: string) => within(screen.getByTestId('stock-head'))
  .getByText(label).parentElement?.querySelector('b')?.textContent;
const changeValue = (header: HTMLElement) => header.querySelectorAll('.sh-quote > span.mono')[1];

beforeEach(() => mockLoginAs('demo_user'));

// 会让它失败的错误实现：停牌价缺少标签或仍显示普通收盘标签。
it('P1 停牌有前收时在价格旁仅显示停牌·昨收', async () => {
  const header = await renderHeader(suspendedWithClose);
  const price = header.querySelector('.q-price');
  const tag = within(header).getByTestId('suspended-prev-close-tag');
  expect(price).toHaveTextContent(/^12\.34$/);
  expect(price?.nextElementSibling).toBe(tag);
  expect(tag).toHaveTextContent(/^停牌·昨收$/);
  expect(within(header).queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
});

// 会让它失败的错误实现：把 null 格式化成 0 或用 0 计算换手率。
it('P2 停牌行情的空涨跌幅、量额和换手率显示破折号', async () => {
  const header = await renderHeader(suspendedWithClose);
  expect(changeValue(header)).toHaveTextContent(/^—$/);
  expect(header).not.toHaveTextContent(/0\.00%|\+0\.00/);
  for (const label of ['成交量', '成交额', '换手率']) expect(statValue(label)).toBe('—');
});

// 会让它失败的错误实现：仅靠 stale 状态就显示停牌·昨收。
it('P3 普通盘后收盘保留收盘价标签', async () => {
  const header = within(await renderHeader(ordinaryClose));
  expect(header.getByTestId('quote-stale-tag')).toHaveTextContent(/^收盘价·10-30$/);
  expect(header.queryByTestId('suspended-prev-close-tag')).not.toBeInTheDocument();
});

// 会让它失败的错误实现：停牌无前收也贴昨收标签。
it('P4 停牌无前收时价格为破折号并保留停牌标记', async () => {
  const header = await renderHeader(suspendedWithoutClose);
  expect(header.querySelector('.q-price')).toHaveTextContent(/^—$/);
  expect(within(header).getByTestId('suspended-tag')).toHaveTextContent(/^停牌$/);
  expect(within(header).queryByTestId('suspended-prev-close-tag')).not.toBeInTheDocument();
});

// 会让它失败的错误实现：用前收日 K 线自己的昨收覆盖停牌参考价，或用参考价显示涨跌额。
it('P5 昨收和市值采用停牌参考价并隐藏涨跌额', async () => {
  const closeBar = { ...barsFixture.items.at(-1)!, t: closeTime, close: '12.34', pre_close: '11.11', is_final: true };
  const header = await renderHeader(suspendedWithClose, null, [closeBar]);
  await screen.findByTestId('kline');
  expect(statValue('昨收')).toBe('12.34');
  expect(statValue('总市值')).toBe('123.40亿');
  expect(statValue('流通市值')).toBe('61.70亿');
  expect(changeValue(header)).toHaveTextContent(/^—$/);
});

// 会让它失败的错误实现：显示停牌·昨收标签时把行情时间一并隐藏。
it('P6 停牌参考价仍带对应的北京时间', async () => {
  const header = await renderHeader(suspendedWithClose);
  expect(header.querySelector('.sh-quote > span.small.mono')).toHaveTextContent(/^2026-12-07 15:00$/);
});

// 会让它失败的错误实现：行情无停牌缺口时用档案的 suspended 字段贴标签。
it('P7 档案标记停牌但行情缺口为空时保留普通收盘标签', async () => {
  const header = within(await renderHeader(ordinaryClose, true));
  expect(header.getByTestId('quote-stale-tag')).toHaveTextContent(/^收盘价·10-30$/);
  expect(header.queryByTestId('suspended-prev-close-tag')).not.toBeInTheDocument();
  expect(header.queryByTestId('suspended-tag')).not.toBeInTheDocument();
});
