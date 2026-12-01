import { act, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { http, HttpResponse } from 'msw';
import type { QuoteItem } from '../../api/types';
import { mk } from '../../api/marketQueries';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { applyStreamEvent } from '../../app/streamEvents';
import { STALE_QUOTE_EXAMPLE } from '../../mocks/fixtures';
import { server } from '../../mocks/server';
import { mockLoginAs } from '../../mocks/session';
import { StockPage } from './StockPage';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div /> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div /> }));
vi.mock('../../components/charts/FundFlowChart', () => ({ FundFlowChart: () => <div /> }));

function renderQuote(overrides?: Partial<QuoteItem>, client = makeQueryClient(true)) {
  // 仅在本测试覆盖 /quotes，不改默认夹具里的 688001.SH。
  server.use(http.get('/api/v1/quotes', () => HttpResponse.json({
    items: [{ ...STALE_QUOTE_EXAMPLE.item, ...overrides } satisfies QuoteItem],
  })));
  renderStockPage(client);
}

function renderStockPage(client = makeQueryClient(true)) {
  mockLoginAs('demo_user');
  render(<AppProviders client={client}><MemoryRouter initialEntries={['/stocks/688001.SH']}>
    <Routes><Route path="/stocks/:code" element={<StockPage />} /></Routes>
  </MemoryRouter></AppProviders>);
}

it('MSW 收盘回退（K5）：价格和涨跌幅照常显示，标明收盘日，空 gaps 仍显示采集时点，价量不补零', async () => {
  renderQuote();
  const tag = await screen.findByTestId('quote-stale-tag');
  expect(tag).toHaveTextContent(/^收盘价·10-30$/);
  expect(tag.previousElementSibling).toHaveTextContent('86.90');
  const head = screen.getByTestId('stock-head');
  // 只约束 change_pct；前面可能还有依赖昨收夹具的涨跌额。
  expect(head.querySelector('.sh-quote')).toHaveTextContent('(-1.81%)');
  expect(within(head).getByTestId('quote-gap-note')).toHaveTextContent('数据已过期（截至 2026-11-02 08:20）');
  expect(head.querySelector('.sh-quote > .muted.small.mono')).not.toBeInTheDocument();
  expect(head.querySelector('.sh-quote')).not.toHaveTextContent('15:00');
  for (const label of ['成交量', '成交额']) {
    expect(within(head).getByText(label, { selector: 'label' }).parentElement!.querySelector('b')).toHaveTextContent(/^—$/);
  }
});

