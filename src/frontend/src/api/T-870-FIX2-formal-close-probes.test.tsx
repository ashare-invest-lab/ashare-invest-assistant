import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { PropsWithChildren } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { confirmSessionUser } from '../app/queryClient';
import { createStreamConsumer } from '../app/streamEvents';
import { qk, useTerminal, useToday } from './queries';
import type { StreamEventMap } from './streamTypes';
import type { CachedTerminalResponse, CachedTodayResponse } from './types';

const security = { security_code: '999991.SH', name: '虚构证券' };
const oldDay = '2026-11-02';
const newDay = '2026-11-03';
const closeTime = `${oldDay}T15:00:00+08:00`;
const closedServerTime = `${oldDay}T17:15:00+08:00`;
const emptyTime = '2026-11-02T16:00:10Z'; // 北京时间次日 00:00:10
const newPriceTime = `${newDay}T09:30:10+08:00`;
const etag = '"old-formal-close"';

type Path = '/terminal' | '/today';
type Snapshot = CachedTerminalResponse | CachedTodayResponse;

function snapshot(path: Path, session: 'closed' | 'morning') {
  const closed = session === 'closed';
  const t = closed ? closeTime : newPriceTime;
  const row = {
    ...security,
    quote: {
      price: closed ? '10.00' : '12.34',
      change_pct: '1.20',
      amount: '200',
      t,
      ...(closed && { formal_close_at: t }),
    },
    suggestion: null,
    data_status: closed ? 'stale' : 'fresh',
    data_as_of: t,
  };
  const envelope = {
    trade_date: closed ? oldDay : newDay,
    server_time: closed ? closedServerTime : newPriceTime,
    account_id: null,
    session,
    stale_threshold_s: 30,
    gaps: [],
  };
  return path === '/terminal'
    ? { ...envelope, rows: [row] }
    : { ...envelope, focus: { items: [row], more: false } };
}

let client: QueryClient;
beforeEach(() => {
  client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnMount: false } },
  });
  const owner = '00000000-0000-4000-8000-000000000001';
  client.setQueryData(qk.me, { id: owner });
  confirmSessionUser(client, owner);
  vi.setSystemTime(new Date(closedServerTime));
});

afterEach(() => {
  client.clear();
  vi.unstubAllGlobals();
});

const wrapper = ({ children }: PropsWithChildren) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;

for (const path of ['/terminal', '/today'] as const) {
  const key = path === '/terminal' ? qk.terminal('all') : qk.today;
  const useSnapshot: () => ReturnType<typeof useTerminal> | ReturnType<typeof useToday> =
    path === '/terminal' ? () => useTerminal('all') : useToday;
  const readSnapshot = () => client.getQueryData<Snapshot>(key);
  const readRow = () => {
    const cached = readSnapshot();
    return cached && ('rows' in cached ? cached.rows[0] : cached.focus.items[0]);
  };

  for (const status of [200, 304] as const) {
    // 会让每例失败的错误实现包括旧日正式终值整组优先，以及一律拒绝 HTTP。
    it.each([
      { when: '挂载期间收到空价', leftPage: false, fault: '旧日正式终值盖回旧价' },
      { when: '离页后收到空价', leftPage: true, fault: '非活跃 Query 不登记空价，或最后观察者离开即丢弃候选' },
    ])(`B2 ${path} HTTP ${status} $when（错误实现：$fault）`, async ({ leftPage }) => {
      const oldFinal = snapshot(path, 'closed');
      const fetchQuote = vi.fn<(url: string, init: RequestInit) => Promise<Response>>()
        .mockRejectedValue(new Error('意外的行情请求'))
        .mockResolvedValueOnce(Response.json(oldFinal, { headers: { ETag: etag } }))
        .mockResolvedValueOnce(status === 304 ? new Response(null, { status }) : Response.json(oldFinal))
        .mockResolvedValueOnce(Response.json(snapshot(path, 'morning')));
      vi.stubGlobal('fetch', fetchQuote);

      const mount = () => renderHook(useSnapshot, { wrapper });
      const first = mount();
      await waitFor(() => {
        expect(readSnapshot()).toMatchObject({ trade_date: oldDay, session: 'closed' });
        expect(readRow()).toMatchObject({
          quote: { price: '10.00', t: closeTime, formal_close_at: closeTime },
          data_as_of: closeTime,
        });
      });
      const findQuery = () => client.getQueryCache().find({ queryKey: key, exact: true });
      const query = findQuery()!;
      expect(query.getObserversCount()).toBe(1);
      if (leftPage) {
        first.unmount();
        expect(findQuery()).toBe(query);
        expect(query.getObserversCount()).toBe(0);
      }

      vi.setSystemTime(new Date(emptyTime));
      const consume = createStreamConsumer(client);
      const frame: StreamEventMap['quote'] = {
        data_as_of: emptyTime,
        items: [{ ...security, price: null, change_pct: '1.20', amount: '200', t: emptyTime }],
      };
      act(() => {
        expect(consume({ id: '1', event: 'quote', data: JSON.stringify(frame) })).toBe(true);
      });
      const emptyRow = { quote: { price: null, t: emptyTime }, data_as_of: emptyTime };
      expect(readRow()).toMatchObject(emptyRow);

      if (leftPage) {
        // 短暂返回再离页，让已登记的空价经过一次最后观察者退订。
        const revisit = mount();
        expect(findQuery()).toBe(query);
        expect(query.getObserversCount()).toBe(1);
        revisit.unmount();
        expect(findQuery()).toBe(query);
        expect(query.getObserversCount()).toBe(0);
        expect(fetchQuote).toHaveBeenCalledTimes(1);
      }

      const view = leftPage ? mount() : first;
      expect(findQuery()).toBe(query);
      await act(async () => {
        expect((await view.result.current.refetch()).isSuccess).toBe(true);
      });
      expect(query.state.fetchStatus).toBe('idle');
      expect(fetchQuote).toHaveBeenCalledTimes(2);
      expect(new Headers(fetchQuote.mock.calls[1][1].headers).get('If-None-Match')).toBe(etag);
      expect(readRow()).toMatchObject(emptyRow);
      expect(readRow()?.quote).not.toHaveProperty('formal_close_at');

      vi.setSystemTime(new Date(newPriceTime));
      await act(async () => {
        expect((await view.result.current.refetch()).isSuccess).toBe(true);
      });
      expect(fetchQuote.mock.calls.map(([url]) => new URL(url).pathname)).toEqual(Array(3).fill(`/api/v1${path}`));
      expect(readSnapshot()?.trade_date).toBe(newDay);
      expect(readRow()).toMatchObject({ quote: { price: '12.34', t: newPriceTime }, data_as_of: newPriceTime });
    });
  }
}
