import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter, Route, Routes } from 'react-router';
import { mk } from '../api/marketQueries';
import type { SecurityProfile } from '../api/marketTypes';
import type { QuoteItem } from '../api/types';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
import { applyStreamEvent } from '../app/streamEvents';
import { terminalQuoteDisplay } from '../features/terminal/terminalQuoteDisplay';
import { mockLoginAs } from '../mocks/session';
import { server } from '../mocks/server';
import { clock, code, empty, frame, heartbeat, quote, serveQuotes, t, utc } from '../test/f5Quote';
import { actOnQueryUpdate, waitForQueryCommit } from '../test/timing';
import { StockPage } from './stock/StockPage';

vi.mock('../components/charts/KlineChart', () => ({ KlineChart: () => <div /> }));
vi.mock('../components/charts/IntradayChart', () => ({ IntradayChart: () => <div /> }));
vi.mock('../components/charts/FundFlowChart', () => ({ FundFlowChart: () => <div /> }));

const key = mk.quote(code);
async function openStock(initial: QuoteItem, wallClock = clock) {
  vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(wallClock) });
  mockLoginAs('demo_user');
  const profile: SecurityProfile = {
    security_code: code, name: quote.name, type: 'stock', exchange: 'SH',
    board: null, list_date: null, list_date_basis: null, delist_date: null, listing_status: 'listed',
    risk_flag: null, former_names: [], code_history: [], master_as_of: t, attribution: '虚构主数据',
    industry: null, concepts: [], total_shares: null, float_shares: null, suspended: false, sources: [],
    data_status: 'fresh', data_as_of: null, gaps: [],
  };
  server.use(http.get('/api/v1/securities/' + code, () => HttpResponse.json(profile)));
  const api = serveQuotes([initial]);
  const client = makeQueryClient(true);
  const tree = (active: typeof client) => <AppProviders client={active}><MemoryRouter initialEntries={['/stocks/' + code]}>
    <Routes><Route path="/stocks/:code" element={<StockPage />} /></Routes>
  </MemoryRouter></AppProviders>;
  const view = render(tree(client));
  await waitForQueryCommit(client, mk.profile(code));
  await waitForQueryCommit(client, key);
  const head = screen.getByTestId('stock-head');
  return { client, api, head, rerender: (active: typeof client) => view.rerender(tree(active)), read: () => client.getQueryData<QuoteItem>(key)!,
    refetch: () => actOnQueryUpdate(() => client.refetchQueries({ queryKey: key, exact: true }, { throwOnError: true })) };
}

function expectHidden(head: HTMLElement) {
  const h = within(head);
  expect(head.querySelector('.q-price')).toHaveTextContent(/^—$/);
  expect(head.querySelector('.sh-quote > span.mono')).toHaveTextContent(/^—$/);
  for (const label of ['成交量', '成交额']) {
    expect(h.getByText(label, { selector: 'label' }).parentElement!.querySelector('b')).toHaveTextContent(/^—$/);
  }
  expect(h.queryByTestId('quote-stale-tag')).toBeNull();
  expect(head.querySelector('.sh-quote > .muted.small.mono')).toBeNull();
  const badge = h.getByTestId('data-status-tag');
  expect(badge).toHaveAccessibleDescription(/虚构行情缺口/);
  expect(badge).not.toHaveAccessibleDescription(/数据时间|截至|15:00/);
  expect(h.getByTestId('quote-gap-note')).not.toHaveTextContent(/数据时间|截至|15:00/);
  expect(h.getByTestId('gap-licence-link')).toHaveAttribute('href', '/settings/data-licence');
}

