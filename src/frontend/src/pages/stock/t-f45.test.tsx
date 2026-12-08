import { render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { http, HttpResponse } from 'msw';
import type { FinancialsResponse, SecurityProfile } from '../../api/marketTypes';
import type { BarsResponse, QuoteItem } from '../../api/types';
import { mk } from '../../api/marketQueries';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { applyStreamEvent } from '../../app/streamEvents';
import { server } from '../../mocks/server';
import { mockLoginAs } from '../../mocks/session';
import { actOnQueryUpdate, waitForQueryCommit } from '../../test/timing';
import { StockPage } from './StockPage';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div /> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div /> }));
vi.mock('../../components/charts/FundFlowChart', () => ({ FundFlowChart: () => <div /> }));

const securityCode = '999991.SH';
const name = '虚构芯片';
const closeAt = '2026-10-30T15:00:00+08:00';
const observedAt = '2026-11-02T08:20:00+08:00';
const staleQuote = {
  security_code: securityCode, name, price: '86.90', change_pct: '-1.81',
  volume: null, amount: null, t: closeAt,
  data_status: 'stale', data_as_of: closeAt, gaps: [],
} satisfies QuoteItem;
const profile: SecurityProfile = {
  security_code: securityCode, name, type: 'stock', exchange: 'SH', board: null,
  list_date: null, list_date_basis: null, delist_date: null, listing_status: 'listed',
  risk_flag: null, former_names: [], code_history: [], master_as_of: '2026-11-02',
  attribution: '虚构证券主数据', industry: null, concepts: [], total_shares: null,
  float_shares: null, suspended: false, sources: [], data_status: 'fresh', data_as_of: null, gaps: [],
};
const emptyData = {
  security_code: securityCode, name, data_status: 'unavailable', data_as_of: null,
} as const;

beforeEach(() => {
  // 周一早晨观察上个交易日的收盘回退。
  vi.setSystemTime(new Date(observedAt));
  mockLoginAs('demo_user');
  server.use(
    http.get(`/api/v1/securities/${securityCode}`, () => HttpResponse.json(profile)),
    http.get(`/api/v1/securities/${securityCode}/bars`, ({ request }) => {
      const intraday = new URL(request.url).searchParams.get('freq') === '1m';
      return HttpResponse.json({
        ...emptyData, items: [], gaps: [], freq: intraday ? '1m' : 'd',
        adjust: intraday ? 'none' : 'qfq', pre_close: null, adjust_as_of: null, next_before: null,
      } satisfies BarsResponse);
    }),
    http.get(`/api/v1/securities/${securityCode}/financials`, () => HttpResponse.json({
      ...emptyData, items: [], gaps: [], sources: [],
    } satisfies FinancialsResponse)),
  );
});

function renderQuote(overrides?: Partial<QuoteItem>, client = makeQueryClient(true)) {
  return renderStockPage({ ...staleQuote, ...overrides }, client);
}

async function renderStockPage(quote: QuoteItem, client = makeQueryClient(true)) {
  server.use(http.get('/api/v1/quotes', () => HttpResponse.json({ items: [quote] })));
  render(<AppProviders client={client}><MemoryRouter initialEntries={[`/stocks/${securityCode}`]}>
    <Routes><Route path="/stocks/:code" element={<StockPage />} /></Routes>
  </MemoryRouter></AppProviders>);
  // 先等档案加载并挂载行情头，再等行情响应渲染到页面。
  await waitForQueryCommit(client, mk.profile(securityCode));
  await waitForQueryCommit(client, mk.quote(securityCode));
}

