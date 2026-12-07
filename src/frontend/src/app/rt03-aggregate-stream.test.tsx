import { act, render, renderHook, waitFor } from '@testing-library/react';
import { QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { clearEtagCache, request } from '../api/client';
import { qk, useTerminal, useToday } from '../api/queries';
import type { StreamEventMap } from '../api/streamTypes';
import type { Me, TerminalResponse, TerminalRow, TodayResponse } from '../api/types';
import { terminalQuoteDisplay } from '../features/terminal/terminalQuoteDisplay';
import { advance } from '../test/timing';
import { advanceQuoteObservation, quoteFreshnessAt } from '../lib/quoteDisplay';
import { recordTerminalSessionCheck, refreshDueTerminalSessions, terminalSessionNeedsCheck } from '../lib/terminalSessionCheck';
import { shouldRetry } from '../api/errorPolicy';
import { clearSessionQueries, confirmSessionUser, confirmedSessionUser, makeQueryClient } from './queryClient';
import { streamConfig } from './streamContext';
import { createStreamConsumer, resyncAfterReconnect } from './streamEvents';
import { AppProviders } from './AppProviders';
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

function mockConnection(session: TodayResponse['session'] = 'morning', firstResponse?: (path: string) => Response) {
  const qc = makeQueryClient(true);
  const reads: { path: string; at: number; etag: string | null; signal?: AbortSignal | null; cache?: RequestCache }[] = [];
  let send: ((event: string, data: unknown, id?: string) => void) | undefined;
  let close: (() => void) | undefined;
  let countResponse: ((signal?: AbortSignal | null) => Promise<Response>) | undefined;
  let streamAttempts = 0;
  let online = true;
  let serve = (path: string, etag: string | null): Response | Promise<Response> =>
    etag ? new Response(null, { status: 304 }) : firstResponse?.(path) ?? response(path);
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
    [valid, '坏帧时间'],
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

it('条件 200 期间同报价不借用邻行的截至', async () => {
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
    expect(rowsIn(h.qc).map(rows => rows?.[0].data_as_of)).toEqual([baseTime, baseTime]);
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

it.each([
  { status: 200, via: 'storage' }, { status: 304, via: 'storage' }, { status: 200, via: 'me' },
])('换用户经 $via 停止旧流，丢弃迟到 $status 并清除条件头', async ({ status, via }) => {
  const { AppShell } = await import('../components/AppShell');
  const { MemoryRouter } = await import('react-router');
  const qc = makeQueryClient(true);
  let subject = 'fixture-a';
  const pending = deferred<Response>();
  let hold = false;
  const validators: (string | null)[] = [];
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init) => {
    const path = new URL(String(url)).pathname;
    if (path.endsWith('/me')) return Response.json({ id: subject, role: 'user', display_name: subject });
    if (path.endsWith('/today')) {
      validators.push(new Headers(init?.headers).get('If-None-Match'));
      return hold ? pending.promise : Response.json({ subject }, { headers: { ETag: subject } });
    }
    return Response.json({ count: 0, items: [] });
  });
  const view = render(<AppProviders client={qc}><MemoryRouter><AppShell /></MemoryRouter></AppProviders>);
  try {
    await waitFor(() => expect(qc.getQueryData(qk.me)).toMatchObject({ id: subject }));
    const consume = createStreamConsumer(qc);
    await request('GET', '/today');
    hold = true;
    const delayed = request('GET', '/today').then(() => 'committed', e => e.name);
    subject = 'fixture-b';
    if (via === 'me') await act(() => qc.refetchQueries({ queryKey: qk.me, exact: true }));
    else act(() => window.dispatchEvent(new StorageEvent('storage', { key: 'ashare-session-invalidation', newValue: '1' })));
    await waitFor(() => expect(qc.getQueryData(qk.me)).toMatchObject({ id: subject }));
    consume(message('heartbeat', { at: lunch }));
    expect(quoteFreshnessAt(qc).now).toBeUndefined();
    hold = false;
    expect(await request('GET', '/today')).toEqual({ subject });
    pending.resolve(status === 304 ? new Response(null, { status }) : Response.json({ subject: 'fixture-a' }));
    expect(await delayed).toBe('AbortError');
    expect(validators).toEqual([null, 'fixture-a', null]);
  } finally { view.unmount(); qc.clear(); }
});

describe('审查反例', () => {
  it('普通条件 200 收到旧项时保留请求开始前已展示的较新报价', async () => {
    const h = mockConnection();
    try {
      await advance(0);
      const update = item(codes[0], '22.00', tradeDate + 'T11:29:45+08:00');
      h.send('quote', { items: [update], data_as_of: update.t }, '8');
      await advance(0);
      expectPrices(h.qc, '22.00');
      h.serve(path => h.response(path, '11.00'));
      await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
      expect(h.reads.slice(-2).every(read => read.etag !== null)).toBe(true);
      expectPrices(h.qc, '22.00');
    } finally { h.close(); }
  });

  it('盘中 SSE 保留合法可空价量字段', () => {
    const qc = seed();
    const update = { ...item(codes[0], '22.00', tradeDate + 'T11:29:45+08:00'), change_pct: null };
    createStreamConsumer(qc)(message('quote', { items: [update], data_as_of: update.t }));
    expectPrices(qc, '22.00');
  });

  it('畸形十进制报价不能写进两页缓存', () => {
    const qc = seed();
    const invalid = item(codes[0], 'not-a-decimal', tradeDate + 'T11:29:45+08:00');
    createStreamConsumer(qc)(message('quote', { items: [invalid], data_as_of: invalid.t }));
    expectPrices(qc, '10.00');
  });

  it('块截至异常仍应用可信项，且不采信异常截至', () => {
    const qc = seed();
    const update = item(codes[0], '22.00', tradeDate + 'T11:29:45+08:00');
    const badBlock = tradeDate + 'T10:00:00+08:00';
    createStreamConsumer(qc)(message('quote', { items: [update], data_as_of: badBlock }));
    expectPrices(qc, '22.00');
    for (const rows of rowsIn(qc)) expect(rows?.[0].data_as_of).not.toBe(badBlock);
  });

  it('未来心跳与未来项不写入计龄或行情', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(lunch));
    const qc = seed();
    const consume = createStreamConsumer(qc);
    const nextDay = '2026-11-03T12:00:00+08:00';
    consume(message('heartbeat', { at: nextDay }));
    const update = item(codes[0], '22.00', nextDay);
    consume(message('quote', { items: [update], data_as_of: nextDay }, '2'));
    expect({ now: quoteFreshnessAt(qc).now, prices: rowsIn(qc).map(rows => rows?.[0].quote?.price) })
      .toEqual({ now: undefined, prices: ['10.00', '10.00'] });
  });

  it('同瞬时同价量不同十进制写法保留收盘证据', () => {
    const time = tradeDate + 'T15:00:00+08:00';
    const original = row(codes[0], '10.00', time);
    const qc = seed([{ ...original, quote: { ...original.quote!, formal_close_at: time } }], 'closed');
    const update = item(codes[0], '10.0', new Date(time).toISOString());
    createStreamConsumer(qc)(message('quote', { items: [update], data_as_of: update.t }));
    for (const rows of rowsIn(qc)) expect(rows?.[0].quote).toHaveProperty('formal_close_at', time);
  });

  it('坏项帧不会占用后来合法重发的 id', () => {
    const qc = seed();
    const consume = createStreamConsumer(qc);
    consume(message('quote', { items: [], data_as_of: lunch }, '8'));
    const update = item(codes[0], '22.00', tradeDate + 'T11:29:45+08:00');
    consume(message('quote', { items: [update], data_as_of: update.t }, '8'));
    expectPrices(qc, '22.00');
  });

  it('正式收盘提交后的旧盘后重放不能清除正式证明', async () => {
    const h = mockConnection('closed');
    try {
      await advance(0);
      const close = tradeDate + 'T15:00:00+08:00';
      const final = row(codes[0], '21.00', close);
      h.serve(path => Response.json(snapshot(path, [{ ...final, quote: { ...final.quote!, formal_close_at: close } }], 'closed'), { headers: { ETag: 'W/"final"' } }));
      h.send('data_status', { dataset: 'daily_bars', data_status: 'fresh', data_as_of: close }, '1');
      await advance(0);
      expectPrices(h.qc, '21.00');
      const replay = item(codes[0], '15.00', tradeDate + 'T15:10:00+08:00');
      h.send('quote', { items: [replay], data_as_of: replay.t }, '2');
      await advance(0);
      expectPrices(h.qc, '21.00');
      h.serve(() => new Response(null, { status: 304 }));
      await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
      expectPrices(h.qc, '21.00');
      for (const rows of rowsIn(h.qc)) expect(rows?.[0].quote?.formal_close_at).toBe(close);
    } finally { h.close(); }
  });
});

