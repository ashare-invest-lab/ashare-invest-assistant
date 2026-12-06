import { act, renderHook } from '@testing-library/react';
import { QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { clearEtagCache, request } from '../api/client';
import { qk, useTerminal, useToday } from '../api/queries';
import type { StreamEventMap } from '../api/streamTypes';
import type { TerminalResponse, TerminalRow, TodayResponse } from '../api/types';
import { terminalQuoteDisplay } from '../features/terminal/terminalQuoteDisplay';
import { advance } from '../test/timing';
import { advanceQuoteObservation, quoteFreshnessAt } from '../lib/quoteDisplay';
import { recordTerminalSessionCheck, refreshDueTerminalSessions, terminalSessionNeedsCheck } from '../lib/terminalSessionCheck';
import { shouldRetry } from '../api/errorPolicy';
import { clearSessionQueries, makeQueryClient } from './queryClient';
import { streamConfig } from './streamContext';
import { createStreamConsumer } from './streamEvents';
import { StreamProvider } from './StreamProvider';

const tradeDate = '2026-11-02';
const lunch = tradeDate + 'T12:00:00+08:00';
const baseTime = tradeDate + 'T11:19:00+08:00';
const codes = ['999991.SH', '999992.SH'];
const aggregateKeys = [qk.terminal('all'), qk.today] as const;
const sessionConfig = { ...streamConfig };

function row(code: string, price = '10.00', t = baseTime): TerminalRow {
  return {
    security_code: code, name: '虚构证券', security_type: 'stock', in_watchlist: true, focus: true,
    quote: { price, change_pct: '0.00', amount: '100', t }, holding: null, suggestion: null,
    active_reason_count: 0, max_risk_level: null, data_status: 'fresh', data_as_of: t,
  };
}

function snapshot(path: string, rows: TerminalRow[], session: TodayResponse['session'] = 'lunch_break', account = 'fixture-a') {
  const server_time = session === 'closed' ? tradeDate + 'T17:15:00+08:00' : lunch;
  const clock = { account_id: account, trade_date: tradeDate, session, server_time, stale_threshold_s: 30 };
  return path === 'terminal' ? { ...clock, rows } : { ...clock, focus: { items: rows, more: false } };
}

function item(code: string, price: string, t: string): StreamEventMap['quote']['items'][number] {
  return { security_code: code, name: '虚构证券', price, t, change_pct: '0.00', amount: '100' };
}

function message(event: string, data: unknown, id = '1') {
  return { id, event, data: JSON.stringify(data) };
}

function seed(rows = codes.map(code => row(code)), session?: TodayResponse['session']) {
  const qc = makeQueryClient(true);
  qc.setQueryData(aggregateKeys[0], snapshot('terminal', rows, session));
  qc.setQueryData(aggregateKeys[1], snapshot('today', rows, session));
  return qc;
}

function rowsIn(qc: ReturnType<typeof makeQueryClient>) {
  return [
    qc.getQueryData<TerminalResponse>(aggregateKeys[0])?.rows,
    qc.getQueryData<TodayResponse>(aggregateKeys[1])?.focus.items,
  ];
}

function expectPrices(qc: ReturnType<typeof makeQueryClient>, price: string) {
  expect(rowsIn(qc).map(rows => rows?.[0].quote?.price)).toEqual([price, price]);
}

function mockConnection(session: TodayResponse['session'] = 'morning') {
  const qc = makeQueryClient(true);
  const reads: { path: string; at: number; etag: string | null; signal?: AbortSignal | null; cache?: RequestCache }[] = [];
  let send: ((event: string, data: unknown, id?: string) => void) | undefined;
  let close: (() => void) | undefined;
  let countResponse: ((signal?: AbortSignal | null) => Promise<Response>) | undefined;
  let streamAttempts = 0;
  let online = true;
  let serve = (path: string, etag: string | null): Response | Promise<Response> =>
    etag ? new Response(null, { status: 304 }) : response(path);
  const response = (path: string, price = '10.00', account?: string, t?: string) =>
    Response.json(snapshot(path, [row(codes[0], price, t)], session, account), { headers: { ETag: `W/"${price}"` } });

  vi.useFakeTimers();
  Object.assign(streamConfig, { enabled: true, retryMs: 1, maxRetryMs: 1_000_000, idleTimeoutMs: 1_000_000 });
  const random = vi.spyOn(Math, 'random').mockReturnValue(0.5);
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    const path = new URL(String(url)).pathname.split('/').at(-1)!;
    if (path === 'stream') {
      streamAttempts++;
      if (!online) return new Response(null, { status: 503 });
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          close = () => controller.close();
          send = (event, data, id) => {
            const frame = message(event, data, id);
            controller.enqueue(new TextEncoder().encode(`id: ${frame.id}\nevent: ${frame.event}\ndata: ${frame.data}\n\n`));
          };
          init?.signal?.addEventListener('abort', () => {
            if (close) close();
            close = undefined;
          }, { once: true });
        },
      }), { headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (path === 'unread-count') return countResponse?.(init?.signal) ?? Response.json({ count: 0 });
    if (path === 'notifications') return Response.json({ items: [], next_cursor: null });
    const etag = new Headers(init?.headers).get('If-None-Match');
    reads.push({ path, at: Date.now(), etag, signal: init?.signal, cache: init?.cache });
    return serve(path, etag);
  });

  const wrapper = ({ children }: { children: ReactNode }) =>
    <QueryClientProvider client={qc}><StreamProvider>{children}</StreamProvider></QueryClientProvider>;
  const view = renderHook(() => [useTerminal('all'), useToday()], { wrapper });
  return {
    qc, reads, response, unmount: view.unmount,
    send: (event: string, data: unknown, id?: string) => send!(event, data, id),
    disconnect: () => { online = false; close!(); close = undefined; },
    online: () => { online = true; },
    attempts: () => streamAttempts,
    onCount: (next: typeof countResponse) => { countResponse = next; },
    serve: (next: typeof serve) => { serve = next; },
    close: () => { view.unmount(); qc.clear(); fetch.mockRestore(); random.mockRestore(); },
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

afterEach(() => {
  Object.assign(streamConfig, sessionConfig);
  vi.restoreAllMocks();
});

it('rt03 stream projects stale per quote item', () => {
  const qc = seed();
  const consume = createStreamConsumer(qc);
  const fresh = item(codes[0], '12.00', tradeDate + 'T11:29:45+08:00');
  const stale = item(codes[1], '23.00', tradeDate + 'T11:20:00+08:00');
  consume(message('quote', { items: [fresh, stale], data_as_of: stale.t }));
  for (const rows of rowsIn(qc)) {
    expect(rows).toMatchObject([{ data_status: 'fresh', quote: freshQuote(fresh) }, { data_status: 'stale', quote: freshQuote(stale) }]);
  }

  const before = rowsIn(qc);
  const older = item(codes[0], '8.00', stale.t);
  consume(message('quote', { items: [older], data_as_of: older.t }, '2'));
  consume(message('heartbeat', { at: tradeDate + 'T12:01:00+08:00' }, '2'));
  expect(rowsIn(qc)).toEqual(before);
});

function freshQuote({ t, price }: StreamEventMap['quote']['items'][number]) {
  return { t, price };
}

it('rt03 坏、缺、无时区 t 及空帧保留聚合与个股原缓存', () => {
  const qc = seed();
  const quoteKey = ['quotes', codes[0]];
  qc.setQueryData(quoteKey, { ...item(codes[0], '10.00', baseTime), data_as_of: baseTime, data_status: 'fresh' });
  const consume = createStreamConsumer(qc);
  const before = [...aggregateKeys, quoteKey].map(key => qc.getQueryState(key));
  const valid = item(codes[0], '8.00', tradeDate + 'T11:29:45+08:00');
  const frames = [
    [{ ...valid, t: 'invalid' }, valid.t],
    [{ ...valid, t: '2026-11-02T11:29:61+08:00' }, valid.t],
    [{ ...valid, t: '2026-11-02T11:29:45' }, valid.t],
    [{ ...valid, t: undefined }, valid.t],
    [undefined, valid.t],
  ] as const;
  for (const [index, [patch, data_as_of]] of frames.entries()) {
    consume(message('quote', { items: patch ? [patch] : [], data_as_of }, String(index + 1)));
    for (const [position, key] of [...aggregateKeys, quoteKey].entries()) {
      expect(qc.getQueryState(key), `frame ${index + 1}`).toBe(before[position]);
    }
  }
  consume(message('heartbeat', { at: '2026-11-02T23:00:00' }));
  expect([...aggregateKeys, quoteKey].map(key => qc.getQueryState(key))).toEqual(before);

  consume(message('quote', { items: [valid], data_as_of: '坏帧时间' }, '7'));
  for (const rows of rowsIn(qc)) {
    expect(rows![0]).toMatchObject({ quote: freshQuote(valid), data_as_of: baseTime });
  }
  expect(qc.getQueryData(quoteKey)).toMatchObject({ ...freshQuote(valid), data_as_of: baseTime });
});

it.each(['closing_snapshot_at', 'formal_close_at'] as const)('rt03 等瞬时保留 %s，同 t 改价不借证', evidence => {
  const time = tradeDate + (evidence === 'formal_close_at' ? 'T15:00:00+08:00' : 'T15:10:00+08:00');
  const original = row(codes[0], '10.00', time);
  const qc = seed([{ ...original, quote: { ...original.quote!, [evidence]: time } }], 'closed');
  const consume = createStreamConsumer(qc);
  const equal = item(codes[0], '10.00', new Date(time).toISOString());
  const freshness = { now: tradeDate + 'T17:15:00+08:00', session: 'closed', tradeDate, staleThresholdS: 30 };
  consume(message('quote', { items: [equal], data_as_of: equal.t }));
  for (const rows of rowsIn(qc)) {
    const value = rows![0];
    expect(value.quote).toMatchObject({ t: time, [evidence]: time });
    const label = terminalQuoteDisplay(value, freshness);
    if (evidence === 'formal_close_at') expect(label.formalLabel).toBe(`收盘·${tradeDate}`);
    else expect(label.pendingClose).toBe(true);
  }
  consume(message('quote', { items: [{ ...equal, price: '11.00' }], data_as_of: equal.t }, '2'));
  for (const rows of rowsIn(qc)) expect(rows?.[0].quote).not.toHaveProperty(evidence);
  expectPrices(qc, '11.00');
});

it('rt03 terminal and today poll conditionally at least 15s after disconnect', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    expectPrices(h.qc, '10.00');
    expect(h.attempts()).toBe(1);
    act(h.disconnect);
    await advance(3); // 第三次短连接/建流失败，开启轮询
    const enabledAt = Date.now();
    const baseline = h.reads.length;
    await advance(14_999);
    expect(h.reads).toHaveLength(baseline);
    await advance(1);
    expect(h.reads.slice(baseline)).toEqual(expect.arrayContaining(['terminal', 'today'].map(path =>
      expect.objectContaining({ path, at: enabledAt + 15_000, etag: 'W/"10.00"' }))));
    expectPrices(h.qc, '10.00');

    const beforeReconnect = h.reads.length;
    h.online();
    await advance(20_000);
    expect(h.reads).toHaveLength(beforeReconnect + 2);
    await advance(60_000);
    expect(h.reads).toHaveLength(beforeReconnect + 2);
  } finally { h.close(); }
});