it('K5 data_licence_unavailable 完整响应：价格和涨跌幅为 —，显示原因及证书设置链接，无报错框', async () => {
  // fake：与 quotes_read.py 无可用证书时的完整 QuoteItem 一致，不从 stale 夹具补字段。
  // 未验证：证书不可用但有本人旧缓存时是否返回 stale 并保留数值。
  server.use(http.get('/api/v1/quotes', () => HttpResponse.json({
    items: [{
      security_code: '688001.SH',
      name: '虚构芯片',
      price: null,
      change_pct: null,
      volume: null,
      amount: null,
      t: null,
      data_status: 'unavailable',
      data_as_of: null,
      gaps: [{ key: 'quotes', reason: 'data_licence_unavailable', message: '本人数据证书不可用' }],
    } satisfies QuoteItem],
  })));
  renderStockPage();

  const note = await screen.findByTestId('quote-gap-note');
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
  renderQuote(undefined, client);
  const head = await screen.findByTestId('stock-head');
  expect(await within(head).findByTestId('quote-stale-tag')).toHaveTextContent(/^收盘价·10-30$/);
  expect(head.querySelector('.q-price')).toHaveTextContent(/^86\.90$/);
  expect(head.querySelector('.sh-quote')).toHaveTextContent('(-1.81%)');
  expect(within(head).getByTestId('quote-gap-note')).toHaveTextContent('截至 2026-11-02 08:20');
  expect(client.getQueryData(mk.quote('688001.SH'))).toEqual(STALE_QUOTE_EXAMPLE.item);

  const unavailable: QuoteItem = {
    security_code: '688001.SH', name: '演示芯片',
    price: null, change_pct: null, volume: null, amount: null, t: null, data_as_of: null,
    data_status: 'unavailable',
    gaps: [{ key: 'quotes', reason: 'data_licence_unavailable', message: '本人数据证书不可用' }],
  };
  const unavailableRequest = vi.fn(() => HttpResponse.json({ items: [unavailable] }));
  server.use(http.get('/api/v1/quotes', unavailableRequest));
  await act(async () => {
    await client.refetchQueries({ queryKey: mk.quote('688001.SH'), exact: true });
  });
  await waitFor(() => {
    expect(unavailableRequest).toHaveBeenCalledTimes(1);
    expect(client.getQueryData(mk.quote('688001.SH'))).toEqual(unavailable);
    expect(within(head).getByTestId('quote-gap-note')).toHaveAttribute('data-status', 'unavailable');
  });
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
  renderQuote();
  const tag = await screen.findByTestId('quote-stale-tag');
  const head = screen.getByTestId('stock-head');
  expect(head.querySelector('.q-price')).toHaveTextContent(/^86\.90$/);
  expect(head.querySelector('.sh-quote')).toHaveTextContent('(-1.81%)');
  expect(tag).toHaveTextContent(/^收盘价·10-30$/);
  expect(within(head).getByTestId('quote-gap-note')).toHaveTextContent('数据已过期（截至 2026-11-02 08:20）');
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it.each(['2026-10-30T07:00:00Z', '2026-10-29T23:00:00-08:00', '2026-10-30T16:30:00.000000+09:30'])(
  '收盘标签按北京时间取日期，独立于进程 TZ：%s', async (t) => {
    renderQuote({ t });
    expect(await screen.findByTestId('quote-stale-tag')).toHaveTextContent(/^收盘价·10-30$/);
  },
);

it('服务端过期行情的北京时间 07:30 保留行情时点，无收盘标签', async () => {
  renderQuote({ t: '2026-10-29T23:30:00Z' });
  const head = await screen.findByTestId('stock-head');
  expect(await within(head).findByText('2026-10-30 07:30')).toBeInTheDocument();
  expect(within(head).getByTestId('quote-gap-note')).toHaveAttribute('data-status', 'stale');
  expect(within(head).queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
});

it('心跳使 useQuote 盘中行情过期后保留过期标记和原时点，无收盘标签', async () => {
  const client = makeQueryClient(true);
  const key = mk.quote(STALE_QUOTE_EXAMPLE.item.security_code);
  const t = '2026-11-02T10:30:10+08:00';
  // FE-1：/quotes 不带阈值，个股缓存借聚合快照的 stale_threshold_s 计龄（缺聚合阈值时不做前端计龄，待裁）。
  client.setQueryData(['terminal', 'all'], { server_time: '2026-11-02T10:31:00+08:00', trade_date: '2026-11-02', session: 'morning', stale_threshold_s: 30, rows: [] });
  renderQuote({ data_status: 'fresh', t, data_as_of: '2026-11-02T10:30:11+08:00' }, client);
  const head = await screen.findByTestId('stock-head');
  expect(await within(head).findByText('2026-11-02 10:30:10')).toBeInTheDocument();
  expect(client.getQueryData(key)).toMatchObject({ t, data_status: 'fresh' });

  act(() => applyStreamEvent(client, { id: null, type: 'heartbeat', data: { at: '2026-11-02T10:31:00+08:00' } }));
  expect(client.getQueryData(key)).toMatchObject({ t, data_status: 'stale', quoteStaleByAge: true });
  expect(await within(head).findByTestId('quote-gap-note')).toHaveTextContent('数据已过期');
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
  ['快照时尚未到达的收盘时点', '2026-11-02T10:31:00+08:00', '2026-11-02T15:00:00+08:00', '2026-11-02 15:00'],
  // FE-2：data_as_of 不再作为采集证据，早于收盘也照常显示收盘标签。
  ['data_as_of 早于收盘', '2026-11-02T17:30:00+08:00', '2026-11-02T15:00:00+08:00', null, '2026-11-02T14:59:59+08:00'],
])('服务端过期行情的原时点、收盘标签和量额提示：%s', async (_scenario, snapshotAt, t, displayedTime, collectedAt = t) => {
  // /quotes 没有 session 或 server_time，固定收到快照的时间，按接口提供 stale 状态。
  vi.setSystemTime(new Date(snapshotAt));
  renderQuote({ t, data_as_of: collectedAt, data_status: 'stale' });
  const head = await screen.findByTestId('stock-head');
  expect(await within(head).findByText('已过期', { exact: true })).toBeInTheDocument();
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

it.each([
  { data_status: 'unavailable', price: null, change_pct: null, t: null, data_as_of: null },
  { data_status: 'unavailable' },
  { data_status: 'fresh' },
  { t: null },
] satisfies Partial<QuoteItem>[])('非 stale 或无收盘日时不显示标签：%j', async (overrides) => {
  renderQuote(overrides);
  const head = await screen.findByTestId('stock-head');
  await waitFor(() => expect(within(head).queryByText('行情加载中…')).not.toBeInTheDocument());
  expect(within(head).queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
});
