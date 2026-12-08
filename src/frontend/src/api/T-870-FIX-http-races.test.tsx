import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { PropsWithChildren } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { confirmSessionUser } from '../app/queryClient';
import { createStreamConsumer } from '../app/streamEvents';
import { mk, useQuote } from './marketQueries';
import { qk, useTerminal, useToday } from './queries';
import type { CachedTerminalResponse, CachedTodayResponse, QuoteItem } from './types';

const security = { security_code: '999991.SH', name: '虚构证券' };
const day = '2026-11-02';
const priorTime = `${day}T14:59:59+08:00`;
const timedQuote = { price: '10.00', change_pct: '1.20', amount: '200', t: priorTime };
const emptyQuote: QuoteItem = {
  ...security, price: null, change_pct: null, amount: null, volume: null, t: null, data_as_of: null,
  data_status: 'unavailable', gaps: [{ key: 'quotes', reason: 'not_yet_published', message: '虚构空态' }],
};
const oldStock: QuoteItem = {
  ...security, ...timedQuote, volume: '600', data_as_of: priorTime, data_status: 'stale', gaps: [],
};

let client: QueryClient;
beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  const owner = '00000000-0000-4000-8000-000000000001';
  client.setQueryData(qk.me, { id: owner });
  confirmSessionUser(client, owner);
});
afterEach(() => {
  client.clear();
  vi.unstubAllGlobals();
});

const wrapper = ({ children }: PropsWithChildren) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
const nullPrice = (t: string) => ({ ...security, ...timedQuote, price: null, t });
function pushEmpty(t: string) {
  vi.setSystemTime(new Date(t));
  const consume = createStreamConsumer(client);
  act(() => {
    expect(consume({ id: '1', event: 'quote', data: JSON.stringify({ data_as_of: t, items: [nullPrice(t)] }) })).toBe(true);
  });
}

function serveDelayed(path: string, baseline: unknown, status: 200 | 304, nextEntity: unknown) {
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  const fetchQuote = vi.fn(async (url: string, init: RequestInit) => {
    expect(new URL(url).pathname).toBe('/api/v1/' + path);
    if (fetchQuote.mock.calls.length === 1) return Response.json(baseline, { headers: { ETag: '"initial-870"' } });
    expect(new Headers(init.headers).get('If-None-Match')).toBe('"initial-870"');
    await pending;
    return status === 304 ? new Response(null, { status }) : Response.json(nextEntity);
  });
  vi.stubGlobal('fetch', fetchQuote);
  return { fetchQuote, release };
}

function aggregate(path: 'terminal' | 'today', tradeDate = day, t = priorTime) {
  const row = { ...security, quote: { ...timedQuote, t }, suggestion: null, data_status: 'stale', data_as_of: t };
  const shell = { trade_date: tradeDate, server_time: t, account_id: null, session: 'afternoon', stale_threshold_s: 30, gaps: [] };
  return path === 'terminal' ? { ...shell, rows: [row] } : { ...shell, focus: { items: [row], more: false } };
}

const boundaries = [
  ['北京午夜', `${day}T23:59:50+08:00`, '2026-11-03T00:00:10+08:00'],
  ['北京开盘', '2026-11-03T09:29:50+08:00', '2026-11-03T01:30:10Z'],
] as const;

