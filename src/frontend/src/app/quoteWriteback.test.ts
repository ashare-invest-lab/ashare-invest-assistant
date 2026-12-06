import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { createElement } from 'react';
import { mk, useQuote } from '../api/marketQueries';
import type { QuoteItem } from '../api/types';
import { server } from '../mocks/server';
import { applyStreamEvent } from './streamEvents';

it.each([200, 304])('M1206-RT-02 r3 旧 HTTP %i 最终写回时保留并发 SSE 报价', async (status) => {
  const client = new QueryClient();
  const code = '999993.SH';
  const key = mk.quote(code);
  const oldAt = '2026-11-02T10:30:00+08:00';
  const newAt = '2026-11-02T10:30:10+08:00';
  const initial: QuoteItem = {
    security_code: code, name: '虚构证券丙', price: '10.00', change_pct: '1.20',
    volume: '100', amount: '5678', t: oldAt, data_as_of: oldAt, data_status: 'fresh', gaps: [],
  };
  const streamItem = {
    security_code: code, name: initial.name, price: '12.34', change_pct: '1.20', amount: '5678', t: newAt,
  };
  const etag = '"quote-r3"';
  const requests: (string | null)[] = [];
  server.use(http.get('/api/v1/quotes', ({ request }) => {
    const validator = request.headers.get('If-None-Match');
    requests.push(validator);
    if (validator === etag && status === 304) return new HttpResponse(null, { status: 304 });
    const item = validator === etag ? { ...initial, price: '10.01' } : initial;
    return HttpResponse.json({ items: [item] }, { headers: { ETag: etag } });
  }));

  const { result } = renderHook(() => useQuote(code), {
    wrapper: ({ children }) => createElement(QueryClientProvider, { client }, children),
  });
  await waitFor(() => expect(result.current.data).toEqual(initial));

  const query = client.getQueryCache().find<QuoteItem | null>({ queryKey: key });
  const fetchQuote = query?.options.queryFn;
  if (!query || typeof fetchQuote !== 'function') throw new Error('缺少个股报价查询函数');

  let streamed: QuoteItem | null | undefined;
  query.setOptions({
    ...query.options,
    queryFn: async (context) => {
      const incoming = await fetchQuote(context);
      // 等报价查询函数完成比较，在 TanStack Query 收到返回值前写入 SSE。
      applyStreamEvent(client, { id: '1', type: 'quote', data: { items: [streamItem], data_as_of: oldAt } });
      streamed = query.state.data;
      return incoming;
    },
  });

  await act(async () => {
    await client.refetchQueries({ queryKey: key, exact: true }, { throwOnError: true });
  });

  expect(requests).toEqual([null, etag]);
  expect(streamed).toEqual({ ...initial, ...streamItem, data_as_of: newAt });
  expect(client.getQueryData(key)).toBe(streamed);
});
