import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { createElement } from 'react';
import * as api from '../api/client';
import { mk, useQuote } from '../api/marketQueries';
import type { StreamQuoteItem } from '../api/streamTypes';
import type { QuoteItem, TerminalResponse, TerminalRow, TodayResponse } from '../api/types';
import { startEventStream } from '../lib/eventStream';
import { server } from '../mocks/server';
import { advance, fakeClock } from '../test/timing';
import { applyStreamEvent, createStreamConsumer } from './streamEvents';

const earlier: StreamQuoteItem = {
  security_code: '999991.SH', name: '虚构证券甲', price: '12.34', change_pct: '1.20', amount: '5678',
  t: '2026-11-02T10:30:10+08:00',
};
const later: StreamQuoteItem = {
  security_code: '999992.SH', name: '虚构证券乙', price: '23.45', change_pct: '2.30', amount: '6789',
  t: '2026-11-02T10:30:20+08:00',
};
const initialTime = '2026-11-02T10:30:00+08:00';
const terminalKey = ['terminal', 'all'];
const terminalSnapshot = {
  account_id: null, server_time: later.t, trade_date: '2026-11-02', session: 'morning',
  account: null, rows: [], truncated: false, unread_notifications: 0,
} satisfies TerminalResponse;

function seedQuote(client: QueryClient, item: StreamQuoteItem) {
  const quote: QuoteItem = {
    ...item, price: '10.00', volume: '100', t: initialTime, data_as_of: initialTime, data_status: 'fresh', gaps: [],
  };
  client.setQueryData(['quotes', item.security_code], quote);
  return quote;
}

it('M1206-RT-02 个股使用各自行情时点，聚合保留帧级时点，旧帧不回退', () => {
  const client = new QueryClient();
  const items = [earlier, later];
  const rows = items.map((item): TerminalRow => {
    const { security_code, name, data_status, data_as_of } = seedQuote(client, item);
    return {
      security_code, name, data_status, data_as_of,
      quote: { price: '10.00', change_pct: null, amount: null, t: initialTime },
      security_type: 'stock', in_watchlist: true, focus: true, holding: null, suggestion: null,
      active_reason_count: 0, max_risk_level: null,
    };
  });
  client.setQueryData<TerminalResponse>(terminalKey, { ...terminalSnapshot, rows, stale_threshold_s: 30 });
  const todayKey = ['today'];
  type TodayFocusSnapshot = Pick<TodayResponse, 'server_time' | 'trade_date' | 'session' | 'stale_threshold_s' | 'focus'>;
  client.setQueryData<TodayFocusSnapshot>(todayKey, {
    server_time: terminalSnapshot.server_time, trade_date: terminalSnapshot.trade_date, session: terminalSnapshot.session,
    stale_threshold_s: 30, focus: { items: rows, more: false },
  });

  const expectCurrentQuotes = () => {
    const aggregateRows = items.map(({ security_code, price, t }) => ({
      security_code, quote: { price, t }, data_as_of: earlier.t,
    }));
    expect(client.getQueryData<TerminalResponse>(terminalKey)?.rows).toMatchObject(aggregateRows);
    expect(client.getQueryData<TodayFocusSnapshot>(todayKey)?.focus.items).toMatchObject(aggregateRows);
    for (const { security_code, price, t } of items) {
      expect(client.getQueryData(['quotes', security_code])).toMatchObject({ security_code, price, t, data_as_of: t });
    }
  };
  applyStreamEvent(client, { id: '2', type: 'quote', data: { items, data_as_of: earlier.t } });
  expectCurrentQuotes();

  const oldFrame = [
    { ...earlier, price: '8.00', t: '2026-11-02T10:30:05+08:00' },
    { ...later, price: '9.00', t: '2026-11-02T10:30:15+08:00' },
  ];
  applyStreamEvent(client, { id: '1', type: 'quote', data: { items: oldFrame, data_as_of: oldFrame[0].t } });
  expectCurrentQuotes();
});

