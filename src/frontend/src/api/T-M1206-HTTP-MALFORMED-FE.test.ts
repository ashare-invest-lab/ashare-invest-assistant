import { QueryClient, QueryClientProvider, type QueryKey } from '@tanstack/react-query';
import { render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { createElement, type PropsWithChildren } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { advanceQuoteObservation, quoteFreshnessAt } from '../lib/quoteDisplay';
import { server } from '../mocks/server';
import { TERMINAL_ROWS } from '../mocks/fixtures';
import { StockPage } from '../pages/stock/StockPage';
import { actOnQueryUpdate, waitForQueryCommit } from '../test/timing';
import { apiGet } from './client';
import { useQuote } from './marketQueries';
import type { SecurityProfile } from './marketTypes';
import { useTerminal, useToday } from './queries';
import type { BarsResponse, QuoteItem, TerminalResponse, TerminalRow, TodayResponse } from './types';

vi.mock('../pages/stock/PriceChartPanel', () => ({ PriceChartPanel: () => null }));
vi.mock('../pages/stock/StockTabs', () => ({
  AnnouncementsTab: () => null, FactorsTab: () => null, FinancialsTab: () => null, FundFlowTab: () => null,
}));
vi.mock('../features/research/AddToResearch', () => ({ AddToResearch: () => null }));
vi.mock('../features/watchlist/WatchlistToggle', () => ({ WatchlistToggle: () => null }));

// 全部为合成响应。以固定浏览器接收钟校验 HTTP 行情时点。
const arrayCode = '999991.SH';
const timeCode = '999992.SH';
const emptyCode = '999993.SH';
const rowCode = '999994.SH';
const secondRowCode = '999995.SH';
const day = '2041-05-07';
const oldAt = day + 'T01:00:00+08:00';
const newAt = day + 'T02:04:05+08:00';
const observedAt = day + 'T02:05:00+08:00';
const laterObservation = day + 'T02:06:00+08:00';
const equalTimes = [
  '2041-05-06T18:04:05.123456Z',
  '2041-05-06T18:04:05.123456+00:00',
  '2041-05-07T02:04:05.123456+08:00',
] as const;
const earlierMicrosecond = '2041-05-07T02:04:05.123455+08:00';
const validFractions = [
  ['0', newAt],
  ['1', day + 'T02:04:05.1+08:00'],
  ['3', day + 'T02:04:05.123+08:00'],
  ['6', equalTimes[2]],
] as const;
const missing = Symbol('缺键');

beforeEach(() => vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(laterObservation) }));

const badTimes = [
  ['空小数点', day + 'T02:04:05.+08:00'],
  ['7 位小数', day + 'T02:04:05.1234567+08:00'],
  ['自然语言', 'Tue, 07 May 2041 02:04:05 GMT'],
  ['斜杠日期', '2041/05/07 02:04:05 GMT+0800'],
  ['首尾空白', ' ' + newAt + ' '],
  ['无时区', day + 'T02:04:05'],
  ['非法偏移分钟', day + 'T02:04:05+08:60'],
  ['越界偏移小时', day + 'T02:04:05+24:00'],
  ['不可解析', 'invalid datetime'],
  ['进位日期', '2041-02-29T02:04:05+08:00'],
  ['24:00', '2041-05-06T24:00:00+08:00'],
  ['纯日期', day],
  ['数字', 20410507],
  ['Unix 毫秒', Date.parse(newAt)],
  ['对象', { at: newAt }],
  ['数组', [newAt]],
  ['布尔', true],
  ['空串', ''],
  ['缺键', missing],
] as const;

const badDecimals = [
  ['空串', ''],
  ['缺键', missing],
  ['JSON 数字', 0],
  ['科学计数', '1e0'],
  ['空格', ' '],
  ['前导加号', '+1'],
] as const;

function replaceField(source: object, field: string, value: unknown) {
  const updated: Record<string, unknown> = { ...source, [field]: value };
  if (value === missing) delete updated[field];
  return updated;
}

function quote(code = arrayCode, at = oldAt, price = '10.10'): QuoteItem {
  return {
    security_code: code, name: '虚构证券', price, change_pct: '0.10', amount: '200.50',
    volume: '100', t: at, data_as_of: at, data_status: 'fresh', gaps: [],
  };
}

function unavailable(code = emptyCode): QuoteItem {
  return {
    ...quote(code), price: null, change_pct: null, amount: null, volume: null,
    t: null, data_as_of: null, data_status: 'unavailable',
    gaps: [{ key: 'quotes', reason: 'no_source', message: '虚构空态' }],
  };
}

