import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { mk, useQuote } from '../api/marketQueries';
import type { QuoteItem } from '../api/types';
import { server } from '../mocks/server';
import { createStreamConsumer } from './streamEvents';

const code = '999991.SH';
const quoteKey = mk.quote(code);
const closeTime = '2026-11-02T15:00:00+08:00';
const updatedName = '虚构证券新名';
const firstEtag = '"first-snapshot"';
type QuoteWithCloseEvidence = QuoteItem & { closing_snapshot_at?: string };

// 两例均使用同一份虚构 REST 快照，不访问真实行情服务。
const restQuote = {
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

function quoteEvent(id: string | null, price: string, t: string) {
  const item = { security_code: code, name: updatedName, price, change_pct: '1.2', amount: '200', t };
  return { event: 'quote', id, data: JSON.stringify({ items: [item], data_as_of: t }) };
}

let client: QueryClient;
beforeEach(() => {
  client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } },
  });
});
afterEach(() => client.clear());

it('迟到的带证条件 HTTP 200 保留同刻编号 SSE 的新价及清证结果', async () => {
  let requestCount = 0;
  let heldRequest: { status: number; ifNoneMatch: string | null } | undefined;
  let releaseResponse!: () => void;
  const responseGate = new Promise<void>(resolve => { releaseResponse = resolve; });

  server.use(http.get('/api/v1/quotes', async ({ request }) => {
    requestCount += 1;
    const response = HttpResponse.json({ items: [restQuote] }, {
      status: 200,
      headers: { ETag: requestCount === 1 ? firstEtag : '"second-snapshot"' },
    });
    if (requestCount === 2) {
      heldRequest = { status: response.status, ifNoneMatch: request.headers.get('If-None-Match') };
      await responseGate;
    }
    return response;
  }));

  const { result, unmount } = renderHook(() => useQuote(code), {
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  });
  try {
    await waitFor(() => expect(result.current.data).toStrictEqual(restQuote));
    let refresh!: ReturnType<typeof result.current.refetch>;
    act(() => { refresh = result.current.refetch(); });
    await waitFor(() => expect(heldRequest).toEqual({ status: 200, ifNoneMatch: firstEtag }));

    const consume = createStreamConsumer(client);
    act(() => { expect(consume(quoteEvent('1', '11.00', closeTime))).toBe(true); });
    expect(client.getQueryData(quoteKey)).toMatchObject({ price: '11.00', name: updatedName, t: closeTime });
    expect(client.getQueryData(quoteKey)).not.toHaveProperty('closing_snapshot_at');

    await act(async () => {
      releaseResponse();
      expect((await refresh).isSuccess).toBe(true);
    });
    const afterHttp = client.getQueryData<QuoteWithCloseEvidence>(quoteKey);
    expect({
      price: afterHttp?.price,
      name: afterHttp?.name,
      t: afterHttp?.t,
      closing_snapshot_at: afterHttp?.closing_snapshot_at,
      hasClosingEvidence: Object.hasOwn(afterHttp ?? {}, 'closing_snapshot_at'),
    }).toStrictEqual({
      price: '11.00', name: updatedName, t: closeTime,
      closing_snapshot_at: undefined, hasClosingEvidence: false,
    });
  } finally {
    releaseResponse();
    unmount();
  }
});

it('首个无号同瞬时等值 SSE 更新个股名称并保留原价幅额、时点和收盘证据', () => {
  client.setQueryData(quoteKey, restQuote);
  const consume = createStreamConsumer(client);
  const applied = consume(quoteEvent(null, '10.0', '2026-11-02T07:00:00Z'));

  expect({ applied, quote: client.getQueryData(quoteKey) }).toMatchObject({
    applied: true,
    quote: {
      name: updatedName,
      price: restQuote.price,
      change_pct: restQuote.change_pct,
      amount: restQuote.amount,
      t: restQuote.t,
      closing_snapshot_at: restQuote.closing_snapshot_at,
    },
  });
});
