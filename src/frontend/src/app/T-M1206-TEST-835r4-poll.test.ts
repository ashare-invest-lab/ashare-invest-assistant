import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { createElement } from 'react';
import { mk, useQuote } from '../api/marketQueries';
import type { QuoteItem } from '../api/types';
import type { StreamQuoteItem } from '../api/streamTypes';
import { server } from '../mocks/server';
import { applyStreamEvent } from './streamEvents';

const earlier: StreamQuoteItem = {
  security_code: '999991.SH', name: '虚构证券甲', price: '12.34', change_pct: '1.20', amount: '5678',
  t: '2026-11-02T10:30:10+08:00',
};

const initialTime = '2026-11-02T10:30:00+08:00';

describe('M1206-RT-02 个股报价轮询', () => {
  const initial: QuoteItem = {
    ...earlier, price: '10.00', volume: '100', t: initialTime, data_as_of: initialTime, data_status: 'fresh', gaps: [],
  };
  const streamed: QuoteItem = { ...initial, ...earlier, data_as_of: earlier.t };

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

it('旧 HTTP 200 完成比较后、提交前送到的 SSE 仍胜出', async () => {
  const client = new QueryClient();
  const key = mk.quote(earlier.security_code);
  const initial: QuoteItem = {
    ...earlier, t: initialTime, data_as_of: initialTime,
    price: '10.00', volume: '100', data_status: 'fresh', gaps: [],
  };
  const headers: (string | null)[] = [];
  server.use(http.get('/api/v1/quotes', ({ request }) => {
    headers.push(request.headers.get('If-None-Match'));
    return HttpResponse.json({ items: [initial] }, {
      headers: { ETag: headers.length === 1 ? 'W/"base"' : 'W/"new-etag-old-quote"' },
    });
  }));
  const { result } = renderHook(() => useQuote(earlier.security_code), {
    wrapper: ({ children }) => createElement(QueryClientProvider, { client }, children),
  });
  await waitFor(() => expect(result.current.data).toEqual(initial));

  const read = client.getQueryData.bind(client);
  const streamed = { ...initial, ...earlier, data_as_of: earlier.t };
  let beforeCommit: QuoteItem | null | undefined;
  const lookup = vi.spyOn(client, 'getQueryData').mockImplementationOnce(queryKey => {
    const data = read(queryKey);
    queueMicrotask(() => {
      applyStreamEvent(client, { id: '2', type: 'quote', data: { items: [earlier], data_as_of: earlier.t } });
      beforeCommit = read<QuoteItem | null>(key);
    });
    return data as never;
  });
  try {
    await act(async () => { await result.current.refetch({ throwOnError: true }); });
    expect(headers).toEqual([null, 'W/"base"']);
    expect(lookup).toHaveBeenCalledWith(key);
    expect(beforeCommit).toEqual(streamed);
    expect(read(key)).toEqual(streamed);
  } finally {
    lookup.mockRestore();
  }
});
