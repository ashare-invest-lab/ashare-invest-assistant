import { QueryClient } from '@tanstack/react-query';
import { mk } from '../api/marketQueries';
import { qk } from '../api/queries';
import type { Gap, QuoteItem, TerminalQuote, TerminalResponse, TodayResponse } from '../api/types';
import { quoteFreshnessAt } from '../lib/quoteDisplay';
import { createStreamConsumer } from './streamEvents';

const code = '999991.SH';
const goodCode = '999992.SH';
const close = '2026-11-02T15:00:00+08:00';
const later = '2026-11-02T15:00:05+08:00';
const observed = '2026-11-02T15:00:10+08:00';
const terminalKey = qk.terminal('all');
const fields = ['price', 'change_pct', 'amount'] as const;
const closingEvidence = { closing_snapshot_at: observed, formal_close_at: close };
const original = { price: '10.10', change_pct: '-0', amount: '200', t: close };
const pending: Gap = { key: 'quotes.close_pending', reason: 'not_yet_published', message: '虚构待终值' };
const unrelated: Gap = { key: 'quotes', reason: 'no_source', message: '虚构缺口' };
type CachedQuote = QuoteItem & TerminalQuote;

function setupQuotes() {
  const client = new QueryClient();
  const consume = createStreamConsumer(client);
  consume({ event: 'heartbeat', id: null, data: JSON.stringify({ at: observed }) });
  const rows: TerminalResponse['rows'] = [code, goodCode].map((security_code) => {
    const quote = { ...original, ...closingEvidence };
    client.setQueryData<CachedQuote>(mk.quote(security_code), {
      ...quote, security_code, name: '虚构证券', data_as_of: close, data_status: 'fresh',
      volume: '30', gaps: [pending, unrelated, pending],
    });
    return {
      security_code, name: '虚构证券', quote, data_as_of: close, data_status: 'fresh',
      security_type: 'stock', in_watchlist: true, focus: true, holding: null, suggestion: null,
      active_reason_count: 0, max_risk_level: null,
    };
  });
  const session = { server_time: observed, stale_threshold_s: 30, trade_date: '2026-11-02', session: 'closed' };
  client.setQueryData(terminalKey, { ...session, rows });
  client.setQueryData(qk.today, { ...session, focus: { items: rows, more: false } });

  let eventId = 0;
  const send = (items: object[], at = later) => consume({
    event: 'quote', id: String(++eventId), data: JSON.stringify({ items, data_as_of: at }),
  });
  const read = (securityCode = code, index = 0) => [
    client.getQueryData<CachedQuote>(mk.quote(securityCode))!,
    client.getQueryData<TerminalResponse>(terminalKey)!.rows[index],
    client.getQueryData<TodayResponse>(qk.today)!.focus.items[index],
  ] as const;
  const states = () => [
    client.getQueryState(mk.quote(code)),
    client.getQueryState(mk.quote(goodCode)),
    client.getQueryState(terminalKey),
    client.getQueryState(qk.today),
  ];
  const clock = () => quoteFreshnessAt(client).now;
  return { send, read, states, clock };
}

function item(patch: object = {}, security_code = code) {
  return { ...original, name: '虚构新简称', security_code, t: later, ...patch };
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date(observed));
});

describe('T-M1206-835-F4-r2 行情帧拒收', () => {
  describe.each(fields)('%s', (field) => {
    it.each([
      { kind: '空串', value: '' },
      { kind: 'JSON null', value: null },
      { kind: '缺键', value: undefined },
      { kind: 'JSON 数字', value: 0 },
      { kind: '科学计数', value: '1e0' },
    ])('$kind 保留三缓存整行与观察钟', ({ value }) => {
      const { send, read, states, clock } = setupQuotes();
      const before = read();
      const beforeStates = states();
      expect(before[0]).toMatchObject({ ...original, ...closingEvidence, gaps: [pending, unrelated, pending] });
      expect(before[1].quote).toMatchObject({ ...original, ...closingEvidence });
      expect(before[2].quote).toMatchObject({ ...original, ...closingEvidence });
      expect(clock()).toEqual(new Date(observed));

      // undefined 在发送 JSON 时省略键。改价、改名或新时点都不能让坏项部分入缓存。
      send([item({ price: '12.00', [field]: value })]);

      read().forEach((row, index) => expect(row).toBe(before[index]));
      states().forEach((state, index) => expect(state).toBe(beforeStates[index]));
      expect(clock()).toEqual(new Date(observed));
    });
  });

  it('同帧坏项保持整行引用，好项在三缓存更新', () => {
    const { send, read, clock } = setupQuotes();
    const before = read();
    send([item({ amount: '', price: '12.00' }), item({ price: '13.00' }, goodCode)]);

    read().forEach((row, index) => expect(row).toBe(before[index]));
    const [individual, terminal, today] = read(goodCode, 1);
    for (const quote of [individual, terminal.quote, today.quote]) {
      expect(quote).toMatchObject({ ...original, price: '13.00', t: later });
    }
    expect(clock()).toEqual(new Date(observed));
  });

  it('同码帧内乱序取较新项，后续旧帧和空 items 保持原位', () => {
    const { send, read, states, clock } = setupQuotes();
    const stale = item({ t: close, price: '8.00' });
    send([item({ price: '11.00' }), stale], close);
    const before = read();
    for (const quote of [before[0], before[1].quote, before[2].quote]) {
      expect(quote).toMatchObject({ price: '11.00', t: later });
    }
    const beforeStates = states();
    send([stale], close);
    send([]);

    read().forEach((row, index) => expect(row).toBe(before[index]));
    states().forEach((state, index) => expect(state).toBe(beforeStates[index]));
    expect(clock()).toEqual(new Date(observed));
  });

  it('同 t 的负零等值重放保留证据，同瞬时换原串后清缺口', () => {
    const { send, read, clock } = setupQuotes();
    const before = read();
    send([item({ change_pct: '0', t: close })], close);
    const same = read();
    expect(same[0]).toMatchObject({ ...original, ...closingEvidence, name: '虚构新简称' });
    expect(same[0].gaps).toBe(before[0].gaps);
    expect(same[1]).toBe(before[1]);
    expect(same[2]).toBe(before[2]);

    const utc = '2026-11-02T07:00:00Z';
    expect(Date.parse(utc)).toBe(Date.parse(close));
    send([item({ change_pct: '', t: utc })], utc);
    read().forEach((row, index) => expect(row).toBe(same[index]));

    send([item({ change_pct: '0', t: utc })], utc);
    const [individual, terminal, today] = read();
    for (const quote of [individual, terminal.quote, today.quote]) {
      expect(quote).toMatchObject({ ...original, change_pct: '0', t: utc });
      expect(quote).not.toHaveProperty('closing_snapshot_at');
      expect(quote).not.toHaveProperty('formal_close_at');
    }
    expect(individual.gaps).toEqual([unrelated]);
    expect(individual.volume).toBe('30');
    expect(clock()).toEqual(new Date(observed));
  });
});