it.each(['closed', 'non_trading_day'] as const)('rt03 %s 终端和今日每 60 秒轮询', async session => {
  const h = mockConnection(session);
  try {
    await advance(0);
    expectPrices(h.qc, '10.00');
    act(h.disconnect);
    await advance(3);
    const baseline = h.reads.length;
    await advance(59_999);
    expect(h.reads).toHaveLength(baseline);
    await advance(1);
    expect(h.reads.slice(baseline)).toHaveLength(2);
    for (const path of ['terminal', 'today']) {
      expect(h.reads.slice(baseline)).toContainEqual(expect.objectContaining({ path, etag: 'W/"10.00"' }));
    }
  } finally { h.close(); }
});

it.each([304, 200])('rt03 在途条件轮询 %i 保留两页较新 SSE', async status => {
  const h = mockConnection();
  try {
    await advance(0);
    expectPrices(h.qc, '10.00');
    act(h.disconnect);
    await advance(3);
    const pending = deferred<void>();
    const baseline = h.reads.length;
    h.serve(async path => {
      await pending.promise;
      return status === 304 ? new Response(null, { status }) : h.response(path, '11.00');
    });
    await advance(15_000);
    expect(h.reads).toHaveLength(baseline + 2);
    const update = item(codes[0], '12.00', tradeDate + 'T11:29:45+08:00');
    createStreamConsumer(h.qc)(message('quote', { items: [update], data_as_of: update.t }));
    expectPrices(h.qc, '12.00');
    pending.resolve();
    await advance(0);
    expectPrices(h.qc, '12.00');
  } finally { h.close(); }
});

