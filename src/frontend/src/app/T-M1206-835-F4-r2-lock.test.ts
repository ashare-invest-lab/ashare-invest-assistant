import { QueryClient } from '@tanstack/react-query';
import { mk } from '../api/marketQueries';
import { qk } from '../api/queries';
import type { Gap, TerminalResponse, TerminalRow, TodayResponse } from '../api/types';
import { quoteFreshnessAt } from '../lib/quoteDisplay';
import { createStreamConsumer } from './streamEvents';

const code = '999993.SH';
const goodCode = '999994.SH';
const oldTime = '2026-11-02T15:00:10+08:00';
const newTime = '2026-11-02T15:00:11+08:00';
const observed = '2026-11-02T15:00:15+08:00';
const now = '2026-11-02T15:00:20+08:00';
const quote = { price: '12.34', change_pct: '1.25', amount: '19.20', t: oldTime };
const evidence = { closing_snapshot_at: oldTime, formal_close_at: oldTime };
const pending: Gap = { key: 'quotes.close_pending', reason: 'not_yet_published', message: '虚构待终值' };
const unrelated: Gap = { key: 'quotes', reason: 'no_source', message: '虚构缺口' };
const other: Gap = { key: 'quotes', reason: 'suspended', message: '虚构停牌' };
const quoteFields = ['price', 'change_pct', 'amount'] as const;
const cacheNames = ['个股', 'terminal', 'today'] as const;

function scenario(gapFields: { gaps?: unknown } = { gaps: [pending] }, values = quote) {
  const client = new QueryClient();
  const consume = createStreamConsumer(client);
  consume({ event: 'heartbeat', id: null, data: JSON.stringify({ at: observed }) });
  const rows = [code, goodCode].map((security_code): TerminalRow => {
    const name = '虚构证券';
    const closingQuote = { ...values, ...evidence };
    client.setQueryData(mk.quote(security_code), {
      security_code, name, ...closingQuote, ...gapFields, data_as_of: oldTime, data_status: 'fresh', volume: '35',
    });
    return {
      security_code, name, quote: closingQuote, data_as_of: oldTime, data_status: 'fresh',
      security_type: 'stock', in_watchlist: true, focus: true, holding: null,
      suggestion: null, active_reason_count: 0, max_risk_level: null,
    };
  });
  const session = { server_time: observed, trade_date: '2026-11-02', session: 'closed', stale_threshold_s: 30 };
  client.setQueryData(qk.terminal('all'), { ...session, rows });
  client.setQueryData(qk.today, { ...session, focus: { items: rows, more: false } });
  const send = (items: object[], at = newTime) => consume({
    event: 'quote', id: '1', data: JSON.stringify({ items, data_as_of: at }),
  });
  const item = (fields: object = {}, security_code = code) => ({
    ...values, t: newTime, name: '虚构证券改名', security_code, ...fields,
  });
  const caches = (index = 0) => [
    client.getQueryData<Record<string, unknown>>(mk.quote(rows[index].security_code))!,
    client.getQueryData<TerminalResponse>(qk.terminal('all'))!.rows[index],
    client.getQueryData<TodayResponse>(qk.today)!.focus.items[index],
  ] as const;
  const quotes = (index = 0) => {
    const [individual, terminal, today] = caches(index);
    return [individual, terminal.quote!, today.quote!] as const;
  };
  const clock = () => quoteFreshnessAt(client).now;
  return { client, send, item, caches, quotes, clock };
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date(now));
});

