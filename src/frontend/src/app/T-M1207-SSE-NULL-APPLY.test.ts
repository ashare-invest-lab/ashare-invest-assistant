import { act, render, renderHook, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createElement } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { describe, expect, it, vi } from 'vitest';
import * as api from '../api/client';
import { mk, useQuote } from '../api/marketQueries';
import type { SecurityProfile } from '../api/marketTypes';
import type { BarsResponse, Gap, QuoteItem, TerminalQuote, TerminalResponse, TerminalRow, TodayResponse } from '../api/types';
import { advanceQuoteObservation, quoteFreshnessAt } from '../lib/quoteDisplay';
import { mockLoginAs } from '../mocks/session';
import { StockPage } from '../pages/stock/StockPage';
import { actOnQueryUpdate, advance, fakeClock } from '../test/timing';
import { AppProviders } from './AppProviders';
import { applyStreamEvent, parseStreamMessage } from './streamEvents';

vi.mock('../components/charts/KlineChart', () => ({ KlineChart: () => null }));
vi.mock('../components/charts/IntradayChart', () => ({ IntradayChart: () => null }));
vi.mock('../components/charts/FundFlowChart', () => ({ FundFlowChart: () => null }));

const first = { security_code: '999991.SH', name: '虚构证券甲' };
const second = { security_code: '999992.SH', name: '虚构证券乙' };
const third = { security_code: '999993.SH', name: '虚构证券丙' };
const initialTime = '2026-10-30T15:00:00+08:00';
const firstUpdate = { price: '12.34', change_pct: '-1.20', amount: '5678.25', t: '2026-11-02T15:00:00+08:00' };
const secondUpdate = { price: '23.45', change_pct: '2.30', amount: '6789.50', t: '2026-11-02T15:00:20+08:00' };
const recoveryUpdate = { price: '34.56', change_pct: '3.40', amount: '7890.75', t: '2026-11-02T15:00:30+08:00' };
const firstKey = mk.quote(first.security_code);
const terminalKey = ['terminal', 'all'];
const todayKey = ['today'];
const quoteFields = ['price', 'change_pct', 'amount'] as const;
const evidenceKeys = ['closing_snapshot_at', 'formal_close_at'] as const;
type QuoteField = (typeof quoteFields)[number];
type TerminalRows = Pick<TerminalResponse, 'rows'>;
type TodayFocus = Pick<TodayResponse, 'focus'>;
type SeedQuote = Omit<QuoteItem, 'price' | 't'> & TerminalQuote;

const remainingGaps: Gap[] = [
  { key: 'quotes.volume', reason: 'no_source', message: '成交量来源缺口' },
  { key: 'quotes.pre_close', reason: 'no_source', message: '昨收来源缺口' },
];
const pending: Gap = { key: 'quotes.close_pending', reason: 'not_yet_published', message: '待日线终值' };

function seedQuote(
  security: typeof first, price: string, change_pct: string, amount: string, t = initialTime,
): SeedQuote {
  return {
    ...security, price, change_pct, amount, t, volume: '100', data_as_of: t, data_status: 'stale',
    closing_snapshot_at: t, formal_close_at: t, gaps: [remainingGaps[0], pending, remainingGaps[1]],
  };
}

const initial = seedQuote(first, '10.10', '0.25', '1234');
const secondInitial = seedQuote(second, '20.20', '-0.50', '2345');
const thirdInitial = seedQuote(third, '30.30', '0.75', '3456');

function seedAggregateCaches(client: QueryClient, quotes: SeedQuote[]) {
  const rows = quotes.map(({ security_code, name, data_as_of, data_status,
    price, change_pct, amount, t, closing_snapshot_at, formal_close_at }): TerminalRow => ({
    security_code, name, data_as_of, data_status,
    quote: { price, change_pct, amount, t, closing_snapshot_at, formal_close_at },
    security_type: 'stock', in_watchlist: true, focus: true, holding: null, suggestion: null,
    active_reason_count: 0, max_risk_level: null,
  }));
  client.setQueryData<TerminalRows>(terminalKey, { rows });
  client.setQueryData<TodayFocus>(todayKey, { focus: { items: rows, more: false } });
}

function seedQuoteCaches(...quotes: SeedQuote[]) {
  const client = new QueryClient();
  for (const quote of quotes) client.setQueryData(mk.quote(quote.security_code), quote);
  seedAggregateCaches(client, quotes);
  return client;
}