type Endpoint = 'quotes' | 'terminal' | 'today';
type Reply = ({ body: unknown } | { raw: string }) & { etag?: string; date?: string };
function serve(endpoint: Endpoint, initial: Reply) {
  let reply = initial;
  const requests: { etag: string | null; query: string }[] = [];
  server.use(http.get('/api/v1/' + endpoint, ({ request }) => {
    requests.push({ etag: request.headers.get('If-None-Match'), query: new URL(request.url).search });
    const { etag, date } = reply;
    const headers = new Headers({ 'Content-Type': 'application/json' });
    if (etag) headers.set('ETag', etag);
    if (date) headers.set('Date', date);
    return new HttpResponse('raw' in reply ? reply.raw : JSON.stringify(reply.body), { status: 200, headers });
  }));
  return { requests, replace: (next: Reply) => { reply = next; } };
}

const newClient = () => new QueryClient({
  defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
});
const provider = (client: QueryClient) => ({ children }: PropsWithChildren) =>
  createElement(QueryClientProvider, { client }, children);

async function open(endpoint: Endpoint, initial: Reply, code = arrayCode) {
  const client = newClient();
  const key: QueryKey = endpoint === 'quotes' ? ['quotes', code]
    : endpoint === 'terminal' ? ['terminal', 'all'] : ['today'];
  const response = serve(endpoint, initial);
  const hook = endpoint === 'quotes' ? () => useQuote(code)
    : endpoint === 'terminal' ? () => useTerminal('all') : useToday;
  renderHook<unknown, void>(hook, { wrapper: provider(client) });
  const state = () => client.getQueryState(key);
  const data = () => client.getQueryData(key);
  await waitFor(() => expect(state()?.fetchStatus).toBe('idle'));
  const query = endpoint === 'quotes' ? '?codes=' + code : endpoint === 'terminal' ? '?scope=all' : '';
  expect(response.requests.map(request => request.query)).toEqual([query]);

  async function deliver(next: Reply) {
    const before = response.requests.length;
    response.replace(next);
    await actOnQueryUpdate(() => client.refetchQueries({ queryKey: key, exact: true }));
    expect(response.requests.slice(before).map(request => request.query)).toEqual([query]);
    expect(state()?.fetchStatus).toBe('idle');
  }
  return { client, data, state, deliver, requests: response.requests };
}

async function openQuote(initial = quote(), etag?: string) {
  const session = await open('quotes', { body: { items: [initial] }, etag }, initial.security_code);
  expect(session.state()?.status).toBe('success');
  expect(session.data()).toEqual(initial);
  return session;
}

function expectRejected(session: Awaited<ReturnType<typeof open>>, previous: unknown) {
  expect({
    cacheUnchanged: session.data() === previous,
    status: session.state()?.status,
  }).toEqual({ cacheUnchanged: true, status: 'error' });
}