it('rt03 条件 304 提交前收到同 t 新价时，不把旧值写回', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const update = item(codes[0], '12.00', baseTime);
    const consume = createStreamConsumer(h.qc);
    for (const key of aggregateKeys) {
      const query = h.qc.getQueryCache().find({ queryKey: key })!;
      const commit = query.setData.bind(query);
      vi.spyOn(query, 'setData').mockImplementationOnce((data, options) => {
        consume(message('quote', { items: [update], data_as_of: update.t }));
        return commit(data, options);
      });
    }
    await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
    expectPrices(h.qc, '12.00');
    expect(h.reads.slice(-2).map(read => read.etag)).toEqual(['W/"10.00"', 'W/"10.00"']);
  } finally { h.close(); }
});

it.each(['stale', 'fresh', 'partial'] as const)('rt03 daily_bars %s 状态帧让两页读取 REST', async status => {
  const h = mockConnection('closed');
  try {
    await advance(0);
    expectPrices(h.qc, '10.00');
    const baseline = h.reads.length;
    h.serve(path => h.response(path, '21.00'));
    h.send('data_status', { dataset: 'daily_bars', data_status: status, data_as_of: null });
    await advance(0);
    expect(h.reads).toHaveLength(baseline + 2);
    expectPrices(h.qc, '21.00');
  } finally { h.close(); }
});

