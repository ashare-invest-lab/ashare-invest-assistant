import { aggregateFixtureAsOf } from '../test/aggregateFixtureAsOf';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { mk, useQuote } from '../api/marketQueries';
import { qk, useTerminal, useToday } from '../api/queries';
import type { Gap, QuoteItem, TerminalQuote, TerminalResponse, TerminalRow, TodayResponse } from '../api/types';
import { terminalQuoteDisplay } from '../features/terminal/terminalQuoteDisplay';
import { server } from '../mocks/server';
import { createStreamConsumer } from './streamEvents';

const code = '999991.SH';
const t = '2026-11-02T15:00:00+08:00';
const utc = '2026-11-02T07:00:00Z';
const earlier = '2026-11-02T14:59:59+08:00';
const newer = '2026-11-02T15:00:01+08:00';
const sessionTime = '2026-11-02T17:20:00+08:00';
const tag = 'W/"r5-fictional-quotes"';
const values = { price: '10.10', change_pct: '-0.10', amount: '200.00', t };
const sameValue = { price: '10.1', change_pct: '-0.1', amount: '200', t };
const pending: Gap[] = [{ key: 'quotes.close_pending', reason: 'not_yet_published', message: '虚构盘后报价，待日线终值' }];
const quoteKey = mk.quote(code);
const terminalKey = qk.terminal('all');

type EvidencedItem = QuoteItem & Pick<TerminalQuote, 'formal_close_at' | 'closing_snapshot_at'>;

function individual(quote: TerminalQuote = { ...values, closing_snapshot_at: t, formal_close_at: t }): EvidencedItem {
  return { security_code: code, name: '虚构证券甲', data_status: 'stale', volume: '600', gaps: pending, data_as_of: earlier, ...quote };
}

function row(quote: TerminalQuote = values, data_as_of = earlier): TerminalRow {
  return {
    security_code: code, name: '虚构证券甲', quote, data_as_of, data_status: 'stale',
    security_type: 'stock', in_watchlist: true, focus: true, holding: null,
    suggestion: null, active_reason_count: 0, max_risk_level: null,
  };
}

function terminal(rows: TerminalRow[]): TerminalResponse {
  return {
    account_id: 'synthetic-r5', server_time: sessionTime, trade_date: '2026-11-02',
    session: 'closed', stale_threshold_s: 30, account: null, rows, truncated: false, unread_notifications: 0,
  };
}

function today(items: TerminalRow[]) {
  return {
    account_id: 'synthetic-r5', server_time: sessionTime, trade_date: '2026-11-02',
    session: 'closed' as const, stale_threshold_s: 30, focus: { items, more: false },
  };
}

function stream(client: QueryClient) {
  const consume = createStreamConsumer(client);
  let id = 0;
  return (patch: Partial<typeof sameValue> = {}, itemCode = code) => {
    const item = { ...sameValue, security_code: itemCode, name: '虚构证券新名', ...patch };
    consume({ id: String(++id), event: 'quote', data: JSON.stringify({ items: [item], data_as_of: item.t }) });
  };
}

function conditional(path: string, body: TerminalResponse | ReturnType<typeof today> | { items: QuoteItem[] }) {
  const response = 'rows' in body ? { ...body, ...aggregateFixtureAsOf(body.rows) }
    : 'focus' in body ? { ...body, ...aggregateFixtureAsOf(body.focus.items) } : body;
  const requests: { validator: string | null; status: number }[] = [];
  server.use(http.get('/api/v1/' + path, ({ request }) => {
    const validator = request.headers.get('if-none-match');
    const status = validator === tag ? 304 : 200;
    requests.push({ validator, status });
    return status === 304
      ? new HttpResponse(null, { status, headers: { ETag: tag } })
      : HttpResponse.json(response, { headers: { ETag: tag } });
  }));
  return () => expect(requests).toEqual([{ validator: null, status: 200 }, { validator: tag, status: 304 }]);
}

function wrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date(sessionTime));
});

