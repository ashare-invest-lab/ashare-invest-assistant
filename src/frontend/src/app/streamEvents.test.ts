import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createElement } from 'react';
import * as api from '../api/client';
import { mk, useQuote } from '../api/marketQueries';
import type { StreamQuoteItem } from '../api/streamTypes';
import type { Gap, QuoteItem, TerminalQuote, TerminalResponse, TerminalRow, TodayResponse } from '../api/types';
import { startEventStream } from '../lib/eventStream';
import { advanceQuoteObservation, quoteFreshnessAt } from '../lib/quoteDisplay';
import { advance, fakeClock } from '../test/timing';
import { applyStreamEvent, createStreamConsumer, parseStreamMessage } from './streamEvents';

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
  const quote = {
    ...item, price: '10.00', volume: '100', t: initialTime, data_as_of: initialTime, data_status: 'fresh', gaps: [],
  } satisfies QuoteItem;
  client.setQueryData(['quotes', item.security_code], quote);
  return quote;
}

it('M1206-RT-02 个股使用各自行情时点，聚合保留本行时点，旧帧不回退', () => {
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
    // A3：本例两行均无建议，各自行截至等于本项 t。
    const aggregateRows = items.map(({ security_code, price, t }) => ({
      security_code, quote: { price, t }, data_as_of: t,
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

function applyQuoteFrame<T extends { t: string }>(client: QueryClient, items: T[], dataAsOf = items[0].t) {
  const event = parseStreamMessage({ id: '1', event: 'quote', data: JSON.stringify({ items, data_as_of: dataAsOf }) });
  expect(event).not.toBeNull();
  applyStreamEvent(client, event!, Date.parse(later.t));
}

const pending: Gap = { key: 'quotes.close_pending', reason: 'not_yet_published', message: '盘后报价／待日线终值' };

describe('T-M1206-835-F4 个股待终值缺口', () => {
  const suspended: Gap = { key: 'quotes', reason: 'suspended', message: '停牌' };
  const unlicensed: Gap = { key: 'quotes', reason: 'data_licence_unavailable', message: '本人数据证书不可用' };
  const noSource: Gap = { key: 'quotes', reason: 'no_source', message: '无数据源' };
  const missingKey = { reason: pending.reason, message: pending.message };
  const key = mk.quote(earlier.security_code);
  const cached = { ...earlier, volume: '100', data_as_of: initialTime, data_status: 'fresh' } satisfies Omit<QuoteItem, 'gaps'>;
  type Cached = typeof cached & { gaps?: unknown };

  it.each([
    { scenario: '同一原串变价', patch: { price: '13.00' } },
    { scenario: '同价变时点', patch: { t: later.t } },
  ])('$scenario 时仅移除待终值缺口，保留其它项顺序', ({ patch }) => {
    const client = new QueryClient();
    const gaps = [suspended, pending, missingKey, null, unlicensed, pending, noSource];
    client.setQueryData<Cached>(key, { ...cached, gaps });

    applyQuoteFrame(client, [{ ...earlier, ...patch }]);

    expect(client.getQueryData<Cached>(key)).toMatchObject({
      ...patch, gaps: [suspended, missingKey, null, unlicensed, noSource],
    });
    expect(gaps).toEqual([suspended, pending, missingKey, null, unlicensed, pending, noSource]);
  });

  // A5：等瞬时仅换 Z/+08:00 写法视为重发，保留原串、证据和待终值缺口；#859 原期望按变时点清缺口。
  it('同一瞬时的时区原串变化时保留原报价组及待终值缺口', () => {
    const client = new QueryClient();
    const gaps = [suspended, pending, missingKey, null, unlicensed, pending, noSource];
    const before: Cached = { ...cached, gaps };
    client.setQueryData(key, before);
    applyQuoteFrame(client, [{ ...earlier, t: '2026-11-02T02:30:10Z' }]);
    const after = client.getQueryData<Cached>(key)!;
    expect(after.t).toBe(cached.t);
    expect(after.price).toBe(cached.price);
    expect(after.gaps).toBe(gaps);
  });

  it('唯一缺口为待终值时，保留空数组', () => {
    const client = new QueryClient();
    client.setQueryData(key, { ...cached, gaps: [pending] });

    applyQuoteFrame(client, [{ ...earlier, t: later.t }]);

    expect(client.getQueryData<Cached>(key)?.gaps).toEqual([]);
  });

  it.each([
    { scenario: '字段缺失', fields: {} },
    { scenario: '显式 undefined', fields: { gaps: undefined } },
    { scenario: '值为 null', fields: { gaps: null } },
    { scenario: '非数组对象', fields: { gaps: pending } },
    { scenario: '非数组字符串', fields: { gaps: pending.key } },
    { scenario: '数组为空', fields: { gaps: [] } },
    { scenario: '没有待终值项', fields: { gaps: [noSource, missingKey] } },
  ])('$scenario 时保留 gaps 的字段存在性和值引用', ({ fields }) => {
    const client = new QueryClient();
    const before: Cached = { ...cached, ...fields };
    client.setQueryData(key, before);

    applyQuoteFrame(client, [{ ...earlier, t: later.t }]);

    const after = client.getQueryData<Cached>(key)!;
    expect(after.t).toBe(later.t);
    expect(Object.hasOwn(after, 'gaps')).toBe(Object.hasOwn(before, 'gaps'));
    expect(after.gaps).toBe(before.gaps);
  });

  it('较旧 SSE 帧被丢弃时，保留较新的缓存项及待终值引用', () => {
    const client = new QueryClient();
    const before = { ...cached, gaps: [pending] };
    client.setQueryData(key, before);

    applyQuoteFrame(client, [{ ...earlier, price: '9.00', t: initialTime }]);

    expect(client.getQueryData(key)).toBe(before);
  });

  it.each([
    { scenario: '同值同原串', patch: {} },
    { scenario: '十进制同值异写', patch: { price: '12.3400', change_pct: '1.2', amount: '5678.00' } },
  ])('$scenario 的重放只更新名称和截至，保留待终值引用', ({ patch }) => {
    const client = new QueryClient();
    const gaps = [pending];
    client.setQueryData(key, { ...cached, gaps });

    const name = '虚构证券甲改名';
    applyQuoteFrame(client, [{ ...earlier, ...patch, name }]);

    const after = client.getQueryData<Cached>(key)!;
    expect(after).toMatchObject({ ...cached, name, data_as_of: earlier.t });
    expect(after.gaps).toBe(gaps);
  });
});

describe('T-M1206-835-F4 SSE 十进制项校验', () => {
  const todayKey = ['today'];
  const invalidDecimals = ['', ' ', '1e0', '1E0', '+0', '+1', '.5', '1.', '01', '1,000', ' 1', '1 ', '1\n', '１', 'NaN', 'Infinity'];
  const validDecimals = ['10.10', '0', '-0', '-0.0', '-1.5', '0.123456789012345678901234567890123456789'];
  type TodayFocus = Pick<TodayResponse, 'focus'>;
  type CachedQuote = QuoteItem & Pick<TerminalQuote, 'closing_snapshot_at' | 'formal_close_at'>;

  function seedQuoteCaches(
    client: QueryClient, items: StreamQuoteItem[], { gaps = [], ...fields }: Partial<TerminalQuote> & { gaps?: Gap[] } = {},
  ) {
    const rows = items.map((item): TerminalRow => {
      const { security_code, name, change_pct, amount } = item;
      const quote = { price: '10.10', change_pct, amount, t: initialTime, ...fields };
      const data_as_of = quote.t;
      const data_status = 'fresh';
      client.setQueryData<CachedQuote>(mk.quote(security_code), {
        security_code, name, ...quote, data_as_of, data_status, volume: '100', gaps,
      });
      return {
        security_code, name, data_as_of, data_status, quote,
        security_type: 'stock', in_watchlist: true, focus: true, holding: null, suggestion: null,
        active_reason_count: 0, max_risk_level: null,
      };
    });
    client.setQueryData<TerminalResponse>(terminalKey, { ...terminalSnapshot, rows });
    client.setQueryData<TodayFocus>(todayKey, { focus: { items: rows, more: false } });
  }

  function cachedQuotes(client: QueryClient, index: number, code: string) {
    return [
      client.getQueryData<CachedQuote>(mk.quote(code)),
      client.getQueryData<TerminalResponse>(terminalKey)?.rows[index]?.quote,
      client.getQueryData<TodayFocus>(todayKey)?.focus.items[index]?.quote,
    ] as const;
  }

  function expectSameQuotes(client: QueryClient, code: string, before: ReturnType<typeof cachedQuotes>) {
    cachedQuotes(client, 0, code).forEach((quote, index) => expect(quote).toBe(before[index]));
  }

  describe.each(['price', 'change_pct', 'amount'] as const)('%s', (field) => {
    function expectRejectedField(value: unknown) {
      const client = new QueryClient();
      const code = earlier.security_code;
      seedQuoteCaches(client, [earlier]);
      const before = cachedQuotes(client, 0, code);

      applyQuoteFrame(client, [{ ...earlier, [field]: value }]);

      expectSameQuotes(client, code, before);
    }

    it.each(invalidDecimals)('收到 %j 时三处缓存均保留原报价', expectRejectedField);
    it.each([
      { scenario: '缺字段', value: undefined }, // JSON 序列化时省略该字段。
      { scenario: 'JSON 数字', value: 0 },
    ])('收到 $scenario 时三处缓存均保留原报价', ({ value }) => expectRejectedField(value));

    it('收到 JSON null 时三处缓存清空该字段并更新其余字段和时点', () => {
      const client = new QueryClient();
      seedQuoteCaches(client, [earlier]);
      const expected = { price: earlier.price, change_pct: '-1.25', amount: '6789.50', t: earlier.t, [field]: null };

      applyQuoteFrame(client, [{ ...earlier, ...expected }]);

      for (const quote of cachedQuotes(client, 0, earlier.security_code)) {
        expect.soft(quote).toMatchObject(expected);
        expect.soft(quote).toHaveProperty(field);
        expect.soft(quote?.[field]).toBeNull();
      }
    });
    if (field !== 'price') {
      it('收到 JSON null 时接受可空字段并更新三处报价', () => {
        const client = new QueryClient();
        const code = earlier.security_code;
        seedQuoteCaches(client, [earlier]);
        applyQuoteFrame(client, [{ ...earlier, [field]: null }]);
        for (const quote of cachedQuotes(client, 0, code)) {
          expect(quote).toMatchObject({ price: earlier.price, t: earlier.t, [field]: null });
        }
      });
    }
  });

  it.each(validDecimals)('收到合法值 %j 时三处缓存均保留原串', (value) => {
    const client = new QueryClient();
    seedQuoteCaches(client, [earlier]);
    const patch = { price: value, change_pct: value, amount: value, t: earlier.t };

    applyQuoteFrame(client, [{ ...earlier, ...patch }]);

    for (const quote of cachedQuotes(client, 0, earlier.security_code)) expect(quote).toMatchObject(patch);
  });

  it.each(['1e0', ''])('同帧金额为 %j 的项保留原报价，合法项更新三处缓存', (amount) => {
    const client = new QueryClient();
    seedQuoteCaches(client, [earlier, later]);
    const before = cachedQuotes(client, 0, earlier.security_code);

    applyQuoteFrame(client, [{ ...earlier, amount }, later], later.t);

    expectSameQuotes(client, earlier.security_code, before);
    for (const quote of cachedQuotes(client, 1, later.security_code)) {
      expect(quote).toMatchObject({ price: later.price, change_pct: later.change_pct, amount: later.amount, t: later.t });
    }
  });

  const closeTime = '2026-10-30T15:00:00+08:00';
  const closeEvidence = { formal_close_at: closeTime, closing_snapshot_at: '2026-10-30T15:12:00+08:00' };

  it.each([closeTime, earlier.t])('t 为 %s 的空串帧保留有效价、收盘证据、待终值和观察钟', (t) => {
    const client = new QueryClient();
    const code = earlier.security_code;
    const gaps = [pending];
    seedQuoteCaches(client, [earlier], { t: closeTime, ...closeEvidence, gaps });
    advanceQuoteObservation(client, closeEvidence.closing_snapshot_at);
    const before = cachedQuotes(client, 0, code);

    applyQuoteFrame(client, [{ ...earlier, price: '', t }]);

    const after = cachedQuotes(client, 0, code);
    for (const quote of after) expect(quote).toMatchObject({ price: '10.10', t: closeTime, ...closeEvidence });
    expect(after[0]?.gaps).toBe(gaps);
    expectSameQuotes(client, code, before);
    expect(quoteFreshnessAt(client).now).toEqual(new Date(closeEvidence.closing_snapshot_at));
  });

  it.each([
    { scenario: '较旧的合法帧', items: [{ ...earlier, t: initialTime }] },
    { scenario: '同时刻的空串帧', items: [{ ...earlier, change_pct: '' }] },
    { scenario: '较新的空串帧', items: [{ ...earlier, amount: '', t: later.t }] },
    { scenario: '空 items 帧', items: [] },
  ])('$scenario 保留已更新的三处报价及观察钟', ({ items }) => {
    const client = new QueryClient();
    const code = earlier.security_code;
    seedQuoteCaches(client, [earlier]);
    advanceQuoteObservation(client, initialTime);
    const patch = { price: '10.10', change_pct: '-1', amount: '200', t: earlier.t };
    applyQuoteFrame(client, [{ ...earlier, ...patch }]);
    const before = cachedQuotes(client, 0, code);
    for (const quote of before) expect(quote).toMatchObject(patch);
    const observed = quoteFreshnessAt(client);

    applyQuoteFrame(client, items, items[0]?.t ?? later.t);

    expectSameQuotes(client, code, before);
    expect(quoteFreshnessAt(client)).toEqual(observed);
  });

  it('同一瞬时改用 Z 原串时，空串项拒收，合法等值项保留原组与证据', () => {
    const client = new QueryClient();
    const code = earlier.security_code;
    const gaps = [pending];
    const t = '2026-10-30T07:00:00Z';
    seedQuoteCaches(client, [earlier], { t: closeTime, ...closeEvidence, gaps });
    const before = cachedQuotes(client, 0, code);
    expect(Date.parse(t)).toBe(Date.parse(closeTime));

    applyQuoteFrame(client, [{ ...earlier, price: '', t }]);

    expectSameQuotes(client, code, before);

    applyQuoteFrame(client, [{ ...earlier, price: '10.10', t }]);

    // A5：等瞬时、价量等值只换偏移，保留 +08:00 原串、收盘证据和待终值缺口；空串项仍整项拒收。
    const after = cachedQuotes(client, 0, code);
    expectSameQuotes(client, code, before);
    for (const quote of after) {
      expect(quote).toMatchObject({ price: '10.10', t: closeTime, ...closeEvidence });
    }
    expect(after[0]?.gaps).toBe(gaps);
  });
});