describe('M1206-RT-02 个股报价轮询', () => {
  const initial: QuoteItem = {
    ...earlier, price: '10.00', volume: '100', t: initialTime, data_as_of: initialTime, data_status: 'fresh', gaps: [],
  };
  const streamed: QuoteItem = { ...initial, ...earlier, data_as_of: earlier.t };
  const newer: QuoteItem = { ...streamed, price: '13.00', t: later.t, data_as_of: later.t };
  const unavailable: QuoteItem = {
    ...initial, price: null, change_pct: null, volume: null, amount: null, t: null, data_as_of: null,
    data_status: 'unavailable', gaps: [{ key: 'quotes', reason: 'data_licence_unavailable', message: '本人数据证书不可用' }],
  };
  const sameTime: QuoteItem = { ...streamed, price: '12.35' };

  afterEach(() => vi.restoreAllMocks());

  it.each([
    { scenario: '304 复用旧响应体时保留 SSE 报价', incoming: initial, expected: streamed },
    { scenario: '200 返回更晚时点时采用 HTTP 报价', incoming: newer, expected: newer },
    { scenario: '200 返回证书不可用且 t 为 null 时采用 HTTP 项', incoming: unavailable, expected: unavailable },
    { scenario: '200 返回相同时点时采用 HTTP 报价', incoming: sameTime, expected: sameTime },
  ])('$scenario', async ({ incoming, expected }) => {
    fakeClock();
    const client = new QueryClient();
    const code = initial.security_code;
    const key = mk.quote(code);
    const get = vi.spyOn(api, 'apiGet')
      .mockResolvedValueOnce({ items: [initial] })
      .mockResolvedValueOnce({ items: [incoming] });

    renderHook(() => useQuote(code), {
      wrapper: ({ children }) => createElement(QueryClientProvider, { client }, children),
    });
    await advance(0);
    expect(client.getQueryData(key)).toEqual(initial);

    act(() => applyStreamEvent(client, { id: '1', type: 'quote', data: { items: [earlier], data_as_of: earlier.t } }));
    expect(client.getQueryData(key)).toEqual(streamed);

    await advance(15_000);
    expect(get).toHaveBeenCalledTimes(2);
    expect(client.getQueryState(key)?.fetchStatus).toBe('idle');
    expect(client.getQueryData(key)).toEqual(expected);
  });

  it.each([304, 200])('HTTP %i 旧响应在 SSE 到达后完成，保留项级时点和价格', async (status) => {
    const client = new QueryClient();
    const code = initial.security_code;
    const key = mk.quote(code);
    const etag = 'W/"initial"';
    const seen: (string | null)[] = [];
    let releaseResponse!: () => void;
    const responseReady = new Promise<void>((resolve) => {
      releaseResponse = resolve;
    });
    server.use(http.get('/api/v1/quotes', async ({ request }) => {
      expect(new URL(request.url).searchParams.get('codes')).toBe(code);
      seen.push(request.headers.get('If-None-Match'));
      if (seen.length === 1) return HttpResponse.json({ items: [initial] }, { headers: { ETag: etag } });
      await responseReady;
      return status === 304 ? new HttpResponse(null, { status }) : HttpResponse.json({ items: [initial] });
    }));

    const { result } = renderHook(() => useQuote(code), {
      wrapper: ({ children }) => createElement(QueryClientProvider, { client }, children),
    });
    await waitFor(() => expect(result.current.data).toEqual(initial));

    const refresh = result.current.refetch();
    try {
      await waitFor(() => expect(seen).toEqual([null, etag]));
      expect(client.getQueryState(key)?.fetchStatus).toBe('fetching');
      act(() => applyStreamEvent(client, { id: '1', type: 'quote', data: { items: [earlier], data_as_of: earlier.t } }));
      expect(client.getQueryData(key)).toEqual(streamed);
    } finally {
      await act(async () => {
        releaseResponse();
        await refresh;
      });
    }
    expect(client.getQueryData(key)).toEqual(streamed);
    await waitFor(() => {
      expect(result.current.isSuccess).toBe(true);
      expect(result.current.isFetching).toBe(false);
      expect(result.current.data).toEqual(streamed);
    });
  });
});

it('M1206-RT-02 断线重连后仅收到心跳，报价时间和价格保持原值', async () => {
  const client = new QueryClient();
  const before = seedQuote(client, later);
  const key = ['quotes', before.security_code];
  client.setQueryData<TerminalResponse>(terminalKey, { ...terminalSnapshot, stale_threshold_s: 30 });
  const heartbeat = { at: '2026-11-02T10:31:00+08:00' };
  const headers = { 'Content-Type': 'text/event-stream' };
  const fetchImpl = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(new Response(': open\n\n', { headers }))
    .mockResolvedValueOnce(new Response(`event: heartbeat\ndata: ${JSON.stringify(heartbeat)}\n\n`, { headers }));
  const onOpen = vi.fn();
  const stream = startEventStream({ fetchImpl, onOpen, onMessage: createStreamConsumer(client), retryMs: 1 });
  try {
    await waitFor(() => expect(client.getQueryData<QuoteItem>(key)?.data_status).toBe('stale'));
    expect(onOpen).toHaveBeenNthCalledWith(1, { reconnect: false, lastEventId: null });
    expect(onOpen).toHaveBeenNthCalledWith(2, { reconnect: true, lastEventId: null });
    expect(client.getQueryData(key)).toMatchObject({ price: before.price, t: before.t, data_as_of: before.data_as_of });
  } finally {
    stream.stop();
  }
});

it.each([
  { scenario: '无聚合快照', threshold: null },
  { scenario: '阈值字段缺失', threshold: {} },
  { scenario: '阈值为 null', threshold: { stale_threshold_s: null } },
  { scenario: '阈值为零', threshold: { stale_threshold_s: 0 } },
  { scenario: '阈值为负', threshold: { stale_threshold_s: -1 } },
])('M1206-RT-02 $scenario 时，quote 与 heartbeat 保留个股服务端状态', ({ threshold }) => {
  const client = new QueryClient();
  const before = seedQuote(client, later);
  const key = ['quotes', before.security_code];
  if (threshold) client.setQueryData<TerminalResponse>(terminalKey, { ...terminalSnapshot, ...threshold });

  applyStreamEvent(client, { id: '1', type: 'quote', data: { items: [later], data_as_of: later.t } });
  const updated = { ...before, ...later, data_as_of: later.t };
  expect(client.getQueryData(key)).toEqual(updated);

  applyStreamEvent(client, { id: null, type: 'heartbeat', data: { at: '2026-11-02T10:31:00+08:00' } });
  expect(client.getQueryData(key)).toEqual(updated);
});