it('F5 304-1 无证帧、心跳、许可通知至 304 始终隐藏行情，304-3 新 200 双向整项替换', async () => {
  const baseline = empty('data_licence_unavailable');
  const { client, api, head, read, refetch } = await openStock(baseline);
  expectHidden(head);
  await actOnQueryUpdate(() => frame(client));
  const streamed = { ...baseline, name: '虚构证券新名', price: '11.00', change_pct: '1.0', amount: '100', t, data_as_of: t };
  expect(read()).toStrictEqual(streamed);
  expectHidden(head);
  const badge = within(head).getByTestId('data-status-tag');
  fireEvent.mouseEnter(badge);
  const hoverTip = await screen.findByRole('tooltip');
  expect(hoverTip).toHaveTextContent('虚构行情缺口');
  expect(hoverTip).not.toHaveTextContent(/数据时间|截至|15:00/);
  fireEvent.mouseLeave(badge);
  await waitFor(() => expect(badge).toHaveAttribute('aria-expanded', 'false'));
  fireEvent.keyDown(badge, { key: 'Enter' });
  expect(badge).toHaveAttribute('aria-expanded', 'true');
  const tip = await screen.findByRole('tooltip');
  expect(tip).toHaveTextContent('虚构行情缺口');
  expect(tip).not.toHaveTextContent(/数据时间|截至|15:00/);
  fireEvent.keyDown(badge, { key: 'Escape' });
  await actOnQueryUpdate(() => heartbeat(client));
  expect(read()).toStrictEqual(streamed);
  expectHidden(head);
  client.setQueryData(['me'], { data_licence_status: 'active' });
  await actOnQueryUpdate(() => applyStreamEvent(client, {
    type: 'data_licence', id: null, data: { at: clock, status: 'active', verification_id: null, last_error_code: null },
  }));
  expect(client.getQueryState(['me'])?.isInvalidated).toBe(true);
  expect(read()).toStrictEqual(streamed);
  expectHidden(head);
  await refetch();
  expect(read()).toStrictEqual(baseline);
  expectHidden(head);
  // 恢复前再插入较新 SSE，许可转换仍由新 200 整项接管。
  await actOnQueryUpdate(() => frame(client, { t: '2026-11-02T15:00:01+08:00' }));
  api.publish([quote]);
  await refetch();
  expect(read()).toStrictEqual(quote);
  expect(head.querySelector('.q-price')).toHaveTextContent(/^10\.00$/);
  expect(within(head).getByTestId('quote-stale-tag')).toHaveTextContent('收盘价·11-02');
  await actOnQueryUpdate(() => frame(client));
  expect(head.querySelector('.q-price')).toHaveTextContent(/^11\.00$/);
  api.publish([baseline]);
  await refetch();
  expect(read()).toStrictEqual(baseline);
  expectHidden(head);
  expect(api.requests.map(r => r.status)).toEqual([200, 304, 200, 200]);
});

it('F5 Y2 清证后重放、心跳和留缓存 304 延续隐藏；等值新 200 恢复 K5 标签', async () => {
  const initial = { ...quote, formal_close_at: t };
  const { client, api, head, read, refetch } = await openStock(initial);
  const tag = () => within(head).queryByTestId('quote-stale-tag');
  expect(tag()).toHaveTextContent('收盘价·11-02');
  await actOnQueryUpdate(() => frame(client));
  expect(tag()).toBeNull();
  await actOnQueryUpdate(() => frame(client, { price: '11' }));
  expect(tag()).toBeNull();
  await actOnQueryUpdate(() => heartbeat(client));
  await refetch();
  expect(tag()).toBeNull();
  expect(read()).not.toHaveProperty('formal_close_at');
  expect(head).not.toHaveTextContent('收盘价回退，无成交量/额');
  api.publish([{ ...read() }]);
  await refetch();
  expect(tag()).toHaveTextContent('收盘价·11-02');
  // 新实体本来没有证据键，此次变价没有删键，继续走 K5 的正常判定。
  await actOnQueryUpdate(() => frame(client, { price: '12.34' }));
  expect(head.querySelector('.q-price')).toHaveTextContent(/^12\.34$/);
  expect(tag()).toHaveTextContent('收盘价·11-02');
});