it('rt03 日线状态重读的正式收盘覆盖在途盘后报价', async () => {
  const h = mockConnection('closed');
  try {
    await advance(0);
    const pending = deferred<void>();
    const closeTime = tradeDate + 'T15:00:00+08:00';
    const final = row(codes[0], '21.00', closeTime);
    h.serve(async path => {
      await pending.promise;
      const result = { ...final, quote: { ...final.quote!, formal_close_at: closeTime } };
      return Response.json(snapshot(path, [result], 'closed'), { headers: { ETag: 'W/"final"' } });
    });
    h.send('data_status', { dataset: 'daily_bars', data_status: 'fresh', data_as_of: null }, '1');
    await advance(0);
    const update = item(codes[0], '15.00', tradeDate + 'T15:10:00+08:00');
    h.send('quote', { items: [update], data_as_of: update.t }, '2');
    await advance(0);
    expectPrices(h.qc, '15.00');
    pending.resolve();
    await advance(0);
    expectPrices(h.qc, '21.00');
    for (const rows of rowsIn(h.qc)) expect(rows?.[0].quote).toHaveProperty('formal_close_at', closeTime);
  } finally { h.close(); }
});

it('rt03 在途 SSE 不覆盖 REST 200 的明确空态', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const pending = deferred<void>();
    h.serve(async path => {
      await pending.promise;
      const unavailable = { ...row(codes[0]), quote: null, data_as_of: null, data_status: 'unavailable' as const };
      return Response.json(snapshot(path, [unavailable]), { headers: { ETag: 'W/"unavailable"' } });
    });
    h.send('data_status', { dataset: 'daily_bars', data_status: 'stale', data_as_of: null }, '1');
    await advance(0);
    const update = item(codes[0], '12.00', tradeDate + 'T11:29:45+08:00');
    h.send('quote', { items: [update], data_as_of: update.t }, '2');
    await advance(0);
    expectPrices(h.qc, '12.00');
    pending.resolve();
    await advance(0);
    for (const rows of rowsIn(h.qc)) {
      expect(rows?.[0]).toMatchObject({ quote: null, data_as_of: null, data_status: 'unavailable' });
    }
  } finally { h.close(); }
});