function applyQuoteFrame(client: QueryClient, dataAsOf: string | null | undefined, ...items: unknown[]) {
  const event = parseStreamMessage({
    id: '1', event: 'quote', data: JSON.stringify({ items, data_as_of: dataAsOf }),
  });
  if (!event) throw new Error('合法 JSON quote 帧解析失败');
  applyStreamEvent(client, event, Date.parse(recoveryUpdate.t));
}

function aggregateRows(client: QueryClient, code: string) {
  return {
    终端: client.getQueryData<TerminalRows>(terminalKey)?.rows.find(row => row.security_code === code),
    今日焦点: client.getQueryData<TodayFocus>(todayKey)?.focus.items.find(row => row.security_code === code),
  };
}

function cachedEntries(client: QueryClient, code: string) {
  return { 个股: client.getQueryData<QuoteItem>(mk.quote(code)), ...aggregateRows(client, code) };
}

function cachedQuotes(client: QueryClient, code: string) {
  const entries = cachedEntries(client, code);
  return { 个股: entries.个股, 终端: entries.终端?.quote, 今日焦点: entries.今日焦点?.quote };
}

function expectQuoteCaches(
  client: QueryClient, code: string, expected: { t: string } & Partial<Record<QuoteField, string>>,
  nullFields: readonly QuoteField[] = [],
) {
  for (const [cache, quote] of Object.entries(cachedQuotes(client, code))) {
    expect.soft(quote, `${code} ${cache}报价`).toMatchObject(expected);
    for (const field of nullFields) {
      expect.soft(quote, `${code} ${cache} ${field} 键存在`).toHaveProperty(field);
      expect.soft(quote?.[field], `${code} ${cache} ${field}`).toBeNull();
    }
  }
}

function expectNoCloseEvidence(client: QueryClient) {
  for (const [cache, quote] of Object.entries(cachedQuotes(client, first.security_code))) {
    for (const field of evidenceKeys) expect.soft(quote, cache).not.toHaveProperty(field);
  }
  expect.soft(client.getQueryData<QuoteItem>(firstKey)?.gaps).toStrictEqual(remainingGaps);
}