it('F5 304-2 持证缺行情后页面并呈 SSE 价格、合并截至和 unavailable 缺口', async () => {
  const baseline = empty('no_source');
  const { client, head, read, refetch } = await openStock(baseline);
  expect(head.querySelector('.q-price')).toHaveTextContent(/^—$/);
  await actOnQueryUpdate(() => frame(client));
  await refetch();
  expect(head.querySelector('.q-price')).toHaveTextContent(/^11\.00$/);
  const h = within(head);
  expect(h.getByTestId('data-status-tag')).toHaveAccessibleDescription(/数据时间 2026-11-02 15:00/);
  expect(h.getByTestId('quote-gap-note')).toHaveAttribute('data-status', 'unavailable');
  expect(h.getByTestId('quote-gap-note')).toHaveTextContent('虚构行情缺口');
  expect(read().gaps).toStrictEqual(baseline.gaps);
});

it('F5 fix1 较旧报价败选后，页面重渲染仍抑制已清证价格的收盘标签', async () => {
  const initial = { ...quote, formal_close_at: t };
  const { client, head, read, rerender } = await openStock(initial);
  await actOnQueryUpdate(() => frame(client));
  const streamed = read();
  expect(within(head).queryByTestId('quote-stale-tag')).toBeNull();
  await actOnQueryUpdate(() => { client.setQueryData(key, { ...quote, t: '2026-11-02T14:59:59+08:00' }); });
  expect(read()).toBe(streamed);
  rerender(client);
  expect(head.querySelector('.q-price')).toHaveTextContent(/^11\.00$/);
  expect(within(head).queryByTestId('quote-stale-tag')).toBeNull();
});

it('F5 fix1 原地更换 Provider 并交付甲的旧 304 后，页面只展示乙的报价和标签', async () => {
  const initial = { ...quote, formal_close_at: t };
  const { client, head, read, rerender } = await openStock(initial);
  await actOnQueryUpdate(() => frame(client));
  const streamed = read();
  expect(within(head).queryByTestId('quote-stale-tag')).toBeNull();
  const second = makeQueryClient(true);
  const next = { ...quote, price: '22.00' };
  second.setQueryData(key, next);
  second.setQueryData(mk.profile(code), client.getQueryData(mk.profile(code)));
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const entered = vi.fn();
  server.use(http.get('/api/v1/quotes', async ({ request }) => {
    entered(request.headers.get('If-None-Match'));
    await gate;
    return new HttpResponse(null, { status: 304 });
  }));
  const pending = client.refetchQueries({ queryKey: key, exact: true });
  const checkSecond = () => {
    const currentHead = screen.getByTestId('stock-head');
    expect(currentHead.querySelector('.q-price')).toHaveTextContent(/^22\.00$/);
    expect(within(currentHead).getByTestId('quote-stale-tag')).toHaveTextContent('收盘价·11-02');
    expect(second.getQueryData(key)).toStrictEqual(next);
    expect(read()).toStrictEqual(streamed);
  };
  try {
    await waitFor(() => expect(entered).toHaveBeenCalledWith('"f5-1"'));
    rerender(second);
    checkSecond();
  } finally {
    release();
    await actOnQueryUpdate(() => pending);
  }
  checkSecond();
});

it('F5 fix1 原本无证据键的收盘价经次日上午心跳计龄后仍显示收盘标签', async () => {
  const { client, head, read } = await openStock({ ...quote, data_status: 'fresh' });
  expect(read().data_status).toBe('fresh');
  const next = '2026-11-03T10:00:00+08:00';
  vi.setSystemTime(new Date(next));
  client.setQueryData(['terminal', 'all'], {
    server_time: next, session: 'morning', trade_date: '2026-11-03', stale_threshold_s: 30, rows: [],
  });
  await actOnQueryUpdate(() => applyStreamEvent(client, {
    type: 'heartbeat', id: null, data: { at: next },
  }, Date.parse(next)));
  expect(read().data_status).toBe('stale');
  expect(read().t).toBe(t);
  expect(within(head).getByTestId('quote-stale-tag')).toHaveTextContent('收盘价·11-02');
});