it('rt03 并发重连保留 reset 全量读，恢复后拒绝更旧项', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const first = item(codes[0], '12.00', tradeDate + 'T11:29:45+08:00');
    h.send('quote', { items: [first], data_as_of: first.t }, '4');
    await advance(0);
    expectPrices(h.qc, '12.00');
    const reset = deferred<void>();
    const restoredTime = tradeDate + 'T11:25:00+08:00';
    h.serve(async path => { await reset.promise; return h.response(path, '20.00', 'fixture-b', restoredTime); });
    h.send('reset', { reason: 'expired', latest_event_id: '8' }, '8');
    await advance(0);
    const requests = h.reads.slice(-2);
    expect(requests.map(read => read.etag)).toEqual([null, null]);
    expect(requests.map(read => read.cache)).toEqual(['no-store', 'no-store']);
    const duringReset = h.reads.length;
    act(h.disconnect);
    h.online();
    await advance(1);
    expect(h.attempts()).toBe(2);
    expect(h.reads).toHaveLength(duringReset);
    expect(requests.every(read => !read.signal?.aborted)).toBe(true);
    reset.resolve();
    await advance(0);
    expectPrices(h.qc, '20.00');
    const old = item(codes[0], '11.00', tradeDate + 'T11:20:00+08:00');
    h.send('quote', { items: [old], data_as_of: old.t }, '9');
    await advance(0);
    expectPrices(h.qc, '20.00');
  } finally { h.close(); }
});

it.each(['expired', 'unknown'] as const)('rt03 reset %s 取代在途轮询，保留重读期间的 daily_bars 通知', async reason => {
  const h = mockConnection();
  try {
    await advance(0);
    h.send('data_status', { dataset: 'daily_bars', data_status: 'stale', data_as_of: null }, '7');
    await advance(0);
    act(h.disconnect);
    await advance(3);
    const old = deferred<void>();
    h.serve(async path => { await old.promise; return h.response(path, '11.00'); });
    await advance(15_000);
    const polls = h.reads.slice(-2);
    expect(polls.map(read => read.etag)).toEqual(['W/"10.00"', 'W/"10.00"']);

    const reset = deferred<void>();
    const resetReads = h.reads.length;
    h.serve(async path => { await reset.promise; return h.response(path, '20.00'); });
    h.online();
    await advance(1_500);
    h.send('reset', { reason, latest_event_id: '9' }, '9');
    await advance(0);
    const resetRequests = h.reads.slice(resetReads);
    expect(polls.every(read => read.signal?.aborted)).toBe(true);
    expect(resetRequests.slice(-2).map(read => read.etag)).toEqual([null, null]);

    h.serve(path => h.response(path, '21.00'));
    h.send('data_status', { dataset: 'daily_bars', data_status: 'fresh', data_as_of: null }, '7');
    await advance(0);
    expect(h.reads.slice(-2).map(read => read.etag)).toEqual([null, null]);
    expectPrices(h.qc, '21.00');
    old.resolve();
    reset.resolve();
    await advance(0);
    expectPrices(h.qc, '21.00');
    const reads = h.reads.length;
    await advance(90_000);
    expect(h.reads).toHaveLength(reads);
  } finally { h.close(); }
});

