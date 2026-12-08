import { act, renderHook } from '@testing-library/react';
import { QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { qk, todayPollMs, useTerminal, useToday } from '../api/queries';
import type { TerminalResponse, TodayResponse } from '../api/types';
import { aggregateFixtureAsOf } from '../test/aggregateFixtureAsOf';
import { advance } from '../test/timing';
import { makeQueryClient } from './queryClient';
import { StreamPollingContext } from './streamContext';

const tradeDate = '2026-11-02';
const t = `${tradeDate}T10:00:00+08:00`;
const terminalKey = qk.terminal('all');

function snapshots(account_id: string, price: string) {
  const row = {
    security_code: '999991.SH',
    name: '虚构证券',
    quote: { price, change_pct: '0.00', amount: '100', t },
    data_status: 'fresh',
    data_as_of: t,
  };
  const clock = { account_id, trade_date: tradeDate, server_time: t, session: 'morning', stale_threshold_s: 30 };
  const rows = [row];
  const focus = { items: rows, more: false };
  return {
    terminal: { ...clock, rows, ...aggregateFixtureAsOf(rows) },
    today: { ...clock, focus, ...aggregateFixtureAsOf(focus.items) },
  };
}

function mountAggregates(polling: boolean) {
  const client = makeQueryClient(true);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <StreamPollingContext.Provider value={polling}>{children}</StreamPollingContext.Provider>
    </QueryClientProvider>
  );
  const view = renderHook(() => [useTerminal('all'), useToday()], { wrapper });
  const displayed = () => {
    const terminal = client.getQueryData<TerminalResponse>(terminalKey);
    const today = client.getQueryData<TodayResponse>(qk.today);
    return [
      [terminal?.account_id, terminal?.rows[0]?.quote?.price],
      [today?.account_id, today?.focus.items[0]?.quote?.price],
    ];
  };
  return { client, displayed, unmount: view.unmount };
}

function resource(url: RequestInfo | URL) {
  const path = new URL(String(url)).pathname;
  if (path === '/api/v1/terminal') return 'terminal';
  if (path === '/api/v1/today') return 'today';
  throw new Error(`意外请求 ${path}`);
}

it.each([304, 200])('rt03 账户 B 已写入两页后拒收账户 A 的迟到 HTTP %i', async status => {
  vi.useFakeTimers();
  const accountA = snapshots('fixture-a', '10.00');
  const accountB = snapshots('fixture-b', '20.00');
  const lateRequests: Array<{ path: string; etag: string | null }> = [];
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    const path = resource(url);
    const etag = new Headers(init?.headers).get('If-None-Match');
    if (!etag) return Response.json(accountA[path], { headers: { ETag: 'W/"fixture-a"' } });
    lateRequests.push({ path, etag });
    await pending;
    return status === 304 ? new Response(null, { status }) : Response.json(accountA[path]);
  });

  const { client, displayed, unmount } = mountAggregates(false);
  try {
    await advance(0);
    expect(displayed()).toEqual([['fixture-a', '10.00'], ['fixture-a', '10.00']]);
    const old = client.refetchQueries({}, { throwOnError: true });
    await advance(0);
    expect(lateRequests).toEqual([
      { path: 'terminal', etag: 'W/"fixture-a"' },
      { path: 'today', etag: 'W/"fixture-a"' },
    ]);
    act(() => {
      client.setQueryData(terminalKey, accountB.terminal);
      client.setQueryData(qk.today, accountB.today);
    });
    expect(displayed()).toEqual([['fixture-b', '20.00'], ['fixture-b', '20.00']]);
    await act(async () => {
      release();
      await old;
    });
    expect(displayed()).toEqual([['fixture-b', '20.00'], ['fixture-b', '20.00']]);
  } finally {
    release();
    unmount();
    client.clear();
  }
});

it('rt03 断线时两页连续三次条件请求相邻间隔至少 15 秒', async () => {
  vi.useFakeTimers();
  const original = snapshots('fixture-a', '10.00');
  const reads: Array<{ path: string; at: number; etag: string | null }> = [];
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    const path = resource(url);
    const etag = new Headers(init?.headers).get('If-None-Match');
    reads.push({ path, at: Date.now(), etag });
    return etag === null
      ? Response.json(original[path], { headers: { ETag: 'W/"fixture-a"' } })
      : new Response(null, { status: 304 });
  });

  const { client, displayed, unmount } = mountAggregates(true);
  try {
    await advance(0);
    await advance(3 * todayPollMs('morning'));
    for (const path of ['terminal', 'today']) {
      const requests = reads.filter(read => read.path === path);
      expect(requests.map(read => read.etag)).toEqual([null, 'W/"fixture-a"', 'W/"fixture-a"', 'W/"fixture-a"']);
      for (const [index, request] of requests.slice(1).entries()) {
        expect(request.at - requests[index].at).toBeGreaterThanOrEqual(15_000);
      }
    }
    expect(displayed()).toEqual([['fixture-a', '10.00'], ['fixture-a', '10.00']]);
  } finally {
    unmount();
    client.clear();
  }
});

afterEach(() => { vi.restoreAllMocks(); });