describe('条一', () => {
  it.each([
    ['同 t 变价', { t: oldTime, price: '12.35' }],
    ['同价变 t', { t: newTime }],
    ['同瞬时改为 Z 原串', { t: '2026-11-02T07:00:10Z' }],
  ] as const)('%s 清除两个待终值并保留其它项顺序', (_label, patch) => {
    const gaps = [unrelated, pending, null, pending, other];
    const s = scenario({ gaps });
    s.send([s.item(patch)], patch.t);
    const after = s.quotes()[0];
    expect(after).toMatchObject({ ...patch, gaps: [unrelated, null, other], volume: '35' });
    expect(Object.hasOwn(after, 'closing_snapshot_at')).toBe(false);
    expect(Object.hasOwn(after, 'formal_close_at')).toBe(false);
    expect(gaps).toEqual([unrelated, pending, null, pending, other]);
  });

  it.each([
    { label: '缺失', fields: {} },
    { label: 'undefined', fields: { gaps: undefined } },
    { label: 'null', fields: { gaps: null } },
    { label: '非数组对象', fields: { gaps: pending } },
    { label: '非数组字符串', fields: { gaps: pending.key } },
    { label: '无待终值', fields: { gaps: [other, unrelated] } },
  ])('$label 保留字段存在性和引用', ({ fields }) => {
    const s = scenario(fields);
    const before = s.quotes()[0];
    s.send([s.item()]);
    const after = s.quotes()[0];
    expect(after.t).toBe(newTime);
    expect(Object.hasOwn(after, 'gaps')).toBe(Object.hasOwn(before, 'gaps'));
    expect(after.gaps).toBe(before.gaps);
  });

  it('同值异写原 t 保留待终值，较旧 t 整项仍保留', () => {
    const same = scenario();
    const sameBefore = same.quotes()[0];
    same.send([same.item({ t: oldTime, price: '12.340', change_pct: '1.250', amount: '19.2' })], oldTime);
    const sameAfter = same.quotes()[0];
    expect(sameAfter).toMatchObject({ ...quote, ...evidence, name: '虚构证券改名' });
    expect(sameAfter.gaps).toBe(sameBefore.gaps);

    const old = scenario();
    const oldBefore = old.quotes()[0];
    const previous = '2026-11-02T15:00:09+08:00';
    old.send([old.item({ t: previous, price: '1' })], previous);
    expect(old.quotes()[0]).toBe(oldBefore);
  });
});

describe.each(quoteFields)('条三 %s', (field) => {
  it.each(['1e0', '1E0', '+1', '.5', '1.', '01', '1,000', ' ', ' 1', '1 ', '１', 'NaN', 'Infinity', '1\n', '1\r\n'])(
    '拒绝 %j，坏项整行和观察钟不动，同帧好项照常更新', (value) => {
      const s = scenario();
      const before = s.caches();
      expect(s.clock()).toEqual(new Date(observed));
      const allBefore = s.client.getQueryCache().getAll().map((query) => [query, query.state] as const);
      s.send([s.item({ [field]: value })]);
      for (const [query, state] of allBefore) expect(query.state).toBe(state);
      expect(s.clock()).toEqual(new Date(observed));

      const mixed = scenario();
      const mixedBefore = mixed.caches();
      mixed.send([mixed.item({ [field]: value, t: oldTime }), mixed.item({ price: '15.6' }, goodCode)]);
      mixed.caches().forEach((entry, index) => expect(entry, cacheNames[index]).toEqual(mixedBefore[index]));
      mixed.caches().forEach((entry, index) => expect(entry, cacheNames[index]).toEqual(before[index]));
      expect(mixed.clock()).toEqual(new Date(observed));
      for (const entry of mixed.quotes(1)) expect(entry).toMatchObject({ price: '15.6', t: newTime });
      for (const entry of mixed.caches(1)) expect(entry.data_as_of).toBe(newTime);
    },
  );

  it.each(['10.10', '0', '-0', '-0.0', '-1.5', '0.123456789012345678901234567890123456789'])('接受原串 %j', (value) => {
    const s = scenario();
    s.send([s.item({ [field]: value })]);
    for (const entry of s.quotes()) expect(entry).toMatchObject({ [field]: value, t: newTime });
  });

  it.each(cacheNames)('空串整项拒收，%s 行保持原样', (name) => {
    const s = scenario();
    const index = cacheNames.indexOf(name);
    const before = s.caches()[index];
    expect(s.clock()).toEqual(new Date(observed));
    s.send([s.item({ [field]: '' })]);
    expect(s.clock()).toEqual(new Date(observed));
    expect.soft(s.quotes()[index][field], '原始十进制串').toBe(quote[field]);
    expect(s.caches()[index], '完整缓存行引用').toBe(before);
  });
});

describe.each(quoteFields)('条四 %s', (field) => {
  it.each(['0', '0.000', '-0.0', '-0.00'])('-0 和 %s 等值，三处保留原报价与证据', (value) => {
    const s = scenario({ gaps: [pending] }, { ...quote, [field]: '-0' });
    const [individual, terminal, today] = s.quotes();
    s.send([s.item({ [field]: value, t: oldTime })], oldTime);
    const [nextIndividual, nextTerminal, nextToday] = s.quotes();
    expect(nextIndividual).toMatchObject({ [field]: '-0', ...evidence, name: '虚构证券改名' });
    expect(nextIndividual.gaps).toBe(individual.gaps);
    expect(nextTerminal).toBe(terminal);
    expect(nextToday).toBe(today);
  });
});