it.each([304, 200])('rt03 切换账号后旧 HTTP %i 不恢复前账号 ETag', async status => {
  const pending = deferred<Response>();
  const headers: (string | null)[] = [];
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => {
    headers.push(new Headers(init?.headers).get('If-None-Match'));
    if (headers.length === 2) return pending.promise;
    const account = headers.length === 1 ? 'fixture-a' : 'fixture-b';
    return Response.json({ account }, { headers: { ETag: account } });
  });
  await request('GET', '/today');
  const old = expect(request('GET', '/today')).rejects.toMatchObject({ name: 'AbortError' });
  clearEtagCache();
  expect(await request('GET', '/today')).toEqual({ account: 'fixture-b' });
  pending.resolve(status === 304 ? new Response(null, { status }) : Response.json({ account: 'fixture-a' }, { headers: { ETag: 'fixture-a' } }));
  await old;
  expect(await request('GET', '/today')).toEqual({ account: 'fixture-b' });
  expect(headers).toEqual([null, 'fixture-a', null, 'fixture-b']);
});

it('reset 的完整 200 只覆盖请求前旧行，保留同账户在途新报价', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const pending = deferred<void>();
    h.serve(async path => { await pending.promise; return h.response(path, '20.00'); });
    h.send('reset', { reason: 'unknown', latest_event_id: '1' });
    await advance(0);
    expect(h.reads.slice(-2).map(read => read.etag)).toEqual([null, null]);
    const update = item(codes[0], '22.00', tradeDate + 'T11:29:45+08:00');
    h.send('quote', { items: [update], data_as_of: update.t }, '2');
    await advance(0);
    pending.resolve();
    await advance(0);
    expectPrices(h.qc, '22.00');
  } finally { h.close(); }
});

it('条件 200 期间同报价只改帧截至，保留新截至', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const pending = deferred<void>();
    h.serve(async path => { await pending.promise; return h.response(path); });
    h.send('data_status', { dataset: 'daily_bars', data_status: 'fresh', data_as_of: null });
    await advance(0);
    const frameAt = tradeDate + 'T11:18:00+08:00';
    h.send('quote', { items: [item(codes[0], '10.00', baseTime), item(codes[1], '10.00', frameAt)], data_as_of: frameAt }, '2');
    await advance(0);
    pending.resolve();
    await advance(0);
    expect(rowsIn(h.qc).map(rows => rows?.[0].data_as_of)).toEqual([frameAt, frameAt]);
  } finally { h.close(); }
});

it('清会话移除行情观察时钟和旧终端心跳截止', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    advanceQuoteObservation(h.qc, lunch);
    recordTerminalSessionCheck(h.qc, 'all', baseTime);
    refreshDueTerminalSessions(h.qc, lunch);
    expect(terminalSessionNeedsCheck(h.qc, 'all')).toBe(true);
    clearSessionQueries(h.qc);
    expect(quoteFreshnessAt(h.qc).now).toBeUndefined();
    expect(terminalSessionNeedsCheck(h.qc, 'all')).toBe(false);
  } finally { h.close(); }
});

it('已失效的读取不重试，未带 ETag 的新响应替换旧验证器', async () => {
  expect(shouldRetry(0, new DOMException('invalidated', 'AbortError'))).toBe(false);
  const validators: (string | null)[] = [];
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => {
    validators.push(new Headers(init?.headers).get('If-None-Match'));
    return Response.json({}, { headers: validators.length === 1 ? { ETag: 'first' } : {} });
  });
  for (let i = 0; i < 3; i++) await request('GET', '/today');
  expect(validators).toEqual([null, 'first', null]);
});

it('合法 quotes 状态沿用普通失效，畸形日线状态不取消请求', () => {
  const qc = seed();
  const inv = vi.spyOn(qc, 'invalidateQueries');
  const cancel = vi.spyOn(qc, 'cancelQueries');
  const consume = createStreamConsumer(qc);
  consume(message('data_status', { dataset: 'daily_bars' }));
  expect(inv).not.toHaveBeenCalled();
  consume(message('data_status', { dataset: 'quotes', data_status: 'stale', data_as_of: lunch }));
  expect(inv).toHaveBeenCalledTimes(2);
  expect(cancel).not.toHaveBeenCalled();
});

