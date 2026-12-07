import { QueryClient } from '@tanstack/react-query';
import { mk } from '../api/marketQueries';
import { qk } from '../api/queries';
import type { StreamQuoteItem } from '../api/streamTypes';
import type { QuoteItem, TerminalResponse, TodayResponse } from '../api/types';
import { fmtTime } from '../lib/format';
import { quoteFreshnessAt, quoteTime } from '../lib/quoteDisplay';
import { applyStreamEvent, createStreamConsumer } from './streamEvents';

const prior = '2026-12-06T10:30:00+08:00';
const now = '2026-12-06T10:30:10+08:00';
const zoned = '2026-12-06T02:30:10Z';
const limit = '2026-12-06T10:35:10.000000+08:00';
const item: StreamQuoteItem = {
  security_code: '999991.SH', name: '虚构证券甲', t: now,
  price: '12.34', change_pct: '1.25', amount: '6789',
};
const peer: StreamQuoteItem = { ...item, security_code: '999992.SH', name: '虚构证券乙' };
const terminal = qk.terminal('all');

function scenario(t = prior, withClose = false, empty = false) {
  const client = new QueryClient();
  const evidence = withClose ? { closing_snapshot_at: t, formal_close_at: t } : {};
  const quote = { t, price: '10.00', change_pct: item.change_pct, amount: item.amount, ...evidence };
  const row = { security_code: item.security_code, data_status: 'fresh', data_as_of: t, quote };
  const individual = {
    ...item, ...quote, data_as_of: t, data_status: 'fresh', volume: '100', gaps: [],
  } satisfies QuoteItem;
  const clock = { server_time: now, session: 'morning', trade_date: '2026-12-06', stale_threshold_s: 5 };
  const rows = empty ? [] : [row];
  client.setQueryData(terminal, { ...clock, rows });
  client.setQueryData(qk.today, { ...clock, focus: { items: rows } });
  client.setQueryData(mk.quote(item.security_code), individual);
  const consume = createStreamConsumer(client);
  let serial = 0;
  return {
    client, consume,
    send(items: unknown[], data_as_of: unknown = now) {
      consume({ event: 'quote', id: String(++serial), data: JSON.stringify({ items, data_as_of }) });
    },
    aggregate: () => [
      client.getQueryData<TerminalResponse>(terminal)!.rows,
      client.getQueryData<TodayResponse>(qk.today)!.focus.items,
    ],
    individual: () => client.getQueryData<QuoteItem>(mk.quote(item.security_code))!,
  };
}