describe('GET /quotes HTTP', () => {
  it('合法十进制更新保留原串，零成交额照收', async () => {
    const session = await openQuote();
    const next = { ...quote(arrayCode, newAt, '11.020'), change_pct: '-0.0100', amount: '0.00' };
    await session.deliver({ body: { items: [next] } });
    expect(session.data()).toEqual(next);
  });

  it.each(['price', 'change_pct', 'amount', 'volume'].flatMap(field =>
    badDecimals.map(([kind, value]) => ({ field, kind, value })),
  ))('拒收 $field 的非法十进制（$kind），保留旧报价', async ({ field, value }) => {
    const session = await openQuote();
    const previous = session.data();
    await session.deliver({ body: { items: [replaceField(quote(arrayCode, newAt, '11.20'), field, value)] } });
    expectRejected(session, previous);
  });

  it.each(validFractions)('接受 %s 位小数秒并保留 t/data_as_of 原串', async (_digits, at) => {
    const session = await openQuote(quote(timeCode));
    const next = quote(timeCode, at, '11.20');
    await session.deliver({ body: { items: [next] } });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toEqual(next);
  });

  it.each(['t', 'data_as_of'].flatMap(field =>
    badTimes.map(([kind, value]) => ({ field, kind, value })),
  ))('拒收 $field 的非法时点（$kind），另一字段合法', async ({ field, value }) => {
    const session = await openQuote(quote(timeCode));
    const previous = session.data();
    await session.deliver({ body: { items: [replaceField(quote(timeCode, newAt, '11.20'), field, value)] } });
    expectRejected(session, previous);
  });

  it('三偏移同瞬时可更新并保留原串，跨 UTC 日的早一秒报价不回写', async () => {
    const session = await openQuote(quote(timeCode));
    for (const [index, at] of equalTimes.entries()) {
      const next = quote(timeCode, at, String(11 + index) + '.20');
      await session.deliver({ body: { items: [next] } });
      expect(session.data()).toEqual(next);
    }
    const previous = session.data();
    await session.deliver({ body: { items: [quote(timeCode, '2041-05-06T18:04:04.123456Z', '14.20')] } });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toBe(previous);
  });

  it('同毫秒早一微秒的 HTTP 报价不覆盖较新报价', async () => {
    const session = await openQuote(quote(timeCode, equalTimes[0]));
    const previous = session.data();
    await session.deliver({ body: { items: [quote(timeCode, earlierMicrosecond, '11.20')] } });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toBe(previous);
  });

  it.each(['no_source', 'not_yet_published', 'data_licence_unavailable'] as const)(
    '合法空项 %s 清空六字段并保留身份及缺口', async reason => {
      const session = await openQuote(quote(emptyCode));
      const next = { ...unavailable(), gaps: [{ key: 'quotes', reason, message: '虚构空态' }] };
      await session.deliver({ body: { items: [next] } });
      expect(session.state()?.status).toBe('success');
      expect(session.data()).toEqual(next);
    },
  );

  it('items: [] 清空为整项 null', async () => {
    const session = await openQuote();
    await session.deliver({ body: { items: [] } });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toBeNull();
  });

  const mixed = quote(arrayCode, newAt, '11.20');
  const badTarget = { ...mixed, price: '' };
  it.each([
    ['null 项在前', [null, mixed]],
    ['畸形同码项在前', [badTarget, mixed]],
  ] as const)('%s，仍提交唯一可信同码项', async (_label, items) => {
    const session = await openQuote();
    await session.deliver({ body: { items } });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toEqual(mixed);
  });

  it('畸形同码项在后，仍提交唯一可信同码项', async () => {
    const session = await openQuote();
    await session.deliver({ body: { items: [mixed, badTarget] } });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toEqual(mixed);
  });

  it.each([
    ['重复可信同码', [mixed, { ...mixed, price: '12.20' }]],
    ['只有错码', [quote(timeCode, newAt)]],
    ['坏同码和合法错码', [badTarget, quote(timeCode, newAt)]],
    ['简称缺键', [replaceField(mixed, 'name', missing)]],
    ['状态未知', [{ ...mixed, data_status: 'invalid' }]],
    ['缺口缺键', [replaceField(mixed, 'gaps', missing)]],
    ['缺口内缺原因', [{ ...mixed, gaps: [{ key: 'quotes', message: '虚构空态' }] }]],
    ['未授权缺口带价', [{ ...mixed, gaps: unavailable().gaps.map(gap => ({ ...gap, reason: 'data_licence_unavailable' })) }]],
    ['空时点带价', [{ ...mixed, t: null, data_as_of: null }]],
    ['单空时点', [{ ...mixed, data_as_of: null }]],
  ] as const)('非空 items 含%s且无唯一可信目标，保留同键旧值', async (_label, items) => {
    const session = await openQuote();
    const previous = session.data();
    await session.deliver({ body: { items } });
    expectRejected(session, previous);
  });

  it('坏项重读保留已有合法空项并进入错误态', async () => {
    const session = await openQuote(unavailable());
    const previous = session.data();
    await session.deliver({ body: { items: [{ ...quote(emptyCode, newAt), t: null }] } });
    expectRejected(session, previous);
  });

  it('首次只有坏目标项时进入查询错误态，随后合法响应恢复', async () => {
    const session = await open('quotes', { body: { items: [badTarget] } });
    const rejected = { status: session.state()?.status, data: session.data() };
    await session.deliver({ body: { items: [mixed] } });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toEqual(mixed);
    expect(rejected).toEqual({ status: 'error', data: undefined });
  });

  it.each<[string, Reply]>([
    ['非 JSON', { raw: '<html>虚构响应</html>' }], ['空体', { body: undefined }],
    ['根数组', { body: [mixed] }], ['缺 items', { body: {} }], ['items 非数组', { body: { items: {} } }],
  ])('畸形 200（%s）进入查询错误态并保留旧值', async (_label, reply) => {
    const session = await openQuote();
    const previous = session.data();
    await session.deliver(reply);
    expectRejected(session, previous);
  });

  it.each([
    ['畸形整包', { items: {} }],
    ['只有坏项', { items: [badTarget] }],
    ['部分接收', { items: [mixed, badTarget] }],
  ] as const)('%s的原体不登记 ETag，并使旧条件实体失效', async (_label, body) => {
    const session = await openQuote(quote(), 'W/"valid"');
    await session.deliver({ body, etag: 'W/"malformed"' });
    const next = quote(arrayCode, laterObservation, '12.20');
    await session.deliver({ body: { items: [next] } });
    expect(session.data()).toEqual(next);
    expect(session.requests.map(request => request.etag)).toEqual([null, 'W/"valid"', null]);
  });
});

