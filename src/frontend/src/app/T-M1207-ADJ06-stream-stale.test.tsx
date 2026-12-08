import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { qk, useTerminal } from '../api/queries';
import type { TerminalResponse, TerminalRow } from '../api/types';
import { server } from '../mocks/server';
import { makeQueryClient } from './queryClient';
import { createStreamConsumer } from './streamEvents';

const code = '999991.SH';
const key = qk.terminal('all');
const tradeDate = '2026-11-02';
const originalTime = '2026-11-02T10:30:00+08:00';
const serverTime = '2026-11-02T10:30:31+08:00';
const nextDayFrameTime = '2026-11-03T00:00:20+08:00';
const timelyTime = '2026-11-02T10:30:20+08:00';

async function projectQuote(t: string, frameTime: string, oldTime = originalTime) {
  vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(serverTime) });
  const row: TerminalRow = {
    security_code: code, name: '虚构证券', quote: { price: '10', change_pct: '1', amount: '100', t: oldTime },
    data_as_of: oldTime, data_status: 'stale', security_type: 'stock', in_watchlist: true, focus: true,
    holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
  };
  const initial: TerminalResponse = {
    account_id: 'synthetic-account', server_time: serverTime, trade_date: tradeDate, session: 'morning',
    stale_threshold_s: 30, account: null, rows: [row], truncated: false, unread_notifications: 0,
  };
  server.use(http.get('/api/v1/terminal', () => HttpResponse.json(initial, { status: 200 })));
  const client = makeQueryClient(true);
  const { result, unmount } = renderHook(() => useTerminal('all'), {
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  });
  try {
    await waitFor(() => expect(result.current.status).toBe('success'));
    expect(result.current.data).toEqual(initial);

    vi.setSystemTime(new Date(frameTime));
    const consume = createStreamConsumer(client);
    const quote = { price: '12.34', change_pct: '1.20', amount: '5678', t };
    const item = { ...quote, security_code: code, name: row.name, data_as_of: t };
    act(() => consume({
      id: '1', event: 'quote', data: JSON.stringify({ items: [item], data_as_of: frameTime }),
    }));
    const updated = client.getQueryData<TerminalResponse>(key);
    expect(updated?.trade_date).toBe(tradeDate);
    expect(updated?.rows).toMatchObject([{ security_code: code, quote, data_as_of: t }]);
    return updated?.rows[0].data_status;
  } finally {
    unmount();
    client.clear();
  }
}

it.each([
  ['Z', '2026-11-02T16:00:10Z'],
  ['+08:00', '2026-11-03T00:00:10+08:00'],
])('S1 北京时间次日 SSE（%s）写入报价并保留 stale', async (_offset, t) => {
  expect(await projectQuote(t, nextDayFrameTime)).toBe('stale');
});

it('S2 北京时间同日的及时 SSE 将超龄 stale 解除为 fresh', async () => {
  expect(await projectQuote(timelyTime, serverTime)).toBe('fresh');
});

it('S2 原报价年龄恰好等于 30 秒阈值时保留 stale', async () => {
  expect(await projectQuote(timelyTime, serverTime, '2026-11-02T10:30:01+08:00')).toBe('stale');
});