describe('T-M1206-TEST-835r4 独立复验', () => {
  beforeEach(() => vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(now) }));

  it.each([
    ['空串', ''], ['非 ISO', '2026/12/06 10:30:10'], ['无时区', '2026-12-06T10:30:10'],
    ['月越界', '2026-13-01T10:30:10+08:00'], ['日越界', '2026-02-30T10:30:10+08:00'],
    ['时刻进位', '2026-12-06T24:00:00+08:00'], ['未来一毫秒', '2026-12-06T10:35:10.001+08:00'],
    ['边界亚毫秒', '2026-12-06T10:35:10.000001+08:00'], ['数字', 1796524210000],
    ['null', null], ['对象', { value: now }], ['缺失', undefined],
  ])('拒绝%s项，且同帧可信重复码和未打开项照常处理', (_name, badTime) => {
    const s = scenario();
    const bad = { ...item, t: badTime, price: '90.00' };
    s.send([bad]);
    expect(s.individual()).toMatchObject({ t: prior, price: '10.00' });
    for (const rows of s.aggregate()) expect(rows[0].quote?.price).toBe('10.00');
    s.send([bad, item, peer, bad, { ...item, price: '13.00' }]);
    expect(s.individual()).toMatchObject({ price: '13.00', t: now, data_as_of: now });
    for (const rows of s.aggregate()) {
      expect(rows).toHaveLength(1);
      expect(rows[0]).toMatchObject({ quote: { t: now, price: '13.00' }, data_as_of: now });
    }
    expect(s.client.getQueryState(mk.quote(peer.security_code))).toBeUndefined();
    s.send([{ ...item, t: prior, price: '1.00' }], prior);
    expect(s.individual()).toMatchObject({ t: now, price: '13.00' });
    for (const rows of s.aggregate()) expect(rows[0].quote?.price).toBe('13.00');
  });

  it('五分钟边界等号可写，保留原串并拒绝同毫秒内更早的报价', () => {
    const s = scenario();
    const newer = '2026-12-06T10:35:09.999999+08:00';
    const older = '2026-12-06T10:35:09.999001+08:00';
    s.send([{ ...item, t: newer }], newer);
    expect(s.individual()).toMatchObject({ t: newer, price: '12.34', data_as_of: newer });
    expect(quoteTime(newer)).toBe(quoteTime(older));
    s.send([{ ...item, t: older, price: '13.00' }], older);
    expect(s.individual()).toMatchObject({ t: newer, price: '12.34', data_as_of: newer });
    for (const rows of s.aggregate()) {
      expect(rows[0]).toMatchObject({ quote: { t: newer, price: '12.34' }, data_as_of: newer });
    }
    s.send([{ ...item, t: limit, price: '14.00' }], limit);
    expect(s.individual()).toMatchObject({ t: limit, price: '14.00', data_as_of: limit });
    for (const rows of s.aggregate()) {
      expect(rows[0]).toMatchObject({ quote: { t: limit, price: '14.00' }, data_as_of: limit });
    }
  });

  it('同一接收事件只取一次时钟，项与帧使用同一个未来边界', () => {
    const s = scenario();
    const origin = Date.parse(now);
    const read = vi.spyOn(Date, 'now').mockReturnValueOnce(origin).mockReturnValue(origin + 1);
    try {
      applyStreamEvent(s.client, {
        id: 'clock', type: 'quote', data: {
          data_as_of: limit, items: [{ ...item, t: limit }, { ...item, t: '2026-12-06T10:35:10.001+08:00', price: '99.00' }],
        },
      });
      expect(s.individual()).toMatchObject({ price: item.price, t: limit, data_as_of: limit });
    } finally {
      read.mockRestore();
    }
  });

  it('拒绝畸形帧截至，跟随合法项更新但隔离不匹配的聚合截至', () => {
    const s = scenario();
    const initial = s.aggregate();
    s.send([item], '2026-11-31T10:30:10+08:00');
    s.send([item], null);
    s.send([], now);
    expect(s.aggregate()).toEqual(initial);
    expect(s.individual().t).toBe(prior);
    s.send([item, { ...peer, t: '2026-12-06T10:30:11+08:00' }], '2026-12-06T10:30:11+08:00');
    for (const rows of s.aggregate()) expect(rows[0]).toMatchObject({ quote: { t: now }, data_as_of: prior });
    expect(s.individual().data_as_of).toBe(now);
  });

  it('空聚合保持为空，Z 帧与北京项同一时刻，显示一致', () => {
    const s = scenario(prior, false, true);
    s.send([], now);
    expect(s.individual().t).toBe(prior);
    s.send([item], zoned);
    expect(s.aggregate()).toEqual([[], []]);
    expect(s.individual()).toMatchObject({ t: now, data_as_of: now });
    expect(fmtTime(s.individual().t)).toBe(fmtTime(zoned));
    expect(quoteTime(now)).toBe(quoteTime(zoned));
  });

  it('坏或缺失心跳不推进观察钟，后续有效心跳与行情仍被消费', () => {
    const s = scenario();
    const heartbeat = (data: unknown) => s.consume({ event: 'heartbeat', id: null, data: JSON.stringify(data) });
    heartbeat({ at: prior });
    for (const bad of [{}, { at: '2026-12-06T10:31:00' }, { at: '2026-12-06T10:35:11+08:00' }, { at: null }]) {
      heartbeat(bad);
      expect(quoteFreshnessAt(s.client).now).toEqual(new Date(prior));
    }
    heartbeat({ at: zoned });
    s.send([item]);
    expect(quoteFreshnessAt(s.client).now).toEqual(new Date(now));
    expect(s.individual().price).toBe(item.price);
  });

  it.each([
    ['变价', { price: '12.34' }],
    ['变成交额', { amount: '6790' }],
    ['变涨跌幅', { change_pct: '1.26' }],
    ['变时点', { t: '2026-12-06T10:30:11+08:00' }],
  ])('聚合与个股在 SSE %s后不沿用 HTTP 的收盘证据', (_case, patch) => {
    const s = scenario(now, true);
    const changed = { ...item, price: '10.00', ...patch };
    s.send([changed], changed.t);
    const quotes = [...s.aggregate().map(rows => rows[0].quote), s.individual()];
    for (const quote of quotes) expect(quote).toMatchObject(patch);
    const carried = quotes.map(quote => {
      const evidence = quote as { closing_snapshot_at?: string; formal_close_at?: string } | null;
      return [evidence?.closing_snapshot_at, evidence?.formal_close_at];
    });
    expect(carried).toEqual([[undefined, undefined], [undefined, undefined], [undefined, undefined]]);
  });

  it('本码时点与价量相同，邻码拉早帧截至时保留本行截至和原收盘证据', () => {
    const s = scenario(now, true);
    const quote = { t: now, price: '10.00', change_pct: '1.25', amount: '6789', closing_snapshot_at: now, formal_close_at: now };
    s.send([{ ...item, price: '10.00' }, { ...peer, t: prior }], prior);
    for (const rows of s.aggregate()) {
      expect(rows[0].data_as_of).toBe(now);
      expect(rows[0].quote).toEqual(quote);
    }
    expect(s.individual()).toMatchObject({ ...quote, data_as_of: now });
  });
});