describe('补充审查反例', () => {
  it('后到的较低事件号不能覆盖同瞬时较新的更正价', () => {
    const qc = seed();
    const consume = createStreamConsumer(qc);
    const newer = item(codes[0], '22.00', baseTime);
    consume(message('quote', { items: [newer], data_as_of: newer.t }, '9'));
    consume(message('quote', { items: [{ ...newer, price: '11.00' }], data_as_of: newer.t }, '8'));
    expectPrices(qc, '22.00');
  });

  it('午休原 200 证明旧价超龄时，新盘中报价可解除服务端 stale', async () => {
    const old = tradeDate + 'T11:29:50+08:00';
    const initial = [row(codes[0], '10.00', old), row(codes[1])]
      .map(r => ({ ...r, data_status: 'stale' as const }));
    const h = mockConnection('lunch_break', path => Response.json(snapshot(path, initial)));
    vi.setSystemTime(new Date(lunch));
    try {
      await advance(0);
      expect(h.reads.map(read => read.path)).toEqual(['terminal', 'today']);
      for (const rows of rowsIn(h.qc)) expect(rows?.map(r => r.data_status)).toEqual(['stale', 'stale']);
      const fresh = item(codes[0], '22.00', tradeDate + 'T11:29:59+08:00');
      const stale = item(codes[1], '11.00', tradeDate + 'T11:20:00+08:00');
      h.send('quote', { items: [fresh, stale], data_as_of: stale.t });
      await advance(0);
      expectPrices(h.qc, '22.00');
      for (const rows of rowsIn(h.qc)) {
        expect(rows?.map(r => r.quote?.t)).toEqual([fresh.t, stale.t]);
        expect(rows?.map(r => r.data_status)).toEqual(['fresh', 'stale']);
      }
    } finally { h.close(); }
  });

  it('缺少原 200 时，新盘中报价仍保留未知原因的服务端 stale', () => {
    vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(lunch) });
    const initial = { ...row(codes[0]), data_status: 'stale' as const };
    const qc = seed([initial]);
    const fresh = item(codes[0], '22.00', tradeDate + 'T11:29:59+08:00');
    createStreamConsumer(qc)(message('quote', { items: [fresh], data_as_of: fresh.t }));
    expectPrices(qc, '22.00');
    for (const rows of rowsIn(qc)) expect(rows?.map(r => r.data_status)).toEqual(['stale']);
  });

  it('明确空态提交后旧重放不恢复已撤下的行情', async () => {
    const h = mockConnection();
    try {
      await advance(0);
      const old = item(codes[0], '22.00', tradeDate + 'T11:29:45+08:00');
      const empty = { ...row(codes[0]), quote: null, data_as_of: null, data_status: 'unavailable' as const };
      h.serve(path => Response.json(snapshot(path, [empty]), { headers: { ETag: 'empty' } }));
      h.send('data_status', { dataset: 'daily_bars', data_status: 'stale', data_as_of: null }, '1');
      await advance(0);
      for (const rows of rowsIn(h.qc)) expect(rows?.[0].quote).toBeNull();
      h.send('quote', { items: [old], data_as_of: old.t }, '2');
      await advance(0);
      for (const rows of rowsIn(h.qc)) expect(rows?.[0].quote).toBeNull();
      h.serve(() => new Response(null, { status: 304 }));
      await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
      for (const rows of rowsIn(h.qc)) expect(rows?.[0]).toMatchObject({ quote: null, data_status: 'unavailable' });
    } finally { h.close(); }
  });
});