describe('T-M1207-SSE-NULL-APPLY SSE quote 局部更新', () => {
  it.each(quoteFields)('验收1 仅 %s 为 JSON null 时清空该字段并更新其余字段和时点', (field) => {
    const client = seedQuoteCaches(initial);
    const expected: { t: string } & Partial<Record<QuoteField, string>> = { ...firstUpdate };
    delete expected[field];

    applyQuoteFrame(client, firstUpdate.t, { ...first, ...firstUpdate, [field]: null });

    expectQuoteCaches(client, first.security_code, expected, [field]);
    expect.soft(client.getQueryData<QuoteItem>(firstKey)?.volume).toBe(initial.volume);
  });

  it.each(['change_pct', 'amount'] as const)('验收1 %s 为十进制零时写入原串', (field) => {
    const client = seedQuoteCaches(initial);
    const update = { ...firstUpdate, [field]: '0' };

    applyQuoteFrame(client, update.t, { ...first, ...update });

    expectQuoteCaches(client, first.security_code, update);
  });

  it('验收2 较新的显式 null 项被接纳', () => {
    const client = seedQuoteCaches(initial);
    const { price, change_pct, t } = firstUpdate;

    applyQuoteFrame(client, t, { ...first, price, change_pct, amount: null, t });

    expectQuoteCaches(client, first.security_code, { price, change_pct, t }, ['amount']);
  });

  it.each(quoteFields)('验收2 较新项缺 %s 时保留三处整项', (field) => {
    const client = seedQuoteCaches(initial);
    const before = structuredClone(cachedEntries(client, first.security_code));
    const incomplete = { ...first, ...firstUpdate, [field]: undefined };

    applyQuoteFrame(client, firstUpdate.t, incomplete);

    expect(cachedEntries(client, first.security_code)).toStrictEqual(before);
  });

  it('验收3 价格清空后恢复新价且不恢复已清收盘证据', () => {
    const client = seedQuoteCaches(initial);
    const { change_pct, amount, t } = firstUpdate;

    applyQuoteFrame(client, t, { ...first, ...firstUpdate, price: null });
    expectQuoteCaches(client, first.security_code, { change_pct, amount, t }, ['price']);
    expectNoCloseEvidence(client);

    applyQuoteFrame(client, secondUpdate.t, { ...first, ...secondUpdate });

    expectQuoteCaches(client, first.security_code, secondUpdate);
    expectNoCloseEvidence(client);
  });

  it('验收4 同帧部分 null 项更新、完整项更新、缺键项保留且截至按层级更新', () => {
    const client = seedQuoteCaches(initial, secondInitial, thirdInitial);
    const before = structuredClone(cachedEntries(client, third.security_code));
    const { price, change_pct, t } = firstUpdate;
    const incomplete = { ...third, price: recoveryUpdate.price, change_pct: recoveryUpdate.change_pct, t: recoveryUpdate.t };

    applyQuoteFrame(client, t, { ...first, ...firstUpdate, amount: null }, { ...second, ...secondUpdate }, incomplete);

    expectQuoteCaches(client, first.security_code, { price, change_pct, t }, ['amount']);
    expectQuoteCaches(client, second.security_code, secondUpdate);
    expect.soft(cachedEntries(client, third.security_code)).toStrictEqual(before);
    // 裁定② A3 取 main：聚合行截至按本行该项时点，帧级 data_as_of 只校验不写行。
    for (const [security, rowTime] of [[first, t], [second, secondUpdate.t]] as const) {
      for (const row of Object.values(aggregateRows(client, security.security_code))) {
        expect.soft(row?.data_as_of, security.security_code).toBe(rowTime);
      }
    }
    expect.soft(client.getQueryData<QuoteItem>(mk.quote(second.security_code))?.data_as_of).toBe(secondUpdate.t);
  });

  it('验收5 价幅额全 null 的报价保留对象并阻止较早有效值回放', () => {
    const client = seedQuoteCaches(initial);
    const { t } = secondUpdate;

    applyQuoteFrame(client, t, { ...first, price: null, change_pct: null, amount: null, t });
    expectQuoteCaches(client, first.security_code, { t }, quoteFields);
    for (const entry of Object.values(cachedEntries(client, first.security_code))) {
      expect.soft(entry?.data_as_of).toBe(t);
    }

    // 回放时点晚于种子、早于清空帧，整项拒收清空帧时会错误地接纳这次回放。
    applyQuoteFrame(client, firstUpdate.t, { ...first, ...firstUpdate });
    expectQuoteCaches(client, first.security_code, { t }, quoteFields);
  });

  it('同帧空串项保留此前已写入的有效报价，另一合法项完整更新', () => {
    const client = seedQuoteCaches(initial, secondInitial);
    applyQuoteFrame(client, firstUpdate.t, { ...first, ...firstUpdate });
    expectQuoteCaches(client, first.security_code, firstUpdate);

    applyQuoteFrame(client, secondUpdate.t, { ...first, ...secondUpdate, amount: '' }, { ...second, ...secondUpdate });

    expectQuoteCaches(client, first.security_code, firstUpdate);
    expectQuoteCaches(client, second.security_code, secondUpdate);
  });

  async function fillQuoteThroughHttp() {
    fakeClock();
    const client = new QueryClient();
    const httpQuote = seedQuote(first, '10.10', '0.25', '1234', firstUpdate.t);
    seedAggregateCaches(client, [httpQuote]);
    const get = vi.spyOn(api, 'apiGet').mockResolvedValue({ items: [httpQuote] });
    try {
      renderHook(() => useQuote(first.security_code), {
        wrapper: ({ children }) => createElement(QueryClientProvider, { client, children }),
      });
      await advance(0);
      expect(get).toHaveBeenCalledWith('/quotes', { codes: first.security_code }, expect.any(AbortSignal), expect.any(Function));
      expect(client.getQueryData(firstKey)).toStrictEqual(httpQuote);
    } finally {
      get.mockRestore();
    }
    return client;
  }

  it.each([
    { scenario: '同瞬时异时区', t: '2026-11-02T07:00:00Z' },
    { scenario: '较新时点', t: secondUpdate.t },
  ])('验收6 HTTP 填入后，$scenario 的 null 帧清空三处金额', async ({ t }) => {
    const client = await fillQuoteThroughHttp();
    const { price, change_pct } = secondUpdate;

    act(() => applyQuoteFrame(client, t, { ...first, price, change_pct, amount: null, t }));

    expectQuoteCaches(client, first.security_code, { price, change_pct, t }, ['amount']);
  });

  it('验收6 HTTP 填入后，较旧 null 帧保留三处整项', async () => {
    const client = await fillQuoteThroughHttp();
    const before = structuredClone(cachedEntries(client, first.security_code));

    act(() => applyQuoteFrame(client, initialTime, { ...first, ...secondUpdate, amount: null, t: initialTime }));

    expect(cachedEntries(client, first.security_code)).toStrictEqual(before);
  });

  it.each(['个股', '终端', '今日焦点'] as const)('验收6 同一 null 帧只在项级 t 较新的%s缓存保留旧项', (newerCache) => {
    const newer = { ...initial, t: secondUpdate.t, data_as_of: secondUpdate.t };
    const client = seedQuoteCaches(initial);
    if (newerCache === '个股') {
      client.setQueryData(firstKey, newer);
    } else {
      const row = aggregateRows(client, first.security_code)[newerCache]!;
      const next = { ...row, quote: { ...row.quote!, t: newer.t }, data_as_of: newer.data_as_of };
      if (newerCache === '终端') client.setQueryData<TerminalRows>(terminalKey, { rows: [{ ...next, security_type: 'stock' }] });
      else client.setQueryData<TodayFocus>(todayKey, { focus: { items: [next], more: false } });
    }
    const before = structuredClone(cachedEntries(client, first.security_code)[newerCache]);
    const { price, change_pct, t } = firstUpdate;

    applyQuoteFrame(client, t, { ...first, ...firstUpdate, amount: null });

    expect.soft(cachedEntries(client, first.security_code)[newerCache]).toStrictEqual(before);
    for (const [cache, quote] of Object.entries(cachedQuotes(client, first.security_code))) {
      if (cache === newerCache) continue;
      expect.soft(quote, cache).toMatchObject({ price, change_pct, t });
      expect.soft(quote, cache).toHaveProperty('amount');
      expect.soft(quote?.amount, cache).toBeNull();
    }
  });

  it('验收7 price:null 清三处收盘证据和个股待终值，保留量与观察钟', () => {
    const client = seedQuoteCaches(initial);
    expect(advanceQuoteObservation(client, initialTime)).toBe(true);
    const observed = quoteFreshnessAt(client).now;
    expect(observed).toEqual(new Date(initialTime));
    const { change_pct, amount, t } = firstUpdate;

    applyQuoteFrame(client, t, { ...first, ...firstUpdate, price: null });

    expectQuoteCaches(client, first.security_code, { change_pct, amount, t }, ['price']);
    expectNoCloseEvidence(client);
    expect.soft(client.getQueryData<QuoteItem>(firstKey)?.volume).toBe(initial.volume);
    expect.soft(quoteFreshnessAt(client).now).toEqual(observed);
  });

  it.each(['change_pct', 'amount'] as const)('验收7 同价同一 t 原串仅清 %s 时保留收盘证据和个股待终值', (field) => {
    const client = seedQuoteCaches(initial);
    const { price, change_pct, amount, t, closing_snapshot_at, formal_close_at } = initial;
    const update = { price, change_pct, amount, t, [field]: null };

    applyQuoteFrame(client, t, { ...first, ...update });

    for (const [cache, quote] of Object.entries(cachedQuotes(client, first.security_code))) {
      expect.soft(quote, cache).toMatchObject({ ...update, closing_snapshot_at, formal_close_at });
    }
    expect.soft(client.getQueryData<QuoteItem>(firstKey)?.gaps).toStrictEqual([remainingGaps[0], pending, remainingGaps[1]]);
  });

  const invalidTimes = [
    { scenario: '为 null', value: null },
    { scenario: '缺失', value: undefined },
  ];

  it.each(invalidTimes)('验收8 项级 t $scenario 时只拒该项', ({ value: t }) => {
    const client = seedQuoteCaches(initial, secondInitial);
    const before = structuredClone(cachedEntries(client, first.security_code));

    applyQuoteFrame(client, secondUpdate.t, { ...first, ...firstUpdate, t }, { ...second, ...secondUpdate });

    expect(cachedEntries(client, first.security_code)).toStrictEqual(before);
    expectQuoteCaches(client, second.security_code, secondUpdate);
  });

  it.each(invalidTimes)('验收8 帧级 data_as_of $scenario 时拒整帧', ({ value: dataAsOf }) => {
    const client = seedQuoteCaches(initial, secondInitial);
    const codes = [first.security_code, second.security_code];
    const before = codes.map(code => structuredClone(cachedEntries(client, code)));

    applyQuoteFrame(client, dataAsOf, { ...first, ...firstUpdate }, { ...second, ...secondUpdate });

    expect(codes.map(code => cachedEntries(client, code))).toStrictEqual(before);
  });
});