describe('r5 SSE 个股分支与聚合 sameQuote', () => {
  it('同 t 原串、价幅额等值时保留证据和原串，仅重写个股名称及截至', () => {
    const client = new QueryClient();
    const original = individual();
    const aggregate = row({ ...values, closing_snapshot_at: t, formal_close_at: t });
    client.setQueryData(quoteKey, original);
    client.setQueryData(terminalKey, terminal([aggregate]));
    client.setQueryData(qk.today, today([aggregate]));
    stream(client)();
    expect(client.getQueryData(quoteKey)).toEqual({ ...original, name: '虚构证券新名', data_as_of: t });
    const terminalRow = client.getQueryData<TerminalResponse>(terminalKey)!.rows[0];
    const todayRow = client.getQueryData<TodayResponse>(qk.today)!.focus.items[0];
    for (const updated of [terminalRow, todayRow]) {
      expect(updated.quote).toBe(aggregate.quote);
      expect(updated.data_as_of).toBe(t);
    }
  });

  it('Z 与 +08:00 同瞬时且价幅额等值时，个股和两聚合保留原报价组及两种收盘证据', () => {
    const client = new QueryClient();
    const quote = { ...values, closing_snapshot_at: t, formal_close_at: t };
    const original = individual(quote);
    const aggregate = row(quote, t);
    client.setQueryData(quoteKey, original);
    client.setQueryData(terminalKey, terminal([aggregate]));
    client.setQueryData(qk.today, today([aggregate]));

    stream(client)({ t: utc });

    const result = client.getQueryData<EvidencedItem>(quoteKey)!;
    expect(result).toEqual({ ...original, name: '虚构证券新名', data_as_of: t });
    expect(result.gaps).toBe(original.gaps);
    const terminalRow = client.getQueryData<TerminalResponse>(terminalKey)!.rows[0];
    const todayRow = client.getQueryData<TodayResponse>(qk.today)!.focus.items[0];
    for (const updated of [terminalRow, todayRow]) {
      expect(updated.quote).toBe(quote);
      expect(updated.data_as_of).toBe(t);
    }
  });

  it.each([
    ['价格', { price: '10.11' }],
    ['涨跌幅', { change_pct: '0.1' }],
    ['成交额', { amount: '200.01' }],
    ['时点', { t: newer }],
  ] as const)('只变%s时两个证据键均删除，volume 留存，仅旧待终值缺口被清（F4）', (_label, patch) => {
    const client = new QueryClient();
    const original = individual();
    client.setQueryData(quoteKey, original);
    stream(client)(patch);
    expect(client.getQueryData(quoteKey)).toEqual({
      ...individual({ ...sameValue, ...patch }), gaps: [], name: '虚构证券新名', data_as_of: 't' in patch ? patch.t : t,
    });
    const result = client.getQueryData<EvidencedItem>(quoteKey)!;
    expect(Object.hasOwn(result, 'closing_snapshot_at')).toBe(false);
    expect(Object.hasOwn(result, 'formal_close_at')).toBe(false);
  });

  it.each([
    ['等值但拒配的科学计数串', { price: '1.01e1' }],
    ['入帧守卫原先接受的 1e0', { price: '1e0' }],
  ] as const)('%s：F4 起整项丢弃，缓存原样不变', (_label, patch) => {
    const client = new QueryClient();
    const original = individual();
    client.setQueryData(quoteKey, original);
    stream(client)(patch);
    expect(client.getQueryData(quoteKey)).toBe(original);
  });

  it('未开缓存、个股 null、空聚合和未命中行均不建新项', () => {
    const client = new QueryClient();
    client.setQueryData(quoteKey, null);
    client.setQueryData(terminalKey, terminal([]));
    client.setQueryData(qk.today, today([row()]));
    const send = stream(client);
    send();
    send({}, '999992.SH');
    expect(client.getQueryData(quoteKey)).toBeNull();
    expect(client.getQueryState(mk.quote('999992.SH'))).toBeUndefined();
    expect(client.getQueryData(terminalKey)).toEqual(terminal([]));
    expect(client.getQueryData(qk.today)).toEqual(today([{ ...row(), data_as_of: t }]));
    client.clear();
    send();
    expect(client.getQueryCache().getAll()).toHaveLength(0);
  });

  it.each([earlier, '2026-11-02T15:00:01', '2026-11-31T15:00:01+08:00', '畸形时点'])(
    '忽略乱序或畸形 t %s', (badTime) => {
      const client = new QueryClient();
      const original = individual();
      client.setQueryData(quoteKey, original);
      stream(client)({ price: '11.00', t: badTime });
      expect(client.getQueryData(quoteKey)).toBe(original);
    },
  );
});

