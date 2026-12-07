import { QueryClient } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import type { QuoteItem, TerminalResponse, TerminalRow, TodayResponse } from '../api/types';
import { applyStreamEvent, parseStreamMessage } from './streamEvents';

const first = { security_code: '999991.SH', name: '虚构证券甲' };
const second = { security_code: '999992.SH', name: '虚构证券乙' };
const initialTime = '2026-11-02T10:30:00+08:00';
const firstUpdate = { price: '12.34', change_pct: '-1.20', amount: '5678.25', t: '2026-11-02T10:30:10+08:00' };
const secondUpdate = { price: '23.45', change_pct: '2.30', amount: '6789.50', t: '2026-11-02T10:30:20+08:00' };
const terminalKey = ['terminal', 'all'];
const todayKey = ['today'];
const quoteFields = ['price', 'change_pct', 'amount'] as const;
type QuoteField = (typeof quoteFields)[number];
type TerminalRows = Pick<TerminalResponse, 'rows'>;
type TodayFocus = Pick<TodayResponse, 'focus'>;

function seedQuoteCaches(...securities: (typeof first)[]) {
  const client = new QueryClient();
  const rows = securities.map((security): TerminalRow => {
    const quote = { price: '10.10', change_pct: '0.25', amount: '1234', t: initialTime };
    const status = { data_as_of: initialTime, data_status: 'fresh' } as const;
    client.setQueryData<QuoteItem>(['quotes', security.security_code], {
      ...security, ...quote, ...status, volume: '100', gaps: [],
    });
    return {
      ...security, ...status, quote, security_type: 'stock', in_watchlist: true, focus: true,
      holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
    };
  });
  client.setQueryData<TerminalRows>(terminalKey, { rows });
  client.setQueryData<TodayFocus>(todayKey, { focus: { items: rows, more: false } });
  return client;
}

function applyQuoteFrame(client: QueryClient, dataAsOf: string, ...items: unknown[]) {
  const event = parseStreamMessage({
    id: '1', event: 'quote', data: JSON.stringify({ items, data_as_of: dataAsOf }),
  });
  if (!event) throw new Error('合法 JSON quote 帧解析失败');
  applyStreamEvent(client, event, Date.parse(secondUpdate.t));
}

function cachedQuotes(client: QueryClient, code: string) {
  return {
    个股: client.getQueryData<QuoteItem>(['quotes', code]),
    终端: client.getQueryData<TerminalRows>(terminalKey)?.rows.find(row => row.security_code === code)?.quote,
    今日焦点: client.getQueryData<TodayFocus>(todayKey)?.focus.items.find(row => row.security_code === code)?.quote,
  };
}

function expectQuoteCaches(
  client: QueryClient, code: string, expected: { t: string } & Partial<Record<QuoteField, string>>,
  nullFields: readonly QuoteField[] = [],
) {
  for (const [cache, quote] of Object.entries(cachedQuotes(client, code))) {
    expect.soft(quote, `${code} ${cache}报价`).toMatchObject(expected);
    for (const field of nullFields) {
      const value = String(quote?.[field]);
      expect.soft(value, `${code} ${cache} ${field}`).not.toBe('');
      expect.soft(value, `${code} ${cache} ${field}`).not.toMatch(/^-?0(?:\.0+)?$/);
    }
  }
}

describe('T-M1207-SSE-NULL-APPLY SSE quote 局部更新', () => {
  it.fails.each(quoteFields)('仅 %s 为 JSON null 时，三处缓存应用同项有效字段', (field) => {
    const client = seedQuoteCaches(first);
    const { [field]: discarded, ...expected } = firstUpdate;

    applyQuoteFrame(client, firstUpdate.t, { ...first, ...firstUpdate, [field]: null });

    expectQuoteCaches(client, first.security_code, expected, [field]);
  });

  it.fails('同帧部分 null 项应用有效价，另一合法项完整更新', () => {
    const client = seedQuoteCaches(first, second);
    const { price, change_pct, t } = firstUpdate;

    applyQuoteFrame(client, t, { ...first, ...firstUpdate, amount: null }, { ...second, ...secondUpdate });

    expectQuoteCaches(client, second.security_code, secondUpdate);
    expectQuoteCaches(client, first.security_code, { price, change_pct, t }, ['amount']);
  });

  it.fails('价幅额均为 JSON null 时，三处缓存接纳合格项的时点', () => {
    const client = seedQuoteCaches(first);
    const { t } = firstUpdate;

    applyQuoteFrame(client, t, { ...first, price: null, change_pct: null, amount: null, t });

    expectQuoteCaches(client, first.security_code, { t }, quoteFields);
  });

  it('同帧空串项保留此前已写入的有效报价，另一合法项完整更新', () => {
    const client = seedQuoteCaches(first, second);
    applyQuoteFrame(client, firstUpdate.t, { ...first, ...firstUpdate });
    expectQuoteCaches(client, first.security_code, firstUpdate);

    applyQuoteFrame(client, secondUpdate.t, { ...first, ...secondUpdate, amount: '' }, { ...second, ...secondUpdate });

    expectQuoteCaches(client, first.security_code, firstUpdate);
    expectQuoteCaches(client, second.security_code, secondUpdate);
  });
});