it('重复 reset 和卸载取消私有补读，迟到响应不能写入任一计数缓存', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const pending = deferred<Response>();
    const signals: (AbortSignal | null | undefined)[] = [];
    h.onCount(signal => { signals.push(signal); return pending.promise; });
    for (const id of ['7', '8']) {
      h.send('reset', { reason: 'expired', latest_event_id: id }, id);
      await advance(0);
      expect(h.reads.slice(-2).map(read => read.etag)).toEqual([null, null]);
    }
    expect(signals.map(signal => signal?.aborted)).toEqual([true, false]);
    h.unmount();
    expect(signals[1]?.aborted).toBe(true);
    const counts = () => h.qc.getQueriesData({ queryKey: ['notifications'] });
    const previous = counts();
    const reads = h.reads.length;
    pending.resolve(Response.json({ count: 88 }));
    await advance(90_000);
    expect(counts()).toEqual(previous);
    expect(h.reads).toHaveLength(reads);
  } finally { h.close(); }
});

it('全量通知补读期间重连，完成后核实新连接的未读数', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const pending = deferred<Response>();
    let calls = 0;
    h.onCount(async () => ++calls === 1 ? pending.promise : Response.json({ count: 2 }));
    h.send('reset', { reason: 'unknown', latest_event_id: '7' }, '7');
    await advance(0);
    act(h.disconnect);
    h.online();
    await advance(1);
    expect(calls).toBe(1);
    pending.resolve(Response.json({ count: 1 }));
    await advance(0);
    expect(calls).toBe(2);
    expect(h.qc.getQueryData(['notifications', 'unread-count'])).toEqual({ count: 2 });
  } finally { h.close(); }
});

it('混合帧按项取最新微秒，后到的旧项不能覆盖聚合与个股', () => {
  const qc = seed();
  const key = ['quotes', codes[0]];
  qc.setQueryData(key, { ...item(codes[0], '10.00', baseTime), data_status: 'fresh', data_as_of: baseTime });
  const newest = item(codes[0], '13.00', tradeDate + 'T11:29:45.000002+08:00');
  const older = item(codes[0], '11.00', tradeDate + 'T03:29:45.000001Z');
  const consume = createStreamConsumer(qc);
  consume(message('quote', { items: [newest, { ...newest, t: null }, older], data_as_of: older.t }));
  consume(message('quote', { items: [older], data_as_of: older.t }, '2'));
  for (const rows of rowsIn(qc)) expect(rows?.[0].quote).toMatchObject(freshQuote(newest));
  expect(qc.getQueryData(key)).toMatchObject(freshQuote(newest));
});

it('reset 仅一页完成时，quotes 状态帧及随后的日线帧继续全量恢复', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const pending = deferred<void>();
    h.serve(async path => {
      if (path === 'today') await pending.promise;
      return h.response(path, '11.00');
    });
    h.send('reset', { reason: 'expired', latest_event_id: '7' }, '7');
    await advance(0);
    expect(rowsIn(h.qc).map(rows => rows?.[0].quote?.price)).toEqual(['11.00', '10.00']);
    h.send('data_status', { dataset: 'quotes', data_status: 'stale', data_as_of: lunch }, '8');
    await advance(0);
    expect(h.reads.slice(-2).map(read => read.etag)).toEqual([null, null]);
    h.serve(path => h.response(path, '22.00'));
    h.send('data_status', { dataset: 'daily_bars', data_status: 'fresh', data_as_of: lunch }, '9');
    await advance(0);
    expect(h.reads.slice(-2).map(read => read.etag)).toEqual([null, null]);
    pending.resolve();
    await advance(0);
    expectPrices(h.qc, '22.00');
  } finally { h.close(); }
});
