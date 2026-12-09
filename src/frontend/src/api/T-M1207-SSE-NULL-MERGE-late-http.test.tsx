// 编排者 2026-12-08 授权新增（T-M1207-SSE-NULL-MERGE-MAIN，裁定「附带第 4 项」），非测试席文件。
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { PropsWithChildren } from 'react';
import { createElement } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { clearEtagCache } from './client';
import * as marketQueries from './marketQueries';
import { qk, useTerminal, useToday } from './queries';
import type { CachedTerminalResponse, CachedTodayResponse, Gap, QuoteItem } from './types';
import { confirmSessionUser } from '../app/queryClient';
import { createStreamConsumer } from '../app/streamEvents';
import { quoteDecimalsEqual } from '../lib/quoteDecimal';
import { sameQuote } from '../lib/quoteIdentity';

// 所有证券、响应与会话标识均为虚构夹具。fetch 全部由本文件处理。
const code = '999991.SH';
const day = '2026-11-02';
const t = day + 'T15:00:00+08:00';
const utc = day + 'T07:00:00Z';
const wall = day + 'T16:30:00+08:00';
const originalEtag = '"probe-old"';
const oldValues = { price: '10.00', change_pct: '1.20', amount: '200', t };
const evidence = { closing_snapshot_at: t, formal_close_at: t };
const pending: Gap = { key: 'quotes.close_pending', reason: 'not_yet_published', message: '待正式终值' };
const volumeGap: Gap = { key: 'quotes.volume', reason: 'no_source', message: '虚构来源缺口' };
const otherGap: Gap = { key: 'quotes.pre_close', reason: 'no_source', message: '虚构字段缺口' };
const unavailableGap: Gap = { key: 'quotes', reason: 'no_source', message: '虚构空态' };
const symbol = { security_code: code, name: '虚构证券' };
const stock = {
  ...symbol, ...oldValues, ...evidence, data_status: 'stale', data_as_of: t, volume: '600',
  gaps: [pending, volumeGap, pending, otherGap],
} satisfies QuoteItem & { formal_close_at: string };
const empty = {
  ...symbol, price: null, change_pct: null, amount: null, t: null, data_as_of: null,
  volume: null, data_status: 'unavailable', gaps: [unavailableGap],
} satisfies QuoteItem;
const patch = { ...symbol, name: '虚构证券 SSE', ...oldValues, price: null };
const laterPatch = { ...patch, t: day + 'T15:00:20+08:00' };
const quoteKey = marketQueries.mk.quote(code);

let client: QueryClient;
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(wall) });
  client = new QueryClient({ defaultOptions: {
    queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false },
  } });
  const owner = '00000000-0000-4000-8000-000000000001';
  client.setQueryData(['me'], { id: owner, data_licence_status: 'active' });
  confirmSessionUser(client, owner);
});
afterEach(() => {
  cleanup();
  client.clear();
  clearEtagCache();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const wrapper = ({ children }: PropsWithChildren) => createElement(QueryClientProvider, { client }, children);
const quoteMessage = (id: string | null, item = patch) => ({
  id, event: 'quote', data: JSON.stringify({ data_as_of: item.t, items: [item] }),
});

function serveLate(path: string, initial: unknown, status: 200 | 304, late: unknown) {
  let open!: () => void;
  const gate = new Promise<void>(resolve => { open = resolve; });
  const requests: Array<{ status: number; etag: string | null }> = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    expect(init.method).toBe('GET');
    expect(new URL(url).pathname).toBe('/api/v1/' + path);
    const first = requests.length === 0;
    expect(requests.length).toBeLessThan(2);
    requests.push({ status: first ? 200 : status, etag: new Headers(init.headers).get('If-None-Match') });
    if (first) return Response.json(initial, { headers: { ETag: originalEtag } });
    await gate;
    if (status === 304) return new Response(null, { status });
    return Response.json(late, { headers: { ETag: '"probe-next"' } });
  }));
  return { open, requests };
}

function expectCleared(quote: unknown, phase: string, expected = patch) {
  const { price, change_pct, amount, t } = expected;
  expect.soft(quote, phase).toMatchObject({ price, change_pct, amount, t });
  expect.soft(quote, phase).not.toHaveProperty('closing_snapshot_at');
  expect.soft(quote, phase).not.toHaveProperty('formal_close_at');
}

it.each([
  { name: 'A /quotes 迟到 200：已有价', initial: stock, status: 200, item: patch },
  { name: 'A /quotes 迟到 200：持证 unavailable 空态、同刻旧实体', initial: empty, status: 200, item: patch },
  { name: 'A /quotes 迟到 200：持证 unavailable 空态、严格较早旧实体', initial: empty, status: 200, item: laterPatch },
  { name: 'B /quotes 迟到 304：复用已有价实体', initial: stock, status: 304, item: patch },
  { name: 'B /quotes 迟到 304：复用持证 unavailable 空实体', initial: empty, status: 304, item: patch },
] as const)('$name', async ({ initial, status, item }) => {
  const net = serveLate('quotes', { items: [initial] }, status, { items: [stock] });
  const { result } = renderHook(() => marketQueries.useQuote(code), { wrapper });
  try {
    await waitFor(() => expect(result.current.data).toStrictEqual(initial));
    let refresh!: ReturnType<typeof result.current.refetch>;
    act(() => { refresh = result.current.refetch(); });
    await waitFor(() => expect(net.requests).toStrictEqual([
      { status: 200, etag: null }, { status, etag: originalEtag },
    ]));

    const consume = createStreamConsumer(client);
    act(() => { expect(consume(quoteMessage('1', item))).toBe(true); });
    const gaps = initial === stock ? [volumeGap, otherGap] : [unavailableGap];
    const check = (phase: string) => {
      const actual = client.getQueryData<QuoteItem>(quoteKey);
      expectCleared(actual, phase, item);
      expect.soft(actual, phase).toMatchObject({
        security_code: code, name: item.name, data_status: initial.data_status, data_as_of: item.t,
        volume: initial.volume, gaps,
      });
    };
    check('SSE 已提交');
    await act(async () => {
      net.open();
      expect((await refresh).isSuccess).toBe(true);
    });
    check('HTTP 已提交');
  } finally {
    net.open();
  }
});

