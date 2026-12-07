import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { mk, useQuote } from '../api/marketQueries';
import type { QuoteItem } from '../api/types';
import { server } from '../mocks/server';
import { createStreamConsumer } from './streamEvents';

const code = '999992.SH';
const quoteKey = mk.quote(code);
const closeTime = '2026-11-02T15:00:00+08:00';
const firstEtag = '"empty-quote"';
type QuoteWithCloseEvidence = QuoteItem & { closing_snapshot_at?: string };

// 虚构带证快照，通过 MSW 交付。
const oldSnapshot = {
  security_code: code,
  name: '虚构证券',
  price: '10.00',
  change_pct: '1.20',
  amount: '200.00',
  volume: '600',
  t: closeTime,
  data_as_of: closeTime,
  closing_snapshot_at: closeTime,
  data_status: 'stale',
  gaps: [],
} satisfies QuoteWithCloseEvidence;

function quoteEvent(id: string, price: string) {
  const item = {
    security_code: code,
    name: oldSnapshot.name,
    price,
    change_pct: '1.2',
    amount: '200',
    t: closeTime,
  };
  return { event: 'quote', id, data: JSON.stringify({ items: [item], data_as_of: closeTime }) };
}

it.each(['no_source', 'not_yet_published'] as const)(
  'H 持证空态 %s 后的旧条件 200 保留在途有号 SSE 的同刻更正及清证结果',
  async reason => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } },
    });
    const emptyQuote = {
      security_code: code,
      name: oldSnapshot.name,
      price: null,
      change_pct: null,
      amount: null,
      volume: null,
      t: null,
      data_as_of: null,
      data_status: 'unavailable',
      gaps: [{ key: 'quotes', reason, message: '虚构行情缺口' }],
    } satisfies QuoteItem;
    const requests: { status: number; ifNoneMatch: string | null }[] = [];
    let releaseResponse!: () => void;
    const responseGate = new Promise<void>(resolve => { releaseResponse = resolve; });

    server.use(http.get('/api/v1/quotes', async ({ request }) => {
      const first = requests.length === 0;
      const response = HttpResponse.json({ items: [first ? emptyQuote : oldSnapshot] }, {
        status: 200,
        headers: { ETag: first ? firstEtag : '"old-close-snapshot"' },
      });
      requests.push({ status: response.status, ifNoneMatch: request.headers.get('If-None-Match') });
      if (!first) await responseGate;
      return response;
    }));

    const { result, unmount } = renderHook(() => useQuote(code), {
      wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    });
    try {
      await waitFor(() => expect(result.current.data).toStrictEqual(emptyQuote));
      expect(requests).toStrictEqual([{ status: 200, ifNoneMatch: null }]);

      const consume = createStreamConsumer(client);
      act(() => { expect(consume(quoteEvent('1', '10'))).toBe(true); });
      expect(client.getQueryData(quoteKey)).toMatchObject({
        price: '10', t: closeTime, data_status: 'unavailable', gaps: emptyQuote.gaps,
      });
      expect(requests).toHaveLength(1);

      let refresh!: ReturnType<typeof result.current.refetch>;
      act(() => { refresh = result.current.refetch(); });
      await waitFor(() => expect(requests[1]).toStrictEqual({ status: 200, ifNoneMatch: firstEtag }));

      act(() => { expect(consume(quoteEvent('2', '11'))).toBe(true); });
      expect(client.getQueryState(quoteKey)?.fetchStatus).toBe('fetching');
      expect(client.getQueryData(quoteKey)).toMatchObject({
        price: '11', t: closeTime, data_status: 'unavailable', gaps: emptyQuote.gaps,
      });
      expect(client.getQueryData(quoteKey)).not.toHaveProperty('closing_snapshot_at');

      await act(async () => {
        releaseResponse();
        expect((await refresh).isSuccess).toBe(true);
      });
      expect(requests).toHaveLength(2);
      const afterHttp = client.getQueryData<QuoteWithCloseEvidence>(quoteKey);
      expect({
        price: afterHttp?.price,
        t: afterHttp?.t,
        closing_snapshot_at: afterHttp?.closing_snapshot_at,
        hasClosingEvidence: Object.hasOwn(afterHttp ?? {}, 'closing_snapshot_at'),
      }).toStrictEqual({
        price: '11', t: closeTime, closing_snapshot_at: undefined, hasClosingEvidence: false,
      });
    } finally {
      releaseResponse();
      unmount();
      client.clear();
    }
  },
);