type Aggregate = 'terminal' | 'today';

function row(at: string, security_code = rowCode, price = '10.10'): TerminalRow {
  return {
    security_code, name: '虚构证券', quote: { t: at, price, change_pct: '0.10', amount: '200.50' },
    data_as_of: at, data_status: 'fresh', security_type: 'stock', in_watchlist: true, focus: true,
    holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
  };
}

function noQuoteRow(security_code = rowCode): TerminalRow {
  return { ...row(oldAt, security_code), quote: null, data_as_of: null, data_status: 'unavailable' };
}

function suggestionRow(at: string): TerminalRow {
  return {
    ...noQuoteRow(secondRowCode), data_as_of: at, data_status: 'partial',
    suggestion: {
      id: '00000000-0000-4000-8000-000000000002', created_at: at, status: 'active', consensus: 'none',
      actions: [], executability_status: 'not_applicable', divergent_dimensions: [], top_score: null,
    },
  };
}

function snapshot(endpoint: Aggregate, rows: TerminalRow[], data_as_of: string | null, updated = false) {
  const shared = {
    account_id: '00000000-0000-4000-8000-000000000001', server_time: updated ? laterObservation : observedAt,
    trade_date: day, session: 'pre_open', stale_threshold_s: 7200, unread_notifications: updated ? 2 : 1,
    data_as_of, data_status: data_as_of ? 'fresh' : 'partial', gaps: [],
  } satisfies Pick<TerminalResponse, 'account_id' | 'server_time' | 'trade_date' | 'session' | 'stale_threshold_s' | 'unread_notifications' | 'gaps'>
    & { data_as_of: string | null; data_status: 'fresh' | 'partial' };
  if (endpoint === 'terminal') {
    return { ...shared, account: null, rows, truncated: false } satisfies TerminalResponse;
  }
  const empty = { items: [], more: false };
  return {
    ...shared, focus: { items: rows, more: false },
    market: { regime: null, regime_position_range: null, data_status: 'unavailable' },
    daily_report: { date: day, status: 'not_yet' },
    reconciliation: { status: 'not_imported', as_of: null, diff_count: 0, important_count: 0 },
    pending_plan_drafts: empty, released_reasons: empty, risk_flags: empty, invalidations_today: empty,
    alerts: empty, plan_triggers: empty, data_gaps: empty, evidence: [],
  } satisfies TodayResponse;
}

function withRows(endpoint: Aggregate, body: object, rows: object[]) {
  return endpoint === 'terminal' ? { ...body, rows } : { ...body, focus: { items: rows, more: false } };
}

async function openAggregate(endpoint: Aggregate) {
  const initial = snapshot(endpoint, [row(oldAt), suggestionRow(oldAt)], oldAt);
  const session = await open(endpoint, { body: initial });
  expect(session.state()?.status).toBe('success');
  expect(session.data()).toEqual(initial);
  advanceQuoteObservation(session.client, observedAt);
  return session;
}

async function expectWholeSnapshotRejected(endpoint: Aggregate, body: object) {
  const session = await openAggregate(endpoint);
  const previous = session.data();
  const clock = quoteFreshnessAt(session.client).now;
  expect(clock).toEqual(new Date(observedAt));
  await session.deliver({ body, date: new Date(laterObservation).toUTCString() });
  expect({
    cacheUnchanged: session.data() === previous,
    status: session.state()?.status,
    observation: quoteFreshnessAt(session.client).now,
  }).toEqual({ cacheUnchanged: true, status: 'error', observation: clock });
}

