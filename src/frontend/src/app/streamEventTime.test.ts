import { QueryClient, QueryObserver } from '@tanstack/react-query';
import type { StreamQuoteItem } from '../api/streamTypes';
import type { QuoteItem, TerminalResponse, TodayResponse } from '../api/types';
import { startEventStream } from '../lib/eventStream';
import { advanceQuoteObservation, quoteFreshnessAt } from '../lib/quoteDisplay';
import { recordTerminalSessionCheck } from '../lib/terminalSessionCheck';
import { isTrustedEventTime } from './streamEventTime';
import { applyStreamEvent, createStreamConsumer } from './streamEvents';

const start = '2026-11-02T10:30:00+08:00';
const t = '2026-11-02T10:30:10+08:00';
const later = '2026-11-02T10:30:20+08:00';
const future = '2099-01-01T00:00:00Z';
const invalid = ['zzz', '2026-02-30T10:30:10+08:00', '2026-11-02T10:30:10', '2026-11-02', future];
const first: StreamQuoteItem = { security_code: '999991.SH', name: '虚构甲', t, price: '12', change_pct: '1', amount: '100' };
const second = { ...first, security_code: '999992.SH', name: '虚构乙', t: later };
const key = ['terminal', 'all'];

function setup(initialTime = start) {
  const qc = new QueryClient();
  const rows = [first, second].map(item => {
    const quote = { t: initialTime, price: '10', amount: '100', change_pct: '1' };
    const fields = { data_status: 'fresh', data_as_of: initialTime } as const;
    qc.setQueryData(['quotes', item.security_code], { ...item, ...quote, ...fields, volume: '100', gaps: [] });
    return { security_code: item.security_code, quote, ...fields };
  });
  const clock = { server_time: start, session: 'morning', trade_date: '2026-11-02', stale_threshold_s: 30 };
  qc.setQueryData(key, { ...clock, rows });
  qc.setQueryData(['today'], { ...clock, focus: { items: rows } });
  const consume = createStreamConsumer(qc);
  return {
    qc, consume,
    send: (items: unknown[], data_as_of = t, id = '1') =>
      consume({ event: 'quote', id, data: JSON.stringify({ items, data_as_of }) }),
    heartbeat: (at: string) => applyStreamEvent(qc, { type: 'heartbeat', id: null, data: { at } }),
    rows: () => [qc.getQueryData<TerminalResponse>(key)!.rows, qc.getQueryData<TodayResponse>(['today'])!.focus.items],
    individual: (item = first) => qc.getQueryData<QuoteItem>(['quotes', item.security_code])!,
  };
}