for (const path of ['terminal', 'today'] as const) {
  const key = path === 'terminal' ? qk.terminal('all') : qk.today;
  const useSnapshot: () => ReturnType<typeof useTerminal> | ReturnType<typeof useToday> =
    path === 'terminal' ? () => useTerminal('all') : useToday;
  const cachedSnapshot = () => client.getQueryData<CachedTerminalResponse | CachedTodayResponse>(key);
  const cachedRow = () => {
    const snapshot = cachedSnapshot();
    return snapshot && ('rows' in snapshot ? snapshot.rows[0] : snapshot.focus.items[0]);
  };

  for (const status of [200, 304] as const) {
    it.each(boundaries)(`B2 /${path} 在%s接收空价后保留遮蔽，旧日 HTTP ${status}`, async (_label, before, t) => {
      vi.setSystemTime(new Date(before));
      const shell = aggregate(path);
      const net = serveDelayed(path, shell, status, shell);
      const { result } = renderHook(useSnapshot, { wrapper });
      await waitFor(() => expect(cachedRow()?.quote?.price).toBe(timedQuote.price));
      try {
        let refresh!: ReturnType<typeof result.current.refetch>;
        act(() => { refresh = result.current.refetch(); });
        await waitFor(() => expect(net.fetchQuote).toHaveBeenCalledTimes(2));
        pushEmpty(t);
        expect(cachedRow()).toMatchObject({ quote: { price: null, t }, data_status: 'stale', data_as_of: t });
        await act(async () => {
          net.release();
          expect((await refresh).isSuccess).toBe(true);
        });
        expect(cachedSnapshot()?.trade_date).toBe(day);
        expect(cachedRow()).toMatchObject({ quote: { price: null, t }, data_status: 'stale', data_as_of: t });
        // 旧外壳提交后，同账户的新交易日仍可采用匹配北京日的空价候选。
        const olderOnNewDay = new Date(Date.parse(t) - 1000).toISOString();
        net.fetchQuote.mockResolvedValueOnce(Response.json(aggregate(path, '2026-11-03', olderOnNewDay)));
        await act(async () => {
          expect((await result.current.refetch()).isSuccess).toBe(true);
        });
        expect(cachedSnapshot()?.trade_date).toBe('2026-11-03');
        expect(cachedRow()).toMatchObject({ quote: { price: null, t }, data_as_of: t });
      } finally {
        net.release();
      }
    });
  }
}

it.each([
  { order: '请求前', status: 200 },
  { order: '请求中', status: 200 },
  { order: '请求前', status: 304 },
  { order: '请求中', status: 304 },
] as const)('B3 空价在$order到达，后续 HTTP $status 保留空价', async ({ order, status }) => {
  const t = `${day}T15:00:20+08:00`;
  vi.setSystemTime(new Date(t));
  const net = serveDelayed('quotes', { items: [emptyQuote] }, status, { items: [oldStock] });
  const { result } = renderHook(() => useQuote(security.security_code), { wrapper });
  await waitFor(() => expect(result.current.data).toEqual(emptyQuote));
  try {
    if (order === '请求前') pushEmpty(t);
    let refresh!: ReturnType<typeof result.current.refetch>;
    act(() => { refresh = result.current.refetch(); });
    await waitFor(() => expect(net.fetchQuote).toHaveBeenCalledTimes(2));
    if (order === '请求中') pushEmpty(t);
    const key = mk.quote(security.security_code);
    const expected = { price: null, t, data_as_of: t, data_status: 'unavailable', gaps: emptyQuote.gaps };
    expect(client.getQueryData(key)).toMatchObject(expected);
    await act(async () => {
      net.release();
      expect((await refresh).isSuccess).toBe(true);
    });
    expect(client.getQueryData(key)).toMatchObject(expected);
  } finally {
    net.release();
  }
});

it.each([
  { label: '同刻', t: priorTime },
  { label: '较新带证', t: `${day}T15:15:00+08:00`, closing_snapshot_at: `${day}T15:15:00+08:00` },
])('B3 空价先到，$label HTTP 200 仍能更新个股缓存', async ({ label, t, closing_snapshot_at }) => {
  const emptyTime = label === '同刻' ? t : `${day}T15:00:20+08:00`;
  const incoming = { ...oldStock, t, data_as_of: t, closing_snapshot_at };
  const net = serveDelayed('quotes', { items: [emptyQuote] }, 200, { items: [incoming] });
  const { result } = renderHook(() => useQuote(security.security_code), { wrapper });
  await waitFor(() => expect(result.current.data).toEqual(emptyQuote));
  try {
    pushEmpty(emptyTime);
    await act(async () => {
      net.release();
      expect((await result.current.refetch()).isSuccess).toBe(true);
    });
    const cached = client.getQueryData(mk.quote(security.security_code));
    expect(cached).toMatchObject({ price: incoming.price, t, data_as_of: t });
    if (closing_snapshot_at) expect(cached).toHaveProperty('closing_snapshot_at', closing_snapshot_at);
    else expect(cached).not.toHaveProperty('closing_snapshot_at');
  } finally {
    net.release();
  }
});