describe.each(['terminal', 'today'] as const)('GET /%s HTTP', endpoint => {
  it.each(validFractions)('接受 %s 位小数秒及合法十进制，保留顶层、行级与 quote.t 原串', async (_digits, at) => {
    const session = await openAggregate(endpoint);
    const next = snapshot(endpoint, [row(at, rowCode, '11.020'), suggestionRow(at)], at, true);
    await session.deliver({ body: next });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toEqual(next);
  });

  it.each(['price', 'change_pct', 'amount'].flatMap(field =>
    badDecimals.map(([kind, value]) => ({ field, kind, value })),
  ))('拒收 quote.$field 的非法十进制（$kind），保留整份旧快照和观察钟', async ({ field, value }) => {
    const good = row(newAt, rowCode, '11.20');
    const bad = { ...row(newAt, secondRowCode, '12.20'), quote: replaceField(good.quote!, field, value) };
    const next = snapshot(endpoint, [good], newAt, true);
    await expectWholeSnapshotRejected(endpoint, withRows(endpoint, next, [good, bad]));
  });

  it.each(['顶层 data_as_of', '行级 data_as_of', 'quote.t'].flatMap(field =>
    badTimes.map(([kind, value]) => ({ field, kind, value })),
  ))('拒收 $field 的非法时点（$kind），保留整份旧快照和观察钟', async ({ field, value }) => {
    const good = row(newAt, rowCode, '11.20');
    const second = row(newAt, secondRowCode, '12.20');
    const next = snapshot(endpoint, [good, second], newAt, true);
    const bad = field === '顶层 data_as_of' ? replaceField(next, 'data_as_of', value)
      : field === '行级 data_as_of'
        ? withRows(endpoint, next, [good, replaceField(second, 'data_as_of', value)])
        : withRows(endpoint, next, [good, { ...second, quote: replaceField(second.quote!, 't', value) }]);
    await expectWholeSnapshotRejected(endpoint, bad);
  });

  it('仅建议行的 data_as_of 畸形也拒收整份快照', async () => {
    const good = row(newAt, rowCode, '11.20');
    const advice = suggestionRow(newAt);
    const next = snapshot(endpoint, [good, advice], newAt, true);
    await expectWholeSnapshotRejected(endpoint, withRows(endpoint, next, [good, { ...advice, data_as_of: '' }]));
  });

  it.each(['closing_snapshot_at', 'formal_close_at'])('拒收畸形收盘证据 %s，保留整份旧快照和观察钟', async field => {
    const good = row(newAt, rowCode, '11.20');
    const bad = { ...good, quote: { ...good.quote, [field]: day + 'T02:04:05.1234567+08:00' } };
    await expectWholeSnapshotRejected(endpoint, withRows(endpoint, snapshot(endpoint, [good], newAt, true), [bad]));
  });

  it('三偏移的等价瞬时照收，保留各层原串', async () => {
    const session = await openAggregate(endpoint);
    const priced = { ...row(equalTimes[2], rowCode, '11.20'), data_as_of: equalTimes[0] };
    const next = snapshot(endpoint, [priced, suggestionRow(equalTimes[1])], equalTimes[2], true);
    await session.deliver({ body: next });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toEqual(next);
  });

  it('顶层恰等于最早行的微秒，较晚行排在前也照收', async () => {
    const session = await openAggregate(endpoint);
    const next = snapshot(endpoint, [row(equalTimes[0]), suggestionRow(earlierMicrosecond)], earlierMicrosecond, true);
    await session.deliver({ body: next });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toEqual(next);
  });

  it('顶层取较晚行且比最早行大一微秒时拒收整份', async () => {
    await expectWholeSnapshotRejected(endpoint,
      snapshot(endpoint, [row(equalTimes[0]), suggestionRow(earlierMicrosecond)], equalTimes[0], true));
  });

  it('畸形聚合 200 的原体不登记 ETag，并使旧条件实体失效', async () => {
    const first = snapshot(endpoint, [row(oldAt)], oldAt);
    const session = await open(endpoint, { body: first, etag: 'W/"valid"' });
    expect(session.data()).toEqual(first);
    const next = snapshot(endpoint, [row(newAt, rowCode, '11.20')], newAt, true);
    await session.deliver({ body: { ...next, data_as_of: '' }, etag: 'W/"malformed"' });
    await session.deliver({ body: next });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toEqual(next);
    expect(session.requests.map(request => request.etag)).toEqual([null, 'W/"valid"', null]);
  });

  it('合法 quote:null、显式空截至和正常空列表写回', async () => {
    const session = await openAggregate(endpoint);
    const advice = snapshot(endpoint, [noQuoteRow(), suggestionRow(newAt)], newAt, true);
    const allNull = snapshot(endpoint, [noQuoteRow()], null, true);
    const empty = snapshot(endpoint, [], null, true);
    for (const next of [advice, allNull, empty]) {
      await session.deliver({ body: next });
      expect(session.state()?.status).toBe('success');
      expect(session.data()).toEqual(next);
    }
  });

  it('非空 quote 的可空涨跌幅及成交额照收', async () => {
    const session = await openAggregate(endpoint);
    const priced = row(newAt, rowCode, '11.20');
    priced.quote = { ...priced.quote!, change_pct: null, amount: null };
    const next = snapshot(endpoint, [priced], newAt, true);
    await session.deliver({ body: next });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toEqual(next);
  });
});