it('MSW 收盘回退（K5）：价格和涨跌幅照常显示，标明收盘日，空 gaps 仍显示行情截至，价量不补零', async () => {
  await renderQuote();
  const tag = screen.getByTestId('quote-stale-tag');
  expect(tag).toHaveTextContent(/^收盘价·10-30$/);
  expect(tag.previousElementSibling).toHaveTextContent('86.90');
  const head = screen.getByTestId('stock-head');
  const quote = head.querySelector<HTMLElement>('.sh-quote')!;
  // 这里断言服务端给出的 change_pct。
  expect(quote).toHaveTextContent('(-1.81%)');
  expect(within(head).getByTestId('quote-gap-note')).toHaveTextContent('数据已过期（截至 2026-10-30 15:00）');
  expect(quote.querySelector(':scope > .muted.small.mono')).not.toBeInTheDocument();
  const status = within(quote).getByTestId('data-status-tag');
  expect(status).toHaveAccessibleDescription('数据时间 2026-10-30 15:00');
  const description = document.getElementById(status.getAttribute('aria-describedby')!);
  const visibleQuote = [...quote.childNodes].filter((node) => node !== description).map((node) => node.textContent).join('');
  expect(visibleQuote).not.toContain('15:00');
  for (const label of ['成交量', '成交额']) {
    expect(within(head).getByText(label, { selector: 'label' }).parentElement!.querySelector('b')).toHaveTextContent(/^—$/);
  }
});