const row = {
  ...symbol, quote: { ...oldValues, ...evidence }, data_status: 'stale', data_as_of: t,
  security_type: 'stock', in_watchlist: true, focus: true, holding: null, suggestion: null,
  active_reason_count: 0, max_risk_level: null,
} as const;

function aggregate(path: 'terminal' | 'today', final = false) {
  // 基线是盘中外壳，formal_close_at 字段无法在此外壳确认为正式终值。
  const shared = {
    account_id: null, server_time: final ? wall : day + 'T14:59:59+08:00', trade_date: day,
    session: final ? 'closed' : 'afternoon', stale_threshold_s: 30, gaps: [],
  };
  return path === 'terminal'
    ? { ...shared, rows: [row] }
    : { ...shared, focus: { items: [row], more: false } };
}

it.each([
  { path: 'terminal', status: 200, final: false },
  { path: 'terminal', status: 304, final: false },
  { path: 'today', status: 200, final: false },
  { path: 'today', status: 304, final: false },
  { path: 'terminal', status: 200, final: true },
  { path: 'today', status: 200, final: true },
] as const)('C /$path 迟到 $status，可信正式终值=$final', async ({ path, status, final }) => {
  const initial = aggregate(path);
  const net = serveLate(path, initial, status, aggregate(path, final));
  const terminal = path === 'terminal';
  const key = terminal ? qk.terminal('all') : qk.today;
  const useSnapshot: () => ReturnType<typeof useTerminal> | ReturnType<typeof useToday> =
    terminal ? () => useTerminal('all') : useToday;
  const { result } = renderHook(useSnapshot, { wrapper });
  const cachedRow = () => {
    const current = client.getQueryData<CachedTerminalResponse | CachedTodayResponse>(key);
    return current && ('rows' in current ? current.rows[0] : current.focus.items[0]);
  };
  try {
    await waitFor(() => expect(cachedRow()?.quote).toStrictEqual(row.quote));
    let refresh!: ReturnType<typeof result.current.refetch>;
    act(() => { refresh = result.current.refetch(); });
    await waitFor(() => expect(net.requests).toStrictEqual([
      { status: 200, etag: null }, { status, etag: originalEtag },
    ]));

    const consume = createStreamConsumer(client);
    act(() => { expect(consume(quoteMessage('1'))).toBe(true); });
    expectCleared(cachedRow()?.quote, 'SSE 已提交');
    await act(async () => {
      net.open();
      expect((await refresh).isSuccess).toBe(true);
    });
    if (final) expect(cachedRow()?.quote).toStrictEqual(row.quote);
    else expectCleared(cachedRow()?.quote, 'HTTP 已提交');
    expect(cachedRow()?.data_as_of).toBe(t);
  } finally {
    net.open();
  }
});

it('D quoteDecimalsEqual 对空价返回 false，编号不同的同瞬时空价重发不增加传输变动且仍清证', () => {
  expect(quoteDecimalsEqual(patch, { ...patch })).toBe(false);
  const replay = { ...patch, t: utc, change_pct: '1.2', amount: '200.0' };
  expect(sameQuote(patch, replay)).toBe(true);
  expect(sameQuote(patch, { ...replay, price: '0' })).toBe(false);
  expect(sameQuote(patch, { ...replay, amount: '201' })).toBe(false);
  const record = vi.spyOn(marketQueries, 'recordStreamQuoteChange');
  client.setQueryData(quoteKey, stock);
  client.setQueryData(qk.terminal('all'), aggregate('terminal'));
  client.setQueryData(qk.today, aggregate('today'));
  const consume = createStreamConsumer(client);
  expect(consume(quoteMessage('1'))).toBe(true);
  expect(record).toHaveBeenCalledTimes(1);

  const first = client.getQueryData<QuoteItem>(quoteKey)!;
  client.setQueryData(quoteKey, { ...first, ...evidence, gaps: [pending, ...first.gaps, pending] });
  expect(consume(quoteMessage('2', replay))).toBe(true);
  expectCleared(client.getQueryData(quoteKey), '同瞬时另一原串重发');
  expect(client.getQueryData(quoteKey)).toMatchObject({ gaps: [volumeGap, otherGap] });
  expect(record).toHaveBeenCalledTimes(1);
  expect(consume(quoteMessage('3', { ...patch, amount: '201' }))).toBe(true);
  expect(record).toHaveBeenCalledTimes(2);
});