async function expectShanghaiPreviousClose(at: string, source: 'd' | '1m') {
  const item = quote(timeCode, at);
  const profile: SecurityProfile = {
    security_code: timeCode, name: item.name, type: 'stock', exchange: 'SH', board: null,
    list_date: null, list_date_basis: null, delist_date: null, listing_status: 'listed',
    risk_flag: null, former_names: [], code_history: [], master_as_of: day, attribution: '虚构主数据',
    industry: null, concepts: [], total_shares: null, float_shares: null, suspended: false,
    sources: [], data_status: 'fresh', data_as_of: null, gaps: [],
  };
  serve('quotes', { body: { items: [item] } });
  server.use(
    http.get('/api/v1/securities/' + timeCode, () => HttpResponse.json(profile)),
    http.get('/api/v1/securities/' + timeCode + '/bars', ({ request }) => {
      const intraday = new URL(request.url).searchParams.get('freq') === '1m';
      const daily = !intraday && source === 'd';
      const minute = intraday && source === '1m';
      return HttpResponse.json({
        security_code: timeCode, name: item.name, freq: intraday ? '1m' : 'd',
        adjust: intraday ? 'none' : 'qfq', adjust_as_of: null, next_before: null,
        pre_close: minute ? '9.50' : null, data_as_of: minute ? newAt : null,
        items: daily ? [{
          t: day, open: '9.70', high: '10.10', low: '9.60', close: '10.10', pre_close: '9.50',
          volume: '100', amount: '200.50', avg_price: null, is_final: false,
        }] : [],
        gaps: [], data_status: daily || minute ? 'fresh' : 'unavailable',
      } satisfies BarsResponse);
    }),
    http.get('/api/v1/horizon-assessments', () => new HttpResponse(null, { status: 404 })),
  );
  const client = newClient();
  render(createElement(QueryClientProvider, { client },
    createElement(MemoryRouter, { initialEntries: ['/stocks/' + timeCode] },
      createElement(Routes, null, createElement(Route, { path: '/stocks/:code', element: createElement(StockPage) })))));
  const head = await screen.findByTestId('stock-head');
  await waitForQueryCommit(client, ['quotes', timeCode]);
  await waitForQueryCommit(client, ['bars', timeCode, 'd', 'qfq', 'window:250']);
  await waitForQueryCommit(client, ['bars', timeCode, '1m', 'none', 240]);
  expect(client.getQueryData(['quotes', timeCode])).toEqual(item);
  const previousClose = within(head).getByText('昨收', { selector: 'label' }).parentElement!;
  expect(previousClose.querySelector('b')).toHaveTextContent(/^9\.50$/);
}

describe('个股页 HTTP 报价的北京时间归日', () => {
  it.each(['d', '1m'] as const)('+08:00 报价匹配 %s 昨收', async source => {
    await expectShanghaiPreviousClose(equalTimes[2], source);
  });

  it.each([
    { offset: 'Z', at: equalTimes[0], source: 'd' },
    { offset: '+00:00', at: equalTimes[1], source: 'd' },
    { offset: 'Z', at: equalTimes[0], source: '1m' },
    { offset: '+00:00', at: equalTimes[1], source: '1m' },
  ] as const)('$offset 报价匹配次一北京日的 $source 昨收', async ({ at, source }) => {
    await expectShanghaiPreviousClose(at, source);
  });
});

function responseGate() {
  let release!: () => void;
  const promise = new Promise<void>(resolve => { release = resolve; });
  return { promise, release };
}

