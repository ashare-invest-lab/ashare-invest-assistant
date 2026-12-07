import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { createElement } from 'react';
import { mk, useQuote } from '../api/marketQueries';
import type { QuoteItem } from '../api/types';
import { server } from '../mocks/server';
import { applyStreamEvent } from './streamEvents';

it('HTTP 304 比较后提交前收到 SSE 时保留较新报价', async () => {
  const client = new QueryClient();
  const security_code = '999991.SH';
  const key = mk.quote(security_code);
  const oldAt = '2026-11-02T10:30:00+08:00';
  const newAt = '2026-11-02T10:30:10+08:00';
  const initial: QuoteItem = {
    security_code, name: '虚构证券甲', price: '10.00', change_pct: '1.20',
    volume: '100', amount: '5678', t: oldAt, data_as_of: oldAt, data_status: 'fresh', gaps: [],
  };
  const item = { security_code, name: initial.name, price: '12.34', change_pct: '1.20', amount: '5678', t: newAt };
  const expected = { ...initial, ...item, data_as_of: newAt };
  const etag = 'W/"initial"';
  const statuses: number[] = [];
  server.use(http.get('/api/v1/quotes', ({ request }) => {
    if (request.headers.get('If-None-Match') === etag) {
      statuses.push(304);
      return new HttpResponse(null, { status: 304 });
    }
    statuses.push(200);
    return HttpResponse.json({ items: [initial] }, { headers: { ETag: etag } });
  }));
  const { result } = renderHook(() => useQuote(security_code), {
    wrapper: ({ children }) => createElement(QueryClientProvider, { client }, children),
  });
  await waitFor(() => expect(result.current.data).toEqual(initial));

  const read = client.getQueryData.bind(client);
  let afterSse: QuoteItem | null | undefined;
  const probe = vi.spyOn(client, 'getQueryData').mockImplementationOnce((queryKey) => {
    const cached = read(queryKey);
    queueMicrotask(() => {
      applyStreamEvent(client, { id: '1', type: 'quote', data: { items: [item], data_as_of: item.t } });
      afterSse = read<QuoteItem | null>(key);
    });
    return cached as never;
  });
  try {
    await act(async () => { await result.current.refetch(); });
    expect(statuses).toEqual([200, 304]);
    expect(probe).toHaveBeenCalledWith(key);
    expect(afterSse).toEqual(expected);
    expect(read(key)).toEqual(expected);
  } finally {
    probe.mockRestore();
  }
});