it.each([
  ['当日盘后', clock, 'closed', t, true],
  ['次日盘前', '2026-11-03T08:20:00+08:00', 'pre_open', utc, false],
] as const)('F5 条二 %s，个股与聚合均不为同原串快照贴收盘签', async (_, now, session, stamp, pending) => {
  const item = { ...quote, price: '10.00', t: stamp, data_as_of: stamp, closing_snapshot_at: stamp, volume: null, amount: null };
  const { head } = await openStock(item, now);
  const aggregate = terminalQuoteDisplay({ quote: item, data_status: item.data_status }, { now, session, tradeDate: now.slice(0, 10) });
  expect(aggregate.pendingClose).toBe(pending);
  expect(aggregate.closeTag).toBeNull();
  expect(within(head).queryByTestId('quote-stale-tag')?.textContent ?? null).toBe(aggregate.closeTag);
  expect(head.querySelector('.q-price')).toHaveTextContent(/^10\.00$/);
  expect(head.querySelector('.sh-quote > .muted.small.mono')).toHaveTextContent('2026-11-02 15:00');
  for (const label of ['成交量', '成交额']) {
    const stat = within(head).getByText(label, { selector: 'label' }).parentElement!;
    expect(within(stat).getByRole('button')).toHaveAccessibleDescription('暂无数据');
  }
});

it.each([
  ['合法但较早的证据', t, { closing_snapshot_at: '2026-11-02T14:59:59+08:00' }, '11-02'],
  ['东八区报价、UTC 证据', t, { closing_snapshot_at: utc }, '11-02'],
  ['UTC 报价、东八区证据', utc, { closing_snapshot_at: t }, '11-02'],
  ['K5 无证据键', '2026-10-30T15:00:00+08:00', {}, '10-30'],
] as const)('F5 条二 %s，证据未匹配时保留个股 K5 回退', async (_, stamp, evidence, date) => {
  const item = { ...quote, price: '10.00', t: stamp, data_as_of: stamp, ...evidence };
  const { head } = await openStock(item);
  const freshness = { now: clock, session: 'closed', tradeDate: '2026-11-02' };
  const row = { quote: item, data_status: item.data_status };
  expect(terminalQuoteDisplay(row, freshness).pendingClose).toBe(false);
  expect(terminalQuoteDisplay(row, freshness).closeTag).toBeNull();
  // 同一输入缺正式行证据时两端有已知差异。正式日线在聚合中另带 formal_close_at。
  const formal = terminalQuoteDisplay({ ...row, quote: { ...item, formal_close_at: stamp } }, freshness);
  expect(formal.closeTag).toBe(`收盘价·${date}`);
  expect(within(head).getByTestId('quote-stale-tag').textContent).toBe(formal.closeTag);
});

it('F5 条二 15:00 空价、空 gaps 时个股与聚合空行情均无收盘签', async () => {
  const item = { ...quote, price: null };
  const { head } = await openStock(item);
  const aggregate = terminalQuoteDisplay({ quote: null, data_status: item.data_status }, { now: clock });
  expect(aggregate.closeTag).toBeNull();
  expect(head.querySelector('.q-price')).toHaveTextContent(/^—$/);
  expect(within(head).queryByTestId('quote-stale-tag')?.textContent ?? null).toBe(aggregate.closeTag);
});

it('F5 条二 15:00 快照经同 t 等值 SSE 重放和迟到 304 后仍无收盘签', async () => {
  const initial = { ...quote, closing_snapshot_at: t };
  const { head, client, read } = await openStock(initial);
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const entered = vi.fn();
  server.use(http.get('/api/v1/quotes', async ({ request }) => {
    entered(request.headers.get('If-None-Match'));
    await gate;
    return new HttpResponse(null, { status: 304 });
  }));
  const pending = client.refetchQueries({ queryKey: key, exact: true }, { throwOnError: true });
  const expectReplay = () => {
    expect(read()).toStrictEqual({ ...initial, name: '虚构证券新名' });
    expect(within(head).queryByTestId('quote-stale-tag')).toBeNull();
  };
  try {
    await waitFor(() => expect(entered).toHaveBeenCalledWith('"f5-1"'));
    await actOnQueryUpdate(() => frame(client, { price: '10' }));
    expectReplay();
  } finally {
    release();
    await actOnQueryUpdate(() => pending);
  }
  expectReplay();
});