it('K5 data_licence_unavailable 完整响应：价格和涨跌幅为 —，显示原因及证书设置链接，无报错框', async () => {
  // fake：与 quotes_read.py 无可用证书时的完整 QuoteItem 一致，不从 stale 夹具补字段。
  // 未验证：证书不可用但有本人旧缓存时是否返回 stale 并保留数值。
  await renderStockPage({
    security_code: securityCode, name, price: null, change_pct: null, volume: null, amount: null,
    t: null, data_status: 'unavailable', data_as_of: null,
    gaps: [{ key: 'quotes', reason: 'data_licence_unavailable', message: '本人数据证书不可用' }],
  });

  const note = screen.getByTestId('quote-gap-note');
  const head = screen.getByTestId('stock-head');
  expect(head.querySelector('.sh-quote > .q-price')).toHaveTextContent(/^—$/);
  expect(head.querySelector('.sh-quote > .q-price + span')).toHaveTextContent(/^—$/);
  expect(within(head).queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
  expect(within(note).getByText('数据暂不可用', { selector: 'b' })).toBeInTheDocument();
  expect(within(note).getByText('你的数据证书不可用（本人数据证书不可用）'))
    .toHaveAttribute('data-reason', 'data_licence_unavailable');
  const link = within(note).getByTestId('gap-licence-link');
  expect(link).toHaveTextContent('去设置数据证书 ›');
  expect(link).toHaveAttribute('href', '/settings/data-licence');
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it('test_ta173_quotes_unavailable_hides_old_price_and_stale_tag', async () => {
  const client = makeQueryClient(true);
  await renderQuote(undefined, client);
  const head = screen.getByTestId('stock-head');
  expect(within(head).getByTestId('quote-stale-tag')).toHaveTextContent(/^收盘价·10-30$/);
  expect(head.querySelector('.q-price')).toHaveTextContent(/^86\.90$/);
  expect(head.querySelector('.sh-quote')).toHaveTextContent('(-1.81%)');
  expect(within(head).getByTestId('quote-gap-note')).toHaveTextContent('截至 2026-10-30 15:00');
  expect(client.getQueryData(mk.quote(securityCode))).toEqual(staleQuote);

  const unavailable: QuoteItem = {
    security_code: securityCode, name,
    price: null, change_pct: null, volume: null, amount: null, t: null, data_as_of: null,
    data_status: 'unavailable',
    gaps: [{ key: 'quotes', reason: 'data_licence_unavailable', message: '本人数据证书不可用' }],
  };
  const unavailableRequest = vi.fn(() => HttpResponse.json({ items: [unavailable] }));
  server.use(http.get('/api/v1/quotes', unavailableRequest));
  await actOnQueryUpdate(() => client.refetchQueries({ queryKey: mk.quote(securityCode), exact: true }));
  expect(unavailableRequest).toHaveBeenCalledTimes(1);
  expect(client.getQueryData(mk.quote(securityCode))).toEqual(unavailable);
  expect(within(head).getByTestId('quote-gap-note')).toHaveAttribute('data-status', 'unavailable');
  expect(head).not.toHaveTextContent('86.90');
  expect(head).not.toHaveTextContent('-1.81%');
  expect(within(head).queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
  expect(head).not.toHaveTextContent('收盘价·10-30');
  expect(head.querySelector('.q-price')).toHaveTextContent(/^—$/);
  expect(head.querySelector('.sh-quote > span.mono')).toHaveTextContent(/^—$/);
  for (const label of ['成交量', '成交额']) {
    expect(within(head).getByText(label, { selector: 'label' }).parentElement!.querySelector('b')).toHaveTextContent(/^—$/);
  }
  const note = within(head).getByTestId('quote-gap-note');
  expect(note.querySelector('[data-reason="data_licence_unavailable"]')).toHaveTextContent('本人数据证书不可用');
  expect(within(note).getByRole('link', { name: /去设置数据证书/ })).toHaveAttribute('href', '/settings/data-licence');
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it('test_ta173_quotes_stale_keeps_price_change_and_close_date', async () => {
  await renderQuote();
  const tag = screen.getByTestId('quote-stale-tag');
  const head = screen.getByTestId('stock-head');
  expect(head.querySelector('.q-price')).toHaveTextContent(/^86\.90$/);
  expect(head.querySelector('.sh-quote')).toHaveTextContent('(-1.81%)');
  expect(tag).toHaveTextContent(/^收盘价·10-30$/);
  expect(within(head).getByTestId('quote-gap-note')).toHaveTextContent('数据已过期（截至 2026-10-30 15:00）');
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it.each(['2026-10-30T07:00:00Z', '2026-10-29T23:00:00-08:00', '2026-10-30T16:30:00.000000+09:30'])(
  '收盘标签按北京时间取日期，独立于进程 TZ：%s', async (t) => {
    await renderQuote({ t });
    expect(screen.getByTestId('quote-stale-tag')).toHaveTextContent(/^收盘价·10-30$/);
  },
);

it('服务端过期行情的北京时间 07:30 保留行情时点，无收盘标签', async () => {
  const t = '2026-10-29T23:30:00Z';
  await renderQuote({ t, data_as_of: t });
  const head = screen.getByTestId('stock-head');
  expect(within(head).getByText('2026-10-30 07:30')).toBeInTheDocument();
  expect(within(head).getByTestId('quote-gap-note')).toHaveAttribute('data-status', 'stale');
  expect(within(head).queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
});

it('心跳使 useQuote 盘中行情过期后保留过期标记和原时点，无收盘标签', async () => {
  const client = makeQueryClient(true);
  const key = mk.quote(securityCode);
  const t = '2026-11-02T10:30:10+08:00';
  const heartbeatAt = '2026-11-02T10:31:00+08:00';
  vi.setSystemTime(new Date(heartbeatAt));
  // FE-1：/quotes 不带阈值，个股缓存借聚合快照的 stale_threshold_s 计龄（缺聚合阈值时不做前端计龄，待裁）。
  client.setQueryData(['terminal', 'all'], { server_time: heartbeatAt, trade_date: '2026-11-02', session: 'morning', stale_threshold_s: 30, rows: [] });
  await renderQuote({ data_status: 'fresh', t, data_as_of: '2026-11-02T10:30:11+08:00' }, client);
  const head = screen.getByTestId('stock-head');
  expect(within(head).getByText('2026-11-02 10:30:10')).toBeInTheDocument();
  expect(client.getQueryData(key)).toMatchObject({ t, data_status: 'fresh' });

  await actOnQueryUpdate(() => applyStreamEvent(client, { id: null, type: 'heartbeat', data: { at: heartbeatAt } }));
  expect(client.getQueryData(key)).toMatchObject({ t, data_status: 'stale', quoteStaleByAge: true });
  expect(within(head).getByTestId('quote-gap-note')).toHaveTextContent('数据已过期');
  expect(within(head).getByTestId('data-status-tag')).toHaveTextContent(/^已过期$/);
  expect(within(head).getByText('2026-11-02 10:30:10')).toBeInTheDocument();
  expect(head).not.toHaveTextContent('收盘价');
});

it.each([
  ['早盘快照（morning）', '2026-11-02T10:31:00+08:00', '2026-11-02T10:00:00+08:00', '2026-11-02 10:00'],
  ['收盘后仍是旧盘中价', '2026-11-02T17:30:00+08:00', '2026-11-02T10:00:00+08:00', '2026-11-02 10:00'],
  ['换算后为北京时间 07:30', '2026-11-02T10:31:00+08:00', '2026-10-29T23:30:00Z', '2026-10-30 07:30'],
  ['晚于 15:00 整点', '2026-11-02T17:30:00+08:00', '2026-11-02T15:00:01+08:00', '2026-11-02 15:00:01'],
  ['行情晚于 15:00 整点一微秒', '2026-11-02T17:30:00+08:00', '2026-11-02T15:00:00.000001+08:00', '2026-11-02 15:00', '2026-11-02T15:00:01+08:00'],
  ['整点收盘行情晚一微秒采集', '2026-11-02T17:30:00+08:00', '2026-11-02T15:00:00+08:00', null, '2026-11-02T15:00:00.000001+08:00'],
  ['快照时尚未到达的收盘时点', '2026-11-02T14:56:00+08:00', '2026-11-02T15:00:00+08:00', '2026-11-02 15:00'],
  // FE-2：data_as_of 不再作为采集证据，早于收盘也照常显示收盘标签。
  ['data_as_of 早于收盘', '2026-11-02T17:30:00+08:00', '2026-11-02T15:00:00+08:00', null, '2026-11-02T14:59:59+08:00'],
])('服务端过期行情的原时点、收盘标签和量额提示：%s', async (_scenario, snapshotAt, t, displayedTime, collectedAt = t) => {
  // /quotes 没有 session 或 server_time，固定收到快照的时间，按接口提供 stale 状态。
  vi.setSystemTime(new Date(snapshotAt));
  await renderQuote({ t, data_as_of: collectedAt, data_status: 'stale' });
  const head = screen.getByTestId('stock-head');
  expect(within(head).getByText('已过期', { exact: true })).toBeInTheDocument();
  const quote = head.querySelector<HTMLElement>('.sh-quote')!;
  if (displayedTime === null) {
    expect(within(quote).getByTestId('quote-stale-tag')).toHaveTextContent(/^收盘价·11-02$/);
    expect(quote.querySelector('.muted.small.mono')).not.toBeInTheDocument();
  } else {
    expect(within(quote).getByText(displayedTime, { exact: true })).toBeVisible();
    expect(quote).not.toHaveTextContent('收盘价');
  }
  for (const label of ['成交量', '成交额']) {
    const stat = within(head).getByText(label, { selector: 'label' }).parentElement!;
    expect(within(stat).getByRole('button')).toHaveAccessibleDescription('收盘价回退，无成交量/额');
  }
});

const quoteWithoutSource = {
  data_status: 'unavailable', price: null, change_pct: null, volume: null, amount: null,
  t: null, data_as_of: null,
  gaps: [{ key: 'quotes', reason: 'no_source', message: '本人行情缓存尚无可用读取源' }],
} satisfies Partial<QuoteItem>;

it.each([
  ['F1 持证缺行情', quoteWithoutSource],
  ['unavailable', { data_status: 'unavailable' }],
  ['fresh', { data_status: 'fresh' }],
  ['F2 无行情时点的完整空态', quoteWithoutSource],
] satisfies [string, Partial<QuoteItem>][])('非 stale 或无收盘日时不显示标签：%s', async (_case, overrides) => {
  await renderQuote(overrides);
  const head = screen.getByTestId('stock-head');
  expect(within(head).queryByText('行情加载中…')).not.toBeInTheDocument();
  expect(head.querySelector('.sh-quote .q-price')).toBeInTheDocument();
  expect(within(head).queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
});