describe.each(['terminal', 'today'] as const)('r5 %s 条件 304 整组仲裁', (path) => {
  it.each([
    { cache: false, http: false, price: '10.1', replace: false, offset: t },
    { cache: true, http: false, price: '10.1', replace: false, offset: t },
    { cache: true, http: true, price: '10.1', replace: false, offset: t },
    { cache: false, http: true, price: '10.1', replace: true, offset: t },
    { cache: false, http: false, price: '10.11', replace: false, offset: t },
    { cache: true, http: false, price: '10.11', replace: false, offset: t },
    { cache: false, http: true, price: '10.11', replace: false, offset: t },
    { cache: true, http: true, price: '10.11', replace: false, offset: t },
    { cache: false, http: true, price: '10.1', replace: true, offset: utc },
  ])('缓存证 $cache / HTTP 证 $http / 缓存价 $price / 缓存 t $offset → 换组 $replace',
  async ({ cache, http: hasHttpEvidence, price, replace, offset }) => {
    const client = new QueryClient();
    const key = path === 'terminal' ? terminalKey : qk.today;
    const httpQuote = { ...values, ...(hasHttpEvidence ? { formal_close_at: t } : {}) };
    const initial = row(httpQuote);
    const checkRequests = conditional(path, path === 'terminal' ? terminal([initial]) : today([initial]));
    const hook = path === 'terminal' ? useTerminal : useToday;
    const view = renderHook(() => hook('all'), { wrapper: wrapper(client) });
    await waitFor(() => expect(view.result.current.isSuccess).toBe(true));
    const cached = row({ ...sameValue, price, t: offset, ...(cache ? { closing_snapshot_at: offset } : {}) }, offset);
    client.setQueryData(key, path === 'terminal' ? terminal([cached]) : today([cached]));
    await act(async () => { await view.result.current.refetch({ throwOnError: true }); });
    checkRequests();
    const got = path === 'terminal' ? client.getQueryData<TerminalResponse>(key)!.rows[0]
      : client.getQueryData<TodayResponse>(key)!.focus.items[0];
    const winner = replace ? initial : cached;
    expect(got.quote).toEqual(winner.quote);
    expect(got.data_as_of).toBe(winner.data_as_of);
    const display = terminalQuoteDisplay(got, { now: sessionTime, session: 'closed', tradeDate: '2026-11-02' });
    expect(display.pendingClose).toBe(!replace && cache);
    expect(display.closeTag).toBe(replace ? '收盘价·11-02' : null);
  });

  it('同值异写 SSE 先保留持证组，随后真实 304 不回滚新的行截至', async () => {
    const client = new QueryClient();
    const initial = row({ ...values, closing_snapshot_at: t });
    const key = path === 'terminal' ? terminalKey : qk.today;
    const checkRequests = conditional(path, path === 'terminal' ? terminal([initial]) : today([initial]));
    const hook = path === 'terminal' ? useTerminal : useToday;
    const view = renderHook(() => hook('all'), { wrapper: wrapper(client) });
    await waitFor(() => expect(view.result.current.isSuccess).toBe(true));
    const getRow = () => path === 'terminal' ? client.getQueryData<TerminalResponse>(key)!.rows[0]
      : client.getQueryData<TodayResponse>(key)!.focus.items[0];
    act(() => stream(client)());
    expect(getRow()).toMatchObject({ quote: initial.quote!, data_as_of: t });
    await act(async () => { await view.result.current.refetch({ throwOnError: true }); });
    checkRequests();
    expect(getRow()).toMatchObject({ quote: initial.quote!, data_as_of: t });
  });
});

describe('r5 个股条件 304', () => {
  const title = '同值异写 缓存证 $cache / HTTP 证 $http → 换组 $replace';
  const checkConditionalQuote = async ({ cache, http: evidence, replace }: { cache: boolean; http: boolean; replace: boolean }) => {
    const client = new QueryClient();
    const initial = individual({ ...values, ...(evidence ? { formal_close_at: t } : {}) });
    const checkRequests = conditional('quotes', { items: [initial] });
    const view = renderHook(() => useQuote(code), { wrapper: wrapper(client) });
    await waitFor(() => expect(view.result.current.isSuccess).toBe(true));
    const cached = individual({ ...sameValue, ...(cache ? { closing_snapshot_at: t } : {}) });
    client.setQueryData(quoteKey, cached);
    act(() => stream(client)());
    const afterSse = { ...cached, name: '虚构证券新名', data_as_of: t };
    expect(client.getQueryData(quoteKey)).toEqual(afterSse);
    await act(async () => { await view.result.current.refetch({ throwOnError: true }); });
    checkRequests();
    if (replace) expect(client.getQueryData(quoteKey)).toEqual(initial);
    else expect(client.getQueryData(quoteKey)).toStrictEqual(afterSse);
  };

  it.each([
    { cache: true, http: false, replace: false },
    { cache: true, http: true, replace: false },
    { cache: false, http: false, replace: false },
  ])(title, checkConditionalQuote);
  it.each([
    { cache: false, http: true, replace: true },
  ])(title, checkConditionalQuote);

  it('同 t 真变价已实际清证，迟到 304 不得恢复旧价及收盘证据', async () => {
    const client = new QueryClient();
    const initial = individual();
    const checkRequests = conditional('quotes', { items: [initial] });
    const view = renderHook(() => useQuote(code), { wrapper: wrapper(client) });
    await waitFor(() => expect(view.result.current.isSuccess).toBe(true));
    act(() => stream(client)({ price: '10.11' }));
    const expected = { ...individual({ ...sameValue, price: '10.11' }), gaps: [], name: '虚构证券新名', data_as_of: t };
    expect.soft(client.getQueryData(quoteKey)).toEqual(expected);
    await act(async () => { await view.result.current.refetch({ throwOnError: true }); });
    checkRequests();
    expect(client.getQueryData(quoteKey)).toStrictEqual(expected);
  });
});