describe('M1206-RT-02 r4', () => {
  beforeEach(() => vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(start) }));

  it('B1 注入接收时钟，带负偏移的闰日跨 UTC 日期仍合法', () => {
    const nowMs = Date.parse('2024-03-01T04:54:00Z');
    expect(isTrustedEventTime('2024-02-29T23:59-05:00', nowMs)).toBe(true);
    expect(isTrustedEventTime('2024-02-29T23:59:00.000000-05:00', nowMs)).toBe(true);
    expect(isTrustedEventTime('2024-02-29T23:59:00.000001-05:00', nowMs)).toBe(false);
    expect(isTrustedEventTime('2024-02-29T23:59:00.001-05:00', nowMs)).toBe(false);
    expect(isTrustedEventTime('2023-02-29T23:59-05:00', nowMs)).toBe(false);
    expect(isTrustedEventTime('2024-02-29T24:00:00Z', nowMs)).toBe(false);
  });

  it.each([true, false])('B1 同码坏项在前 %s 时只接收好项', (badFirst) => {
    for (const value of invalid) {
      const s = setup();
      const bad = { ...first, t: value, price: '99' };
      s.send(badFirst ? [bad, first] : [first, bad]);
      expect(s.individual()).toMatchObject({ price: first.price, t, data_as_of: t });
      for (const rows of s.rows()) expect(rows[0]).toMatchObject({ quote: { price: first.price, t }, data_as_of: t });
    }
  });

  it('B1 接收端未来五分钟含等号，超过一毫秒整项拒收', () => {
    const s = setup();
    const limit = '2026-11-02T02:35:00.000Z';
    const outside = '2026-11-02T02:35:00.001Z';
    s.send([{ ...first, t: limit }], limit);
    s.send([{ ...first, t: outside }], limit, '2');
    expect(s.individual().t).toBe(limit);
  });

  it('B2 合法但矛盾的帧截至隔离，最早值取去重前全部可信项', () => {
    const s = setup();
    s.send([first, second], '2026-11-02T10:30:19+08:00');
    for (const rows of s.rows()) expect(rows.map(r => [r.quote?.t, r.data_as_of])).toEqual([[t, start], [later, start]]);
    expect(s.individual().data_as_of).toBe(t);
    expect(s.individual(second).data_as_of).toBe(later);
    s.send([first, { ...first, t: later }], t, '2');
    // A3：去重前最小值用于核验帧，本行取胜出项。
    for (const rows of s.rows()) expect(rows[0]).toMatchObject({ quote: { t: later }, data_as_of: later });
  });

  it('B2 未打开代码的可信项也参与帧最早值', () => {
    const s = setup();
    const unopened = { ...first, security_code: '999995.SH' };
    s.send([second, unopened], t);
    expect(s.qc.getQueryData(['quotes', unopened.security_code])).toBeUndefined();
    expect(s.individual(second)).toMatchObject({ t: later, data_as_of: later });
    // A3：未打开的邻码只参与核验帧。
    for (const rows of s.rows()) expect(rows[1]).toMatchObject({ quote: { t: later }, data_as_of: later });
  });

  it('B3 坏帧连合法个股一起拒，空帧及零可信项不调用 updater', () => {
    const s = setup();
    const write = vi.spyOn(s.qc, 'setQueryData');
    const writes = vi.spyOn(s.qc, 'setQueriesData');
    for (const [i, value] of invalid.entries()) s.send([first], value, String(i));
    for (const [i, value] of [...invalid, undefined, null, 42, ''].entries()) {
      s.send([{ ...first, t: value }], t, String(10 + i));
    }
    s.send([], t, '30');
    s.consume({ event: 'quote', data: '{"items":', id: '31' });
    s.consume({ event: 'error', data: JSON.stringify({ items: [first], data_as_of: t }), id: '32' });
    expect(s.individual().t).toBe(start);
    expect(write).not.toHaveBeenCalled();
    expect(writes).not.toHaveBeenCalled();
  });

  it('B3 异码独立拒收，同 id 重放忽略，新 id 同码等时最后一项胜', () => {
    const s = setup();
    s.send([first, { ...second, t: future }]);
    s.send([{ ...first, price: '80' }]);
    expect(s.individual().price).toBe(first.price);
    expect(s.individual(second).t).toBe(start);
    for (const rows of s.rows()) expect(rows.map(r => [r.quote?.t, r.data_as_of])).toEqual([[t, t], [start, start]]);
    s.send([first, { ...first, price: '14' }], t, '2');
    expect(s.individual().price).toBe('14');
    for (const rows of s.rows()) expect(rows[0].quote?.price).toBe('14');
  });

  it('B3 时区等价的帧、项、心跳分别接收并保留原串', () => {
    const times = [t, '2026-11-02T02:30:10Z', '2026-11-02T02:30:10+00:00'];
    for (const frame of times) for (const item of times) {
      const s = setup();
      s.send([{ ...first, t: item }], frame);
      s.heartbeat(item);
      expect(s.individual().data_as_of).toBe(item);
      // A3：本行保留项级时点的原始偏移。
      for (const rows of s.rows()) expect(rows[0]).toMatchObject({ quote: { t: item }, data_as_of: item });
      expect(quoteFreshnessAt(s.qc).now).toEqual(new Date(t));
    }
  });

  it('B4 坏心跳不计龄、不补读，到期的合法心跳可恢复', () => {
    const s = setup();
    const refetch = vi.spyOn(s.qc, 'refetchQueries').mockResolvedValue(undefined);
    const observer = new QueryObserver(s.qc, { queryKey: key, staleTime: Infinity, queryFn: async () => null });
    const unsub = observer.subscribe(() => {});
    try {
      recordTerminalSessionCheck(s.qc, 'all', t);
      const before = s.rows();
      const individual = s.individual();
      for (const at of invalid) s.heartbeat(at);
      expect(quoteFreshnessAt(s.qc).now).toBeUndefined();
      expect(s.individual()).toBe(individual);
      s.rows().forEach((rows, i) => expect(rows).toBe(before[i]));
      expect(refetch).not.toHaveBeenCalled();
      const good = '2026-11-02T10:31:00+08:00';
      s.heartbeat(good);
      expect(quoteFreshnessAt(s.qc).now).toEqual(new Date(good));
      expect(s.individual().data_status).toBe('stale');
      for (const rows of s.rows()) expect(rows[0].data_status).toBe('stale');
      expect(refetch).toHaveBeenCalledOnce();
    } finally { unsub(); }
  });

  it('B5 连续坏心跳字节保持连接和轮询状态，合法心跳恢复观察与计龄', async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ now: Date.parse(start) });
    const s = setup();
    let writer!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({ start(controller) { writer = controller; } });
    const polling = vi.fn();
    const fetchImpl = vi.fn<typeof fetch>(async (_url, options) => {
      options?.signal?.addEventListener('abort', () => writer.error(new Error('idle')));
      return new Response(body, { headers: { 'Content-Type': 'text/event-stream' } });
    });
    const stream = startEventStream({ fetchImpl, onMessage: s.consume, onPolling: polling, idleTimeoutMs: 1000 });
    const deliver = async (at: string) => {
      writer.enqueue(new TextEncoder().encode('event: heartbeat\ndata: ' + JSON.stringify({ at }) + '\n\n'));
      await vi.advanceTimersByTimeAsync(600);
    };
    try {
      await deliver(start);
      await deliver(future);
      await deliver(future);
      expect(stream.state()).toBe('open');
      expect(fetchImpl).toHaveBeenCalledOnce();
      expect(polling).not.toHaveBeenCalledWith(true);
      expect(quoteFreshnessAt(s.qc).now).toEqual(new Date(start));
      expect(s.individual().data_status).toBe('fresh');
      const good = '2026-11-02T10:31:00+08:00';
      await deliver(good);
      expect(quoteFreshnessAt(s.qc).now).toEqual(new Date(good));
      expect(s.individual().data_status).toBe('stale');
      for (const rows of s.rows()) expect(rows[0].data_status).toBe('stale');
    } finally { stream.stop(); }
  });

  it('B6 既有 zzz 行和 2099 观察钟仍挡合法更新，污染钟不能放宽新事件上界', () => {
    const s = setup('zzz');
    advanceQuoteObservation(s.qc, future);
    s.send([first]);
    s.heartbeat(t);
    expect(s.individual().t).toBe('zzz');
    for (const rows of s.rows()) expect(rows[0].quote?.t).toBe('zzz');
    expect(quoteFreshnessAt(s.qc).now).toEqual(new Date(future));
    s.heartbeat('2099-01-01T00:01:00Z');
    expect(quoteFreshnessAt(s.qc).now).toEqual(new Date(future));
  });
});