describe('个股页的缺失报价展示', () => {
  async function openStockAtClose() {
    const t = firstUpdate.t;
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(recoveryUpdate.t));
    mockLoginAs('demo_user');
    const code = first.security_code;
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    const profile: SecurityProfile = {
      ...first, type: 'stock', exchange: 'SH', board: null, list_date: null, list_date_basis: null, delist_date: null,
      listing_status: 'listed', risk_flag: null, former_names: [], code_history: [], master_as_of: t,
      attribution: '合成测试夹具', industry: null, concepts: [], total_shares: '20000000', float_shares: '10000000',
      suspended: false, sources: [], data_status: 'fresh', data_as_of: t, gaps: [],
    };
    const quote: QuoteItem = { ...initial, ...firstUpdate, data_as_of: t, gaps: [] };
    const minuteBars: BarsResponse = {
      ...first, freq: '1m', adjust: 'none', pre_close: '10.00', items: [], next_before: null, adjust_as_of: null,
      data_status: 'fresh', data_as_of: t, gaps: [],
    };
    client.setQueryData(mk.profile(code), profile);
    client.setQueryData(firstKey, quote);
    client.setQueryData(mk.bars(code, '1m', 'none', 240), minuteBars);
    client.setQueryData(mk.barsWindow(code, 'd', 'qfq', 250), {
      pages: [{ ...minuteBars, freq: 'd', adjust: 'qfq', pre_close: null }], pageParams: [null],
    });

    render(createElement(AppProviders, { client, children:
      createElement(MemoryRouter, { initialEntries: ['/stocks/' + code] },
        createElement(Routes, null,
          createElement(Route, { path: '/stocks/:code', element: createElement(StockPage) }))),
    }));
    const head = within(await screen.findByTestId('stock-head'));
    const stat = (label: string) => within(head.getByText(label, { exact: true }).parentElement!);

    // 直接填入可空报价，独立检验展示层，避免 SSE 目前拒收 null 遮住展示断言。
    const showQuote = (patch: Partial<QuoteItem>) =>
      actOnQueryUpdate(() => { client.setQueryData(firstKey, { ...quote, ...patch }); });
    expect(head.getByText('12.34', { exact: true })).toBeVisible();
    return { head, stat, showQuote };
  }

  it('验收7 stale 且北京时间 15:00 的空价不显示个股收盘标签', async () => {
    const { head, showQuote } = await openStockAtClose();
    expect(head.getByTestId('quote-stale-tag')).toHaveTextContent('收盘价');

    await showQuote({ price: null });

    expect(head.queryByText('12.34', { exact: true })).toBeNull();
    expect(head.queryByTestId('quote-stale-tag')).toBeNull();
  });

  it('验收7 个股空价显示缺失，不显示涨跌额或总市值和流通市值', async () => {
    const { head, stat, showQuote } = await openStockAtClose();
    expect(head.getByText('+2.34 (-1.20%)', { exact: true })).toBeVisible();
    expect(stat('总市值').getByText('2.47亿')).toBeVisible();
    expect(stat('流通市值').getByText('1.23亿')).toBeVisible();

    await showQuote({ price: null });

    expect(head.getByText('—', { selector: '.q-price', exact: true })).toBeVisible();
    expect(head.getByText('(-1.20%)', { exact: true })).toBeVisible();
    expect(stat('总市值').getByText('—', { exact: true })).toBeVisible();
    expect(stat('流通市值').getByText('—', { exact: true })).toBeVisible();
  });

  it('验收1 个股空额显示缺失，十进制零额显示零', async () => {
    const { stat, showQuote } = await openStockAtClose();

    await showQuote({ amount: null });
    expect(stat('成交额').getByText('—', { exact: true })).toBeVisible();

    await showQuote({ amount: '0' });
    expect(stat('成交额').getByText('0', { exact: true })).toBeVisible();
  });
});