it('审查反例：正常重连替换重连前尚无快照的旧读', async () => {
  vi.useFakeTimers();
  const qc = makeQueryClient(true);
  const initial = deferred<Response>();
  const reads: string[] = [];
  vi.spyOn(globalThis, 'fetch').mockImplementation(async url => {
    const path = new URL(String(url)).pathname.split('/').at(-1)!;
    if (path === 'unread-count') return Response.json({ count: 0 });
    if (path === 'notifications') return Response.json({ items: [], next_cursor: null });
    reads.push(path);
    if (reads.filter(x => x === path).length === 1) return (await initial.promise).clone();
    return Response.json(snapshot(path, [row(codes[0], '22.00')]), { headers: { ETag: 'new' } });
  });
  const view = renderHook(() => [useTerminal('all'), useToday()], {
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
  try {
    await advance(0);
    expect(reads).toEqual(['terminal', 'today']);
    await act(async () => { await resyncAfterReconnect(qc); });
    await advance(0);
    initial.resolve(Response.json(snapshot('terminal', [row(codes[0], '11.00')])));
    await advance(0);
    expect(qc.getQueryData<TerminalResponse>(aggregateKeys[0])?.rows[0].quote?.price).toBe('22.00');
    expect(reads).toEqual(['terminal', 'today', 'terminal', 'today']);
  } finally { view.unmount(); qc.clear(); }
});

it('混合帧按项及同码建议截至取最早瞬时，忽略邻码的最小值', () => {
  const suggested = tradeDate + 'T03:24:00Z';
  const suggestion: TerminalRow['suggestion'] = {
    id: 'fictional-suggestion', created_at: lunch, status: 'active', consensus: 'single',
    actions: [], executability_status: 'executable', divergent_dimensions: [], top_score: null,
  };
  const qc = seed([{ ...row(codes[0]), suggestion }, row(codes[1])]);
  qc.setQueryData(qk.suggestion(suggestion.id), { id: suggestion.id, security_code: codes[0], data_as_of: suggested });
  const newer = item(codes[0], '22', tradeDate + 'T11:29:45+08:00');
  const older = item(codes[1], '11', tradeDate + 'T11:20:00+08:00');
  createStreamConsumer(qc)(message('quote', { items: [newer, older], data_as_of: new Date(older.t).toISOString() }));
  for (const rows of rowsIn(qc)) expect(rows?.map(r => r.data_as_of)).toEqual([suggested, older.t]);
});

it.each(['price', 'amount', 'change_pct'])('%s 坏值只隔离当项，另一项的 null 幅额保留', field => {
  for (const invalid of ['', '  ', 'NaN', 'Infinity', '1x', undefined]) {
    const qc = seed();
    const valid = { ...item(codes[1], '12', baseTime), amount: null, change_pct: null };
    const bad = { ...item(codes[0], '99', baseTime), [field]: invalid };
    createStreamConsumer(qc)(message('quote', { items: [bad, valid], data_as_of: baseTime }));
    for (const rows of rowsIn(qc)) {
      expect(rows?.[0].quote?.price).toBe('10.00');
      expect(rows?.[1].quote).toMatchObject({ price: '12', amount: null, change_pct: null });
    }
    qc.clear();
  }
});

it('SSE price:null 清空两聚合当项价格与收盘证据，另一项的 null 幅额保留', () => {
  const close = tradeDate + 'T15:00:00+08:00';
  const initial = row(codes[0], '10.00', close);
  const qc = seed([
    { ...initial, quote: { ...initial.quote!, closing_snapshot_at: close, formal_close_at: close } },
    row(codes[1], '10.00', close),
  ], 'closed');
  const first = { price: null, change_pct: '-1.25', amount: '6789.50', t: tradeDate + 'T15:01:00+08:00' };
  const second = { price: '12', change_pct: null, amount: null, t: tradeDate + 'T15:02:00+08:00' };

  createStreamConsumer(qc)(message('quote', {
    items: [{ ...item(codes[0], '10.00', first.t), ...first }, { ...item(codes[1], '12', second.t), ...second }],
    data_as_of: first.t,
  }));

  for (const rows of rowsIn(qc)) {
    const quote = rows?.[0].quote;
    expect.soft(quote).toHaveProperty('price', null);
    expect.soft(quote).toMatchObject(first);
    expect.soft(quote).not.toHaveProperty('closing_snapshot_at');
    expect.soft(quote).not.toHaveProperty('formal_close_at');
    expect.soft(rows?.[1].quote).toMatchObject(second);
    expect.soft(rows?.map(row => row.data_as_of)).toEqual([first.t, second.t]);
  }
  qc.clear();
});

it('同瞬时按完整十进制事件序号接管，畸形 reset 不清空去重', () => {
  const qc = seed();
  const reset = vi.fn();
  const consume = createStreamConsumer(qc, reset);
  const send = (id: string, price: string) => consume(message('quote', { items: [item(codes[0], price, baseTime)], data_as_of: baseTime }, id));
  send('9007199254740993', '22');
  consume(message('reset', { reason: ['expired'], latest_event_id: '8' }));
  send('9007199254740992', '11');
  expectPrices(qc, '22');
  send('9007199254740994', '23');
  expectPrices(qc, '23');
  expect(reset).not.toHaveBeenCalled();
});

it.each(['no_source', 'not_yet_published', 'data_licence_unavailable'] as const)(
  '个股 %s 的 304 依最新 HTTP 缺口选择空态或同码 SSE', async reason => {
    const { mk, useQuote } = await import('../api/marketQueries');
    const qc = makeQueryClient(true);
    const key = mk.quote(codes[0]);
    const empty = { ...item(codes[0], '10', baseTime), price: null, change_pct: null, volume: null,
      amount: null, t: null, data_as_of: null, data_status: 'unavailable', gaps: [{ key: 'quotes', reason, message: '虚构缺口' }] };
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => new Headers(init?.headers).has('If-None-Match')
      ? new Response(null, { status: 304 }) : Response.json({ items: [empty] }, { headers: { ETag: 'fixture' } }));
    const view = renderHook(() => useQuote(codes[0]), {
      wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
    });
    try {
      await waitFor(() => expect(qc.getQueryData(key)).toEqual(empty));
      const update = item(codes[0], '22', lunch);
      const consume = createStreamConsumer(qc);
      consume(message('quote', { items: [update], data_as_of: lunch }));
      consume(message('heartbeat', { at: lunch }));
      expect(qc.getQueryData(key)).toMatchObject({ price: '22', t: lunch, gaps: empty.gaps, data_status: 'unavailable' });
      await act(async () => { await view.result.current.refetch(); });
      expect(qc.getQueryData(key)).toMatchObject(reason === 'data_licence_unavailable' ? empty
        : { price: '22', t: lunch, data_as_of: lunch, gaps: empty.gaps, data_status: 'unavailable' });
    } finally { view.unmount(); qc.clear(); }
  });

it('游标只跟随可投影帧，过期、未知 reset 均清零', async () => {
  const { startEventStream } = await import('../lib/eventStream');
  const qc = seed();
  let writer!: ReadableStreamDefaultController<Uint8Array>;
  const stream = startEventStream({
    fetchImpl: async () => new Response(new ReadableStream({ start(c) { writer = c; } }), {
      headers: { 'Content-Type': 'text/event-stream' },
    }),
    onMessage: createStreamConsumer(qc),
  });
  const send = async (id: string, event: string, data: unknown) => {
    writer.enqueue(new TextEncoder().encode(`id: ${id}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
    await new Promise(resolve => setTimeout(resolve, 0));
  };
  const high = '9007199254740993';
  const low = '9007199254740992';
  const frame = (code: string) => ({ items: [item(code, '12', baseTime)], data_as_of: baseTime });
  try {
    await send(high, 'quote', { items: [], data_as_of: baseTime });
    expect(stream.lastEventId()).toBeNull();
    await send(high, 'quote', frame('999995.SH'));
    expect(stream.lastEventId()).toBeNull();
    await send(high, 'quote', frame(codes[0]));
    await send(low, 'quote', frame(codes[1]));
    expectPrices(qc, '12');
    expect(stream.lastEventId()).toBe(high);
    await send('bad', 'quote', frame(codes[0]));
    await send(low, 'reset', { reason: ['expired'], latest_event_id: null });
    expect(stream.lastEventId()).toBe(high);
    for (const reason of ['expired', 'unknown']) {
      await send(high, 'reset', { reason, latest_event_id: null });
      expect(stream.lastEventId()).toBeNull();
      await send(low, 'quote', frame(codes[1]));
      expect(stream.lastEventId()).toBe(low);
    }
  } finally { stream.stop(); writer.close(); qc.clear(); }
});

it('连续两次真实重连替换前代请求，卸载取消最后一代', async () => {
  const h = mockConnection();
  const pending = deferred<void>();
  try {
    await advance(0);
    h.serve(async path => { await pending.promise; return h.response(path, '11'); });
    act(h.disconnect);
    h.online();
    await advance(1);
    const first = h.reads.slice(-2);
    act(h.disconnect);
    h.online();
    await advance(2);
    const second = h.reads.slice(-2);
    expect(h.attempts()).toBe(3);
    expect(first.every(read => read.signal?.aborted)).toBe(true);
    expect(second.every(read => !read.signal?.aborted)).toBe(true);
    h.unmount();
    expect(second.every(read => read.signal?.aborted)).toBe(true);
    pending.resolve();
    await advance(0);
    expectPrices(h.qc, '10.00');
  } finally { pending.resolve(); h.close(); }
});

it('首次 HTTP 明确空态后只有晚于水位且获许可的项可以恢复', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const empty = { ...row(codes[0]), quote: null, data_as_of: null, data_status: 'unavailable' as const };
    for (const licensed of [false, true]) {
      h.serve(path => Response.json({ ...snapshot(path, [empty]), gaps: licensed ? [] : [
        { key: 'quotes', reason: 'data_licence_unavailable', message: '虚构授权缺口' },
      ] }, { headers: { ETag: 'empty' } }));
      await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
      const time = tradeDate + 'T12:00:01+08:00';
      const patch = item(codes[0], '13', time);
      h.send('quote', { items: [patch], data_as_of: time }, licensed ? '3' : '2');
      await advance(0);
      h.serve(() => new Response(null, { status: 304 }));
      await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
      for (const rows of rowsIn(h.qc)) {
        if (licensed) expect(rows?.[0]).toMatchObject({ quote: { price: '13' }, data_as_of: time, data_status: 'fresh' });
        else expect(rows?.[0]).toMatchObject({ quote: null, data_status: 'unavailable' });
      }
    }
  } finally { h.close(); }
});

it('reset 重建成员集合，同时保留请求前已展示的同码新报价', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const update = item(codes[0], '22', tradeDate + 'T11:29:45+08:00');
    h.send('quote', { items: [update], data_as_of: update.t });
    await advance(0);
    h.serve(path => Response.json(snapshot(path, [row(codes[1]), row(codes[0], '11')])));
    h.send('reset', { reason: 'unknown', latest_event_id: null }, '2');
    await advance(0);
    for (const rows of rowsIn(h.qc)) {
      expect(rows?.map(r => [r.security_code, r.quote?.price])).toEqual([[codes[1], '10.00'], [codes[0], '22']]);
    }
    expect(h.reads.slice(-2).map(r => r.etag)).toEqual([null, null]);
  } finally { h.close(); }
});

it('项、帧、心跳分别应用微秒上界和公历校验，保留合法原串', () => {
  vi.useFakeTimers({ now: Date.parse(lunch) });
  const limit = tradeDate + 'T04:05:00.000000Z';
  const good = item(codes[0], '22', limit);
  for (const bad of [tradeDate + 'T12:05:00.000001+08:00', '2026-02-30T12:05:00+08:00', tradeDate + 'T12:04:00', null]) {
    const qc = seed();
    const consume = createStreamConsumer(qc);
    consume(message('heartbeat', { at: bad }));
    consume(message('quote', { items: [good], data_as_of: bad }));
    consume(message('quote', { items: [{ ...good, t: bad }], data_as_of: limit }));
    expectPrices(qc, '10.00');
    expect(quoteFreshnessAt(qc).now).toBeUndefined();
    consume(message('heartbeat', { at: limit }));
    consume(message('quote', { items: [good], data_as_of: limit }));
    expect(quoteFreshnessAt(qc).now).toEqual(new Date(limit));
    for (const rows of rowsIn(qc)) expect(rows?.[0]).toMatchObject({ quote: { t: limit, price: '22' }, data_as_of: limit });
    qc.clear();
  }
});

const nextUser: Me = {
  id: 'fixture-b', username: 'fixture-b', display_name: '虚构用户乙', role: 'user',
  status: 'approved', entitlements: {}, data_licence_status: 'not_set',
};

it.each([
  { outcome: '删除 Cookie 最后生效', subject: undefined, navigations: 1 },
  { outcome: '后到登录 Cookie 仍有效', subject: nextUser, navigations: 0 },
])('前一会话的登出 204 正常结算并复核 /me：$outcome', async ({ subject, navigations }) => {
  const { useLogout } = await import('../api/accountQueries');
  const qc = makeQueryClient(true);
  const pending = deferred<Response>();
  const verification = deferred<Response>();
  const onLoggedOut = vi.fn();
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation((url, init) => {
    const path = new URL(String(url)).pathname;
    if (path === '/api/v1/auth/logout' && init?.method === 'POST') return pending.promise;
    if (path === '/api/v1/me' && init?.method === 'GET') return verification.promise;
    throw new Error('意外的会话请求');
  });
  const view = renderHook(() => useLogout(onLoggedOut), {
    wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
  try {
    const finished = view.result.current.mutateAsync().catch(error => error.name);
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    clearSessionQueries(qc);
    qc.setQueryData(qk.me, nextUser);
    confirmSessionUser(qc, nextUser.id);
    qc.setQueryData(aggregateKeys[0], snapshot('terminal', [row(codes[0])], 'morning', nextUser.id));
    await act(async () => {
      pending.resolve(new Response(null, { status: 204 }));
      expect(await finished).toBeUndefined();
    });
    expect(qc.getQueryData(qk.me)).toBeUndefined();
    expect(qc.getQueryData(aggregateKeys[0])).toBeUndefined();
    expect(onLoggedOut).not.toHaveBeenCalled();
    expect(fetch).toHaveBeenCalledTimes(2);
    const [url, init] = fetch.mock.calls[1];
    expect(url).toBe(new URL('/api/v1/me', window.location.origin).href);
    expect([init?.method, init?.credentials, init?.cache, new Headers(init?.headers).get('If-None-Match')])
      .toEqual(['GET', 'same-origin', 'no-store', null]);

    await act(async () => {
      verification.resolve(subject ? Response.json(subject) : Response.json({
        error: { code: 'AUTH_REQUIRED', message: '请登录', details: null },
      }, { status: 401 }));
    });
    await waitFor(() => expect(qc.isFetching({ queryKey: qk.me })).toBe(0));
    expect(qc.getQueryData(qk.me)).toEqual(subject);
    expect(confirmedSessionUser(qc)).toBe(subject?.id);
    expect(onLoggedOut).toHaveBeenCalledTimes(navigations);
  } finally { view.unmount(); qc.clear(); }
});

it('旧会话的登出失败不清除已认证的新主体', async () => {
  const { useLogout } = await import('../api/accountQueries');
  const qc = makeQueryClient(true);
  const pending = deferred<Response>();
  const onLoggedOut = vi.fn();
  const fetch = vi.spyOn(globalThis, 'fetch').mockReturnValue(pending.promise);
  const view = renderHook(() => useLogout(onLoggedOut), {
    wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
  try {
    const finished = view.result.current.mutateAsync().catch(error => error.name);
    await waitFor(() => expect(fetch).toHaveBeenCalledOnce());
    clearSessionQueries(qc);
    qc.setQueryData(qk.me, nextUser);
    confirmSessionUser(qc, nextUser.id);
    await act(async () => {
      pending.resolve(new Response(null, { status: 500 }));
      expect(await finished).toBe('AbortError');
    });
    expect(qc.getQueryData(qk.me)).toEqual(nextUser);
    expect(confirmedSessionUser(qc)).toBe(nextUser.id);
    expect(fetch).toHaveBeenCalledOnce();
    expect(onLoggedOut).not.toHaveBeenCalled();
  } finally { view.unmount(); qc.clear(); }
});

it('显式取消的旧会话登出即使收到 204 也仍然取消', async () => {
  const qc = makeQueryClient(true);
  const pending = deferred<Response>();
  const fetch = vi.spyOn(globalThis, 'fetch').mockReturnValue(pending.promise);
  const controller = new AbortController();
  try {
    const finished = request('POST', '/auth/logout', { signal: controller.signal }).catch(error => error.name);
    expect(fetch).toHaveBeenCalledOnce();
    clearSessionQueries(qc);
    qc.setQueryData(qk.me, nextUser);
    confirmSessionUser(qc, nextUser.id);
    controller.abort();
    pending.resolve(new Response(null, { status: 204 }));
    expect(await finished).toBe('AbortError');
    expect(qc.getQueryData(qk.me)).toEqual(nextUser);
    expect(confirmedSessionUser(qc)).toBe(nextUser.id);
    expect(fetch).toHaveBeenCalledOnce();
  } finally { qc.clear(); }
});

it.each([200, 304])('旧归属的迟到 %i 被拒后，下次两页复核也不能复用旧实体', async status => {
  const h = mockConnection();
  const gate = deferred<void>();
  try {
    await advance(0);
    h.serve(async path => {
      await gate.promise;
      return status === 304 ? new Response(null, { status }) : h.response(path, '11');
    });
    const old = h.qc.refetchQueries({ type: 'active' });
    await advance(0);
    act(() => {
      for (const key of aggregateKeys) {
        h.qc.setQueryData(key, snapshot(key[0], [row(codes[0], '20')], 'morning', 'fixture-b'));
      }
    });
    gate.resolve();
    await act(async () => { await old; });
    expectPrices(h.qc, '20');
    h.serve((path, etag) => etag ? new Response(null, { status: 304 }) : h.response(path, '21', 'fixture-b'));
    await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
    expect(h.reads.slice(-2).map(read => read.etag)).toEqual([null, null]);
    expectPrices(h.qc, '21');
  } finally { gate.resolve(); h.close(); }
});

it('较旧普通 200 保留已展示的 REST 正式报价时也保留其来源保护', async () => {
  const h = mockConnection('closed');
  try {
    await advance(0);
    const close = tradeDate + 'T15:00:00+08:00';
    const final = row(codes[0], '21.00', close);
    final.quote!.formal_close_at = close;
    h.serve(path => Response.json(snapshot(path, [final], 'closed')));
    await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
    h.serve(path => h.response(path, '11.00'));
    await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
    expectPrices(h.qc, '21.00');
    const late = item(codes[0], '15.00', tradeDate + 'T15:10:00+08:00');
    h.send('quote', { items: [late], data_as_of: late.t });
    await advance(0);
    h.serve(() => new Response(null, { status: 304 }));
    await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
    for (const rows of rowsIn(h.qc)) expect(rows?.[0].quote).toEqual(final.quote);
  } finally { h.close(); }
});

const sameSuggestion: NonNullable<TerminalRow['suggestion']> = {
  id: 'fixture-suggestion', created_at: baseTime, status: 'active', consensus: 'single',
  actions: [], executability_status: 'executable', divergent_dimensions: [], top_score: null,
};

it('普通 200 虽沿用同一码的新报价，也须采用同一建议最新的已知截至', async () => {
  const h = mockConnection();
  try {
    await advance(0);
    const older = tradeDate + 'T11:10:00+08:00';
    const updated = tradeDate + 'T11:15:00+08:00';
    const serve = (at: string) => h.serve(path => Response.json(snapshot(path, [
      { ...row(codes[0]), suggestion: sameSuggestion, data_as_of: at },
    ]), { headers: { ETag: at } }));
    serve(older);
    await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
    const fresh = item(codes[0], '23', lunch);
    h.send('quote', { items: [fresh], data_as_of: lunch });
    await advance(0);
    serve(updated);
    await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
    h.serve(() => new Response(null, { status: 304 }));
    await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
    for (const rows of rowsIn(h.qc)) expect(rows?.[0]).toMatchObject({ quote: { t: lunch, price: '23' }, data_as_of: updated });
  } finally { h.close(); }
});

it('聚合页卸载后，迟到的建议补读不能修改行截至或填充私有详情', async () => {
  const h = mockConnection();
  const detail = deferred<Response>();
  try {
    await advance(0);
    h.serve(path => path === sameSuggestion.id ? detail.promise : Response.json(snapshot(path, [
      { ...row(codes[0]), suggestion: sameSuggestion },
    ])));
    await act(async () => { await h.qc.refetchQueries({ type: 'active' }); });
    h.send('quote', { items: [item(codes[0], '24', lunch)], data_as_of: lunch });
    await advance(0);
    const requests = h.reads.filter(read => read.path === sameSuggestion.id);
    expect(requests).toHaveLength(1);
    const before = rowsIn(h.qc);
    h.unmount();
    detail.resolve(Response.json({ id: sameSuggestion.id, security_code: codes[0], data_as_of: lunch }));
    await advance(0);
    expect(requests[0].signal?.aborted).toBe(true);
    expect(rowsIn(h.qc)).toEqual(before);
    expect(h.qc.getQueryData(qk.suggestion(sameSuggestion.id))).toBeUndefined();
  } finally { h.close(); }
});

it('本标签已发更新信号时忽略排队的旧广播，存储拒写也不打断本地会话', async () => {
  const { listenForSessionChanges, sessionGeneration, signalSessionChange } = await import('./queryClient');
  const qc = makeQueryClient(true);
  const stop = listenForSessionChanges(qc);
  const key = 'ashare-session-invalidation';
  try {
    signalSessionChange();
    expect(sessionGeneration(qc)).toBe(0);
    window.dispatchEvent(new StorageEvent('storage', { key, newValue: 'earlier', storageArea: localStorage }));
    expect(sessionGeneration(qc)).toBe(0);
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('unavailable', 'QuotaExceededError'); });
    expect(signalSessionChange).not.toThrow();
  } finally { stop(); localStorage.removeItem(key); qc.clear(); }
});

it.each([true, false])('建议摘要换卡时立即按新卡和本行行情重算截至（有行情 %s）', hasQuote => {
  const older = tradeDate + 'T11:00:00+08:00';
  const nextAsOf = tradeDate + 'T11:15:00+08:00';
  const initial = row(codes[0]);
  const qc = seed([{ ...initial, quote: hasQuote ? initial.quote : null, suggestion: sameSuggestion, data_as_of: older }]);
  const summary = { ...sameSuggestion, id: 'fixture-next' };
  qc.setQueryData(qk.suggestion(summary.id), { id: summary.id, security_code: codes[0], data_as_of: nextAsOf });
  createStreamConsumer(qc)(message('suggestion', { security_code: codes[0], summary }));
  expect(rowsIn(qc)[0]?.[0]).toMatchObject({ suggestion: summary, data_as_of: nextAsOf });
});

it('REST 时尚未超龄的服务端 stale 不因后来心跳使旧价超龄而解除', async () => {
  const current = tradeDate + 'T11:29:40+08:00';
  const checked = tradeDate + 'T11:29:50+08:00';
  const later = tradeDate + 'T13:30:00+08:00';
  const initial = { ...row(codes[0], '20', current), data_status: 'stale' as const };
  const h = mockConnection('morning', path => Response.json({
    ...snapshot(path, [initial], 'morning'), server_time: checked,
  }, { headers: { ETag: 'W/"unknown-stale"' } }));
  vi.setSystemTime(new Date(later));
  try {
    await advance(0);
    expect(h.reads.map(read => read.path)).toEqual(['terminal', 'today']);
    for (const rows of rowsIn(h.qc)) expect(rows?.[0]).toMatchObject({ quote: { t: current, price: '20' }, data_status: 'stale' });
    h.send('heartbeat', { at: later });
    h.send('quote', { items: [item(codes[0], '21', later)], data_as_of: later }, '2');
    await advance(0);
    for (const rows of rowsIn(h.qc)) expect(rows?.[0]).toMatchObject({ quote: { t: later, price: '21' }, data_status: 'stale' });
  } finally { h.close(); }
});

it('个股普通 200 提交前只有计龄心跳时仍接受同瞬时的 REST 更正', async () => {
  const { useQuote, mk } = await import('../api/marketQueries');
  const at = tradeDate + 'T11:29:50+08:00';
  const initial = { ...item(codes[0], '20', at), volume: '100', data_status: 'fresh', data_as_of: at, gaps: [] };
  const qc = seed();
  const pending = deferred<Response>();
  vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(Response.json({ items: [initial] })).mockReturnValueOnce(pending.promise);
  const view = renderHook(() => useQuote(codes[0]), {
    wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
  try {
    const key = mk.quote(codes[0]);
    await waitFor(() => expect(qc.getQueryData(key)).toMatchObject({ price: '20' }));
    const next = qc.refetchQueries({ queryKey: key, exact: true });
    createStreamConsumer(qc)(message('heartbeat', { at: tradeDate + 'T13:30:00+08:00' }));
    expect(qc.getQueryData(key)).toMatchObject({ data_status: 'stale' });
    pending.resolve(Response.json({ items: [{ ...initial, price: '21', data_status: 'stale' }] }));
    await act(async () => { await next; });
    expect(qc.getQueryData(key)).toMatchObject({ price: '21', t: at, data_status: 'stale' });
  } finally { view.unmount(); qc.clear(); }
});

it('清会话后新一代普通重连不等待旧代际的 reset 收尾', async () => {
  const qc = makeQueryClient(true);
  const pending = deferred<void>();
  vi.spyOn(globalThis, 'fetch').mockImplementation(async url => new URL(String(url)).pathname.endsWith('/unread-count')
    ? Response.json({ count: 0 }) : Response.json({ items: [], next_cursor: null }));
  const invalidate = vi.spyOn(qc, 'invalidateQueries').mockImplementationOnce(() => pending.promise);
  try {
    await resyncAfterReconnect(qc, true);
    clearSessionQueries(qc);
    invalidate.mockClear();
    await resyncAfterReconnect(qc);
    expect(invalidate.mock.calls.map(([filter]) => filter?.queryKey)).toEqual([['terminal'], ['today'], ['notifications']]);
  } finally { pending.resolve(); qc.clear(); }
});