describe('HTTP 回归反例 1–6', () => {
  describe.each(['terminal', 'today'] as const)('/%s 聚合行', endpoint => {
    it('反例 1 有价但行截至为空时拒收整份；空行和仅建议行仍照收', async () => {
      const bad = { ...row(newAt, rowCode, '11.20'), data_as_of: null };
      await expectWholeSnapshotRejected(endpoint, snapshot(endpoint, [bad], null, true));

      const session = await openAggregate(endpoint);
      const empty = noQuoteRow();
      const advice = suggestionRow(newAt);
      for (const next of [snapshot(endpoint, [empty], null), snapshot(endpoint, [empty, advice], newAt)]) {
        await session.deliver({ body: next });
        expect(session.state()?.status).toBe('success');
        expect(session.data()).toEqual(next);
      }
    });

    it.each(['聚合行', '行内 quote'] as const)('反例 2 拒收%s的内部计龄标记，保留服务端 stale', async field => {
      const stale = { ...row(newAt), data_status: 'stale' } as const;
      const initial = snapshot(endpoint, [stale], newAt);
      const session = await open(endpoint, { body: initial });
      expect(session.state()?.status).toBe('success');
      expect(session.data()).toEqual(initial);

      const tagged = field === '聚合行' ? { ...stale, quoteStaleByAge: true }
        : { ...stale, quote: { ...stale.quote!, quoteStaleByAge: true } };
      const previous = session.data();
      await session.deliver({ body: snapshot(endpoint, [tagged], newAt, true) });
      expectRejected(session, previous);
    });
  });

  it('反例 2 拒收个股项的内部计龄标记，保留服务端 stale', async () => {
    const stale = { ...quote(arrayCode, newAt), data_status: 'stale' } as const;
    const session = await openQuote(stale);
    const previous = session.data();
    await session.deliver({ body: { items: [{ ...stale, quoteStaleByAge: true }] } });
    expectRejected(session, previous);
  });

  it.each(['A 先到', 'B 先到'] as const)('反例 3 %s时，较早请求的畸形 200 不破坏较新请求的 304', async first => {
    const valid = quote();
    const tag = 'W/"shared"';
    const a = await openQuote(valid, tag);
    const b = newClient();
    const key = ['quotes', arrayCode];
    const gateA = responseGate();
    const gateB = responseGate();
    const conditionalHeaders: (string | null)[] = [];
    server.use(http.get('/api/v1/quotes', async ({ request }) => {
      conditionalHeaders.push(request.headers.get('If-None-Match'));
      if (conditionalHeaders.length === 1) {
        await gateA.promise;
        return HttpResponse.json({ items: [{}] }, { headers: { ETag: 'W/"bad"' } });
      }
      await gateB.promise;
      return new HttpResponse(null, { status: 304 });
    }));

    try {
      const pendingA = a.client.refetchQueries({ queryKey: key, exact: true });
      await waitFor(() => expect(conditionalHeaders).toEqual([tag]));
      renderHook(() => useQuote(arrayCode), { wrapper: provider(b) });
      await waitFor(() => expect(conditionalHeaders).toEqual([tag, tag]));
      const finishA = async () => {
        gateA.release();
        await actOnQueryUpdate(() => pendingA);
        expect(a.state()?.error).toMatchObject({ code: 'INVALID_RESPONSE' });
        expect(a.data()).toEqual(valid);
      };
      const finishB = async () => {
        gateB.release();
        await waitFor(() => expect(b.getQueryState(key)?.status).toBe('success'));
        expect(b.getQueryData(key)).toEqual(valid);
      };
      if (first === 'A 先到') {
        await finishA();
        await finishB();
      } else {
        await finishB();
        await finishA();
      }
      await actOnQueryUpdate(() => b.refetchQueries({ queryKey: key, exact: true, type: 'active' }));
      expect(conditionalHeaders).toEqual([tag, tag, tag]);
      expect(b.getQueryState(key)?.status).toBe('success');
      expect(b.getQueryData(key)).toEqual(valid);
    } finally {
      gateA.release();
      gateB.release();
    }
  });

  it('反例 3 当前持有者收到畸形体会清掉自己的旧条件实体', async () => {
    const session = await openQuote(quote(), 'W/"old"');
    const previous = session.data();
    await session.deliver({ body: { items: [{}] }, etag: 'W/"bad"' });
    expectRejected(session, previous);
    const valid = quote(arrayCode, newAt);
    await session.deliver({ body: { items: [valid] } });
    expect(session.requests.map(request => request.etag)).toEqual([null, 'W/"old"', null]);
    expect(session.data()).toEqual(valid);
  });

  it.each(['目标在前', '别码在前'] as const)('反例 4 %s时，个股部分接收展示目标，旧 ETag 失效', async order => {
    const session = await openQuote(quote(), 'W/"old"');
    const target = quote(arrayCode, newAt, '11.20');
    const other = quote(timeCode, newAt, '12.20');
    const items = order === '目标在前' ? [target, other] : [other, target];
    await session.deliver({ body: { items }, etag: 'W/"mixed"' });
    expect(session.state()?.status).toBe('success');
    expect(session.data()).toEqual(target);
    await session.deliver({ body: { items: [target] } });
    expect(session.requests.map(request => request.etag)).toEqual([null, 'W/"old"', null]);
  });

  it('反例 4 /today 冲突 rows 在登记前拒收且保留旧快照和观察钟', async () => {
    const first = snapshot('today', [row(oldAt)], oldAt);
    const session = await open('today', { body: first, etag: 'W/"old"' });
    expect(session.data()).toEqual(first);
    const previous = session.data();
    advanceQuoteObservation(session.client, observedAt);
    const next = snapshot('today', [row(newAt)], newAt, true);
    await session.deliver({ body: { ...next, rows: {} }, etag: 'W/"conflict"', date: new Date(laterObservation).toUTCString() });
    expectRejected(session, previous);
    expect(quoteFreshnessAt(session.client).now).toEqual(new Date(observedAt));
    await session.deliver({ body: next });
    expect(session.data()).toEqual(next);
    expect(session.requests.map(request => request.etag)).toEqual([null, 'W/"old"', null]);
  });

  it.each(['晚行在前', '早行在前'] as const)('反例 5 MSW 两路同毫秒比较微秒（%s）', async order => {
    const early = '2041-05-06T18:04:05.123455Z';
    const late = equalTimes[0];
    const rows = [row(early), row(late, secondRowCode)];
    const returned = order === '晚行在前' ? [...rows].reverse() : rows;
    const original = TERMINAL_ROWS.splice(0, TERMINAL_ROWS.length, ...returned);
    try {
      const terminal = await apiGet<{ data_as_of: string; rows: TerminalRow[] }>('/terminal', { scope: 'all' });
      const today = await apiGet<{ data_as_of: string; focus: { items: TerminalRow[] } }>('/today');
      expect(terminal.rows.map(item => item.data_as_of)).toEqual(returned.map(item => item.data_as_of));
      expect(today.focus.items.map(item => item.data_as_of)).toEqual(returned.map(item => item.data_as_of));
      expect(terminal.data_as_of).toBe(early);
      expect(today.data_as_of).toBe(early);
    } finally {
      TERMINAL_ROWS.splice(0, TERMINAL_ROWS.length, ...original);
    }
  });

  describe.each(['quotes', 'terminal', 'today'] as const)('/%s 接收窗', endpoint => {
    const clockCases = [
      ['浏览器落后 4 分 59 秒', '2041-05-06T18:10:59Z', true],
      ['等于 +5 分钟 Z', '2041-05-06T18:11:00Z', true],
      ['等于 +5 分钟 +08:00 且亚毫秒全零', '2041-05-07T02:11:00.000000+08:00', true],
      ['晚于上界 1ms +08:00', '2041-05-07T02:11:00.001+08:00', false],
      ['浏览器落后 5 分 0 秒 +1ms Z', '2041-05-06T18:11:00.001Z', false],
      ['上界毫秒但亚毫秒非零', '2041-05-06T18:11:00.000001Z', false],
    ] as const;

    it.each(clockCases)('反例 6 %s', async (_label, at, accepts) => {
      const body = (time: string) => endpoint === 'quotes'
        ? { items: [quote(arrayCode, time)] } : snapshot(endpoint, [row(time)], time);
      const session = await open(endpoint, { body: body(oldAt), etag: 'W/"old"' });
      expect(session.state()?.status).toBe('success');
      const previous = session.data();
      advanceQuoteObservation(session.client, observedAt);
      await session.deliver({ body: body(at), etag: 'W/"boundary"', date: new Date(at).toUTCString() });
      if (accepts) {
        expect(session.state()?.status).toBe('success');
        expect(session.data()).toEqual(endpoint === 'quotes' ? quote(arrayCode, at) : body(at));
      } else {
        expectRejected(session, previous);
        expect(quoteFreshnessAt(session.client).now).toEqual(new Date(observedAt));
      }
      await session.deliver({ body: body(newAt) });
      expect(session.requests.map(request => request.etag)).toEqual([null, 'W/"old"', accepts ? 'W/"boundary"' : null]);
    });
  });
});
