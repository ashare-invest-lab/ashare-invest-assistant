import { beforeEach, describe, expect, it, vi } from 'vitest';
import { mk } from '../api/marketQueries';
import { qk } from '../api/queries';
import type { QuoteItem, TerminalResponse, TerminalRow, TodayResponse } from '../api/types';
import { makeQueryClient } from '../app/queryClient';
import { applyStreamEvent, type ParsedStreamEvent } from '../app/streamEvents';
import { advanceQuoteObservation } from '../lib/quoteDisplay';

const tradeDate = '2026-11-02';
const observedAt = `${tradeDate}T10:31:00+08:00`;
const securityCode = '999991.SH';
const terminalKey = qk.terminal('all');
const quoteKey = mk.quote(securityCode);
const cachedQuote = {
  security_code: securityCode,
  name: '虚构证券甲',
  price: '11.00',
  change_pct: '0.00',
  amount: '1100',
  volume: '100',
  t: `${tradeDate}T10:30:00+08:00`,
  data_as_of: `${tradeDate}T10:30:00+08:00`,
  data_status: 'fresh',
  gaps: [],
} satisfies QuoteItem;

function aggregateRow(): TerminalRow {
  const { price, change_pct, amount, t } = cachedQuote;
  return {
    security_code: securityCode,
    name: cachedQuote.name,
    security_type: 'stock',
    in_watchlist: true,
    focus: true,
    quote: { price, change_pct, amount, t },
    holding: null,
    suggestion: null,
    active_reason_count: 0,
    max_risk_level: null,
    data_status: 'fresh',
    data_as_of: t,
  };
}

function quoteFrame(ageMs: number) {
  const item = {
    security_code: securityCode,
    name: cachedQuote.name,
    price: '12.34',
    change_pct: '1.20',
    amount: '5678',
    t: new Date(Date.parse(observedAt) - ageMs).toISOString(),
  };
  return {
    id: '1',
    type: 'quote',
    data: { items: [item], data_as_of: observedAt },
  } satisfies ParsedStreamEvent<'quote'>;
}

describe('N3 quote 帧与聚合快照阈值', () => {
  beforeEach(() => {
    vi.setSystemTime(new Date(observedAt));
  });

  it('无 Terminal 或 Today 快照时，31 秒的报价更新个股缓存并保留服务端 fresh', () => {
    const client = makeQueryClient(true);
    client.setQueryData(quoteKey, { ...cachedQuote });
    // 只设置观察时点，让本用例的缓存更新完全由 quote 帧触发。
    advanceQuoteObservation(client, observedAt);
    const frame = quoteFrame(31_000);
    const { price, t } = frame.data.items[0];

    applyStreamEvent(client, frame);

    expect(client.getQueryData(terminalKey)).toBeUndefined();
    expect(client.getQueryData(qk.today)).toBeUndefined();
    expect(client.getQueryData<QuoteItem>(quoteKey)).toMatchObject({ price, t, data_status: 'fresh' });
  });

  describe.each([1_000, 31_000])('项级报价年龄 %i 毫秒', (ageMs) => {
    it.each([
      { label: '缺字段', threshold: undefined },
      { label: 'null', threshold: null },
      { label: '0', threshold: 0 },
      { label: '-1', threshold: -1 },
      { label: '0.5', threshold: 0.5 },
      { label: '1.5', threshold: 1.5 },
      { label: '字符串 "30"', threshold: '30' },
    ])('阈值为 $label 时，quote 帧更新两种聚合行并标记 stale，个股保留服务端 fresh', ({ threshold }) => {
      const client = makeQueryClient(true);
      const clock = { server_time: observedAt, trade_date: tradeDate, session: 'morning' } as const;
      const snapshot = {
        ...clock,
        ...(threshold === undefined ? {} : { stale_threshold_s: threshold }),
      };
      client.setQueryData(terminalKey, { ...snapshot, rows: [aggregateRow()] });
      client.setQueryData(qk.today, { ...snapshot, focus: { items: [aggregateRow()], more: false } });
      client.setQueryData(quoteKey, { ...cachedQuote });
      const frame = quoteFrame(ageMs);
      const { price, t } = frame.data.items[0];

      applyStreamEvent(client, frame);

      const expectedRow = { data_status: 'stale', quote: { price, t } };
      expect(client.getQueryData<TerminalResponse>(terminalKey)?.rows[0]).toMatchObject(expectedRow);
      expect(client.getQueryData<TodayResponse>(qk.today)?.focus.items[0]).toMatchObject(expectedRow);
      expect(client.getQueryData<QuoteItem>(quoteKey)).toMatchObject({ price, t, data_status: 'fresh' });
    });
  });
});
