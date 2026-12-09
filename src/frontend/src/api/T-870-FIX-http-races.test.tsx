import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { PropsWithChildren } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { confirmSessionUser } from '../app/queryClient';
import { createStreamConsumer } from '../app/streamEvents';
import { mk, useQuote } from './marketQueries';
import { qk, useTerminal, useToday } from './queries';
import type { StreamEventMap } from './streamTypes';
import type { CachedTerminalResponse, CachedTodayResponse, Gap, QuoteItem, SuggestionSummary } from './types';

const security = { security_code: '999991.SH', name: '虚构证券' };
const day = '2026-11-02';
const priorTime = `${day}T14:59:59+08:00`;
const timedQuote = { price: '10.00', change_pct: '1.20', amount: '200', t: priorTime };
const emptyQuote: QuoteItem = {
  ...security, price: null, change_pct: null, amount: null, volume: null, t: null, data_as_of: null,
  data_status: 'unavailable', gaps: [{ key: 'quotes', reason: 'not_yet_published', message: '虚构空态' }],
};
const oldStock: QuoteItem = {
  ...security, ...timedQuote, volume: '600', data_as_of: priorTime, data_status: 'stale', gaps: [],
};

let client: QueryClient;
beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  const owner = '00000000-0000-4000-8000-000000000001';
  client.setQueryData(qk.me, { id: owner });
  confirmSessionUser(client, owner);
});
afterEach(() => {
  client.clear();
  vi.unstubAllGlobals();
});

const wrapper = ({ children }: PropsWithChildren) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
function pushQuote(item: StreamEventMap['quote']['items'][number]) {
  const { t } = item;
  vi.setSystemTime(new Date(t));
  const consume = createStreamConsumer(client);
  act(() => {
    expect(consume({ id: '1', event: 'quote', data: JSON.stringify({ data_as_of: t, items: [item] }) })).toBe(true);
  });
}

function pushEmpty(t: string) {
  pushQuote({ ...security, ...timedQuote, price: null, t });
}

function serveDelayed(path: string, baseline: unknown, status: 200 | 304, nextEntity: unknown) {
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  const fetchQuote = vi.fn(async (url: string, init: RequestInit) => {
    expect(new URL(url).pathname).toBe('/api/v1/' + path);
    if (fetchQuote.mock.calls.length === 1) return Response.json(baseline, { headers: { ETag: '"initial-870"' } });
    expect(new Headers(init.headers).get('If-None-Match')).toBe('"initial-870"');
    await pending;
    return status === 304 ? new Response(null, { status }) : Response.json(nextEntity);
  });
  vi.stubGlobal('fetch', fetchQuote);
  return { fetchQuote, release };
}

type AggregatePath = 'terminal' | 'today';
const aggregateKey = (path: AggregatePath) => path === 'terminal' ? qk.terminal('all') : qk.today;
function readAggregateRow(path: AggregatePath) {
  const snapshot = client.getQueryData<CachedTerminalResponse | CachedTodayResponse>(aggregateKey(path));
  return snapshot && ('rows' in snapshot ? snapshot.rows[0] : snapshot.focus.items[0]);
}

function aggregate(
  path: AggregatePath, tradeDate = day, t = priorTime,
  { price = timedQuote.price, formal = false, closingSnapshot = false, gap, suggestion = null }: {
    price?: string; formal?: boolean; closingSnapshot?: boolean; gap?: Gap;
    suggestion?: Pick<SuggestionSummary, 'id' | 'created_at'> | null;
  } = {},
) {
  const quote = { ...timedQuote, price, t, ...(formal && { formal_close_at: t }), ...(closingSnapshot && { closing_snapshot_at: t }) };
  const row = { ...security, quote: gap ? null : quote, suggestion, data_status: gap ? 'unavailable' : 'stale', data_as_of: gap ? null : t };
  const shell = {
    trade_date: tradeDate, server_time: formal ? `${tradeDate}T17:15:00+08:00` : t,
    account_id: null, session: formal || closingSnapshot ? 'closed' : 'afternoon', stale_threshold_s: 30, gaps: gap ? [gap] : [],
  };
  return path === 'terminal' ? { ...shell, rows: [row] } : { ...shell, focus: { items: [row], more: false } };
}

const boundaries = [
  ['北京午夜', `${day}T23:59:50+08:00`, '2026-11-03T00:00:10+08:00'],
  ['北京开盘', '2026-11-03T09:29:50+08:00', '2026-11-03T01:30:10Z'],
] as const;

for (const path of ['terminal', 'today'] as const) {
  const key = aggregateKey(path);
  const useSnapshot: () => ReturnType<typeof useTerminal> | ReturnType<typeof useToday> =
    path === 'terminal' ? () => useTerminal('all') : useToday;
  const cachedSnapshot = () => client.getQueryData<CachedTerminalResponse | CachedTodayResponse>(key);
  const cachedRow = () => readAggregateRow(path);

  for (const status of [200, 304] as const) {
    // 会让它失败的错误实现：按旧 HTTP 外壳的交易日无条件销毁异日候选。
    it.each(boundaries)(`B2 /${path} 在%s接收空价后保留遮蔽，旧日 HTTP ${status}`, async (_label, before, t) => {
      vi.setSystemTime(new Date(before));
      const shell = aggregate(path);
      const net = serveDelayed(path, shell, status, shell);
      const { result } = renderHook(useSnapshot, { wrapper });
      await waitFor(() => expect(cachedRow()?.quote?.price).toBe(timedQuote.price));
      try {
        let refresh!: ReturnType<typeof result.current.refetch>;
        act(() => { refresh = result.current.refetch(); });
        await waitFor(() => expect(net.fetchQuote).toHaveBeenCalledTimes(2));
        pushEmpty(t);
        expect(cachedRow()).toMatchObject({ quote: { price: null, t }, data_status: 'stale', data_as_of: t });
        await act(async () => {
          net.release();
          expect((await refresh).isSuccess).toBe(true);
        });
        expect(cachedSnapshot()?.trade_date).toBe(day);
        expect(cachedRow()).toMatchObject({ quote: { price: null, t }, data_status: 'stale', data_as_of: t });
        // 旧外壳提交后，同账户的新交易日仍可采用匹配北京日的空价候选。
        const olderOnNewDay = new Date(Date.parse(t) - 1000).toISOString();
        net.fetchQuote.mockResolvedValueOnce(Response.json(aggregate(path, '2026-11-03', olderOnNewDay)));
        await act(async () => {
          expect((await result.current.refetch()).isSuccess).toBe(true);
        });
        expect(cachedSnapshot()?.trade_date).toBe('2026-11-03');
        expect(cachedRow()).toMatchObject({ quote: { price: null, t }, data_as_of: t });
      } finally {
        net.release();
      }
    });

    it.each([
      { when: '离页前', fault: '最后观察者离开即丢掉全部候选' },
      { when: '离页后', fault: '非活跃 Query 的已采纳空价无处登记' },
    ] as const)(`B2-a /${path} $when 收到空价，旧日 HTTP ${status} 后仍保留（错误实现：$fault）`, async ({ when }) => {
      const t = '2026-11-02T16:00:10Z'; // 北京时间次日 00:00:10
      const shell = aggregate(path);
      const net = serveDelayed(path, shell, status, shell);
      const first = renderHook(useSnapshot, { wrapper });
      const findQuery = () => client.getQueryCache().find({ queryKey: key, exact: true });
      try {
        await waitFor(() => expect(cachedRow()?.quote).toEqual(timedQuote));
        const query = findQuery()!;
        expect(query.getObserversCount()).toBe(1);
        if (when === '离页前') pushEmpty(t);
        first.unmount();
        expect(findQuery()).toBe(query);
        expect(query.getObserversCount()).toBe(0);
        if (when === '离页后') pushEmpty(t);
        expect(findQuery()).toBe(query);
        expect(query.getObserversCount()).toBe(0);
        const expected = { quote: { ...timedQuote, price: null, t }, data_as_of: t, data_status: 'stale' };
        expect(cachedRow()).toMatchObject(expected);

        const view = renderHook(useSnapshot, { wrapper });
        expect(findQuery()).toBe(query);
        let refresh!: ReturnType<typeof view.result.current.refetch>;
        act(() => { refresh = view.result.current.refetch({ cancelRefetch: false }); });
        await waitFor(() => expect(net.fetchQuote).toHaveBeenCalledTimes(2));
        await act(async () => {
          net.release();
          expect((await refresh).isSuccess).toBe(true);
        });
        expect(query.state.fetchStatus).toBe('idle');
        expect(cachedSnapshot()?.trade_date).toBe(day);
        expect(cachedRow()).toMatchObject(expected);
        expect(cachedRow()?.quote).not.toHaveProperty('formal_close_at');
        expect(cachedRow()?.quote).not.toHaveProperty('closing_snapshot_at');

        // 会让恢复断言失败的错误实现：一律拒绝 HTTP，包括更新的次日实价。
        const newTime = '2026-11-03T09:30:10+08:00';
        net.fetchQuote.mockResolvedValueOnce(Response.json(aggregate(path, '2026-11-03', newTime, { price: '12.34' })));
        await act(async () => { expect((await view.result.current.refetch()).isSuccess).toBe(true); });
        expect(cachedSnapshot()?.trade_date).toBe('2026-11-03');
        expect(cachedRow()).toMatchObject({ quote: { price: '12.34', t: newTime }, data_as_of: newTime });
        expect(cachedRow()?.quote).not.toHaveProperty('formal_close_at');
      } finally {
        net.release();
      }
    });

    // 会让它失败的错误实现：符合旧日外壳的正式终值整组优先，覆盖已展示的次日空价。
    it(`B2-b /${path} 常驻，旧日正式终值 HTTP ${status} 后仍保留空价`, async () => {
      const t = '2026-11-02T16:00:10Z';
      const oldFinal = aggregate(path, day, `${day}T15:00:00+08:00`, { formal: true });
      // 200 引入首次终值。304 复用确实带收盘证据的条件实体。
      const net = serveDelayed(path, status === 200 ? aggregate(path) : oldFinal, status, oldFinal);
      const { result } = renderHook(useSnapshot, { wrapper });
      try {
        await waitFor(() => expect(cachedRow()?.quote?.price).toBe(timedQuote.price));
        if (status === 304) expect(cachedRow()?.quote).toHaveProperty('formal_close_at', `${day}T15:00:00+08:00`);
        let refresh!: ReturnType<typeof result.current.refetch>;
        act(() => { refresh = result.current.refetch(); });
        await waitFor(() => expect(net.fetchQuote).toHaveBeenCalledTimes(2));
        pushEmpty(t);
        const expected = { quote: { ...timedQuote, price: null, t }, data_as_of: t, data_status: 'stale' };
        expect(cachedRow()).toMatchObject(expected);
        await act(async () => {
          net.release();
          expect((await refresh).isSuccess).toBe(true);
        });
        expect(client.getQueryState(key)?.fetchStatus).toBe('idle');
        expect(cachedSnapshot()?.trade_date).toBe(day);
        expect(cachedRow()).toMatchObject(expected);
        expect(cachedRow()?.quote).not.toHaveProperty('formal_close_at');
        expect(cachedRow()?.quote).not.toHaveProperty('closing_snapshot_at');

        // 会让恢复断言失败的错误实现：连新交易日正式终值也被旧壳空价遮住。
        const newTime = '2026-11-03T15:00:00+08:00';
        net.fetchQuote.mockResolvedValueOnce(Response.json(aggregate(path, '2026-11-03', newTime, { price: '12.34', formal: true })));
        await act(async () => { expect((await result.current.refetch()).isSuccess).toBe(true); });
        expect(cachedSnapshot()?.trade_date).toBe('2026-11-03');
        expect(cachedRow()).toMatchObject({ quote: { price: '12.34', t: newTime, formal_close_at: newTime }, data_as_of: newTime });
      } finally {
        net.release();
      }
    });
  }

  // 会让它失败的错误实现：无条件延续次日空价，忽略 200 明确撤下的报价及对应缺口。
  it.each(['data_licence_unavailable', 'not_yet_published'] as const)(`B2-b /${path} 的 HTTP 授权空态仍可提交（%s）`, async reason => {
    const t = '2026-11-02T16:00:10Z';
    const gap = { key: 'quotes', reason, message: '虚构缺口' };
    const net = serveDelayed(path, aggregate(path), 200, aggregate(path, day, priorTime, { gap }));
    const { result } = renderHook(useSnapshot, { wrapper });
    try {
      await waitFor(() => expect(cachedRow()?.quote).toEqual(timedQuote));
      pushEmpty(t);
      expect(cachedRow()).toMatchObject({ quote: { price: null, t }, data_as_of: t });
      await act(async () => {
        net.release();
        expect((await result.current.refetch()).isSuccess).toBe(true);
      });
      expect(cachedSnapshot()).toMatchObject({ trade_date: day, gaps: [gap] });
      expect(cachedRow()).toMatchObject({ quote: null, data_as_of: null, data_status: 'unavailable' });
    } finally {
      net.release();
    }
  });
}

// 会让它失败的错误实现：因 Query 仍保留空价候选，离页时也保留在途建议详情读取。
it('B2-a 保留空价的 Query 离页时仍取消建议详情读取', async () => {
  const key = qk.terminal('all');
  const t = '2026-11-02T16:00:10Z';
  const suggestion = { id: '00000000-0000-4000-8000-000000000002', created_at: priorTime };
  const baseline = aggregate('terminal', day, priorTime, { suggestion });
  let finishDetail!: (response: Response) => void;
  const pendingDetail = new Promise<Response>(resolve => { finishDetail = resolve; });
  let detailSignal: AbortSignal | undefined;
  const fetchQuote = vi.fn(async (url: string, init: RequestInit) => {
    const path = new URL(url).pathname;
    if (path === '/api/v1/terminal') return Response.json(baseline);
    expect(path).toBe('/api/v1/suggestions/' + suggestion.id);
    detailSignal = init.signal ?? undefined;
    return pendingDetail;
  });
  vi.stubGlobal('fetch', fetchQuote);
  const view = renderHook(() => useTerminal('all'), { wrapper });
  try {
    await waitFor(() => expect(readAggregateRow('terminal')?.suggestion).toMatchObject(suggestion));
    pushEmpty(t);
    await waitFor(() => expect(detailSignal?.aborted).toBe(false));
    view.unmount();
    expect(client.getQueryCache().find({ queryKey: key, exact: true })?.getObserversCount()).toBe(0);
    expect(detailSignal?.aborted).toBe(true);
    await act(async () => { finishDetail(Response.json({ ...suggestion, ...security, data_as_of: t })); });
    expect(readAggregateRow('terminal')).toMatchObject({ quote: { price: null, t }, data_as_of: priorTime });
    expect(client.getQueriesData({ queryKey: qk.suggestion(suggestion.id) }).every(([, data]) => data === undefined)).toBe(true);
  } finally {
    finishDetail(Response.json({ ...suggestion, ...security, data_as_of: t }));
  }
});

it.each([
  { order: '请求前', status: 200, fault: '只保护请求期间采纳的 SSE 空价' },
  { order: '请求中', status: 200, fault: '忽略请求期间 SSE，直接提交旧 HTTP' },
  { order: '请求前', status: 304, fault: '用复验的空实体擦掉已展示的 SSE 时点' },
  { order: '请求中', status: 304, fault: '用复验的空实体擦掉请求中采纳的 SSE 时点' },
] as const)('B3 $order 到达的空价在 HTTP $status 后仍保留（错误实现：$fault）', async ({ order, status }) => {
  const t = `${day}T15:00:20+08:00`;
  vi.setSystemTime(new Date(t));
  const net = serveDelayed('quotes', { items: [emptyQuote] }, status, { items: [oldStock] });
  const { result } = renderHook(() => useQuote(security.security_code), { wrapper });
  await waitFor(() => expect(result.current.data).toEqual(emptyQuote));
  try {
    if (order === '请求前') pushEmpty(t);
    let refresh!: ReturnType<typeof result.current.refetch>;
    act(() => { refresh = result.current.refetch(); });
    await waitFor(() => expect(net.fetchQuote).toHaveBeenCalledTimes(2));
    if (order === '请求中') pushEmpty(t);
    const key = mk.quote(security.security_code);
    const expected = { price: null, t, data_as_of: t, data_status: 'unavailable', gaps: emptyQuote.gaps };
    expect(client.getQueryData(key)).toMatchObject(expected);
    await act(async () => {
      net.release();
      expect((await refresh).isSuccess).toBe(true);
    });
    expect(client.getQueryData(key)).toMatchObject(expected);
  } finally {
    net.release();
  }
});

// 会让它失败的错误实现：对请求前或请求中已采纳的空价，直接提交带旧价的 304 实体。
it.each(['请求前', '请求中'] as const)('B3 %s收到空价，迟到 304 不恢复具有旧价的实体', async order => {
  const t = `${day}T15:00:20+08:00`;
  const key = mk.quote(security.security_code);
  const net = serveDelayed('quotes', { items: [oldStock] }, 304, undefined);
  const { result } = renderHook(() => useQuote(security.security_code), { wrapper });
  try {
    await waitFor(() => expect(client.getQueryData(key)).toEqual(oldStock));
    if (order === '请求前') pushEmpty(t);
    let refresh!: ReturnType<typeof result.current.refetch>;
    act(() => { refresh = result.current.refetch(); });
    await waitFor(() => expect(net.fetchQuote).toHaveBeenCalledTimes(2));
    if (order === '请求中') pushEmpty(t);
    const expected = { price: null, t, data_as_of: t, change_pct: timedQuote.change_pct, amount: timedQuote.amount };
    expect(client.getQueryData(key)).toMatchObject(expected);
    await act(async () => {
      net.release();
      expect((await refresh).isSuccess).toBe(true);
    });
    expect(client.getQueryState(key)?.fetchStatus).toBe('idle');
    expect(client.getQueryData(key)).toMatchObject(expected);
  } finally {
    net.release();
  }
});

// 会让它失败的错误实现：已采纳空价无条件压过同刻或更晚的合法 HTTP 200。
it.each([
  { label: '同刻', t: priorTime },
  { label: '较新带证', t: `${day}T15:15:00+08:00`, closing_snapshot_at: `${day}T15:15:00+08:00` },
])('B3 空价先到，$label HTTP 200 仍能更新个股缓存', async ({ label, t, closing_snapshot_at }) => {
  const emptyTime = label === '同刻' ? t : `${day}T15:00:20+08:00`;
  const incoming = { ...oldStock, t, data_as_of: t, closing_snapshot_at };
  const net = serveDelayed('quotes', { items: [emptyQuote] }, 200, { items: [incoming] });
  const { result } = renderHook(() => useQuote(security.security_code), { wrapper });
  await waitFor(() => expect(result.current.data).toEqual(emptyQuote));
  try {
    pushEmpty(emptyTime);
    await act(async () => {
      net.release();
      expect((await result.current.refetch()).isSuccess).toBe(true);
    });
    const cached = client.getQueryData(mk.quote(security.security_code));
    expect(cached).toMatchObject({ price: incoming.price, t, data_as_of: t });
    if (closing_snapshot_at) expect(cached).toHaveProperty('closing_snapshot_at', closing_snapshot_at);
    else expect(cached).not.toHaveProperty('closing_snapshot_at');
  } finally {
    net.release();
  }
});

for (const path of ['terminal', 'today', 'quotes'] as const) {
  const key = path === 'quotes' ? mk.quote(security.security_code) : aggregateKey(path);
  const useSnapshot: () => ReturnType<typeof useQuote> | ReturnType<typeof useTerminal> | ReturnType<typeof useToday> =
    path === 'quotes' ? () => useQuote(security.security_code) : path === 'terminal' ? () => useTerminal('all') : useToday;
  const cachedRow = () => path === 'quotes' ? client.getQueryData<QuoteItem>(key) : readAggregateRow(path);
  const cachedQuote = () => {
    const row = cachedRow();
    return row && ('quote' in row ? row.quote : row);
  };

  // 会让它失败的错误实现：同瞬时的迟到 HTTP 将旧带证报价整组盖回，恢复已清字段及收盘证据。
  it.each([
    { status: 200, label: '清幅', field: 'change_pct' },
    { status: 304, label: '清幅', field: 'change_pct' },
    { status: 200, label: '清额', field: 'amount' },
    { status: 304, label: '清额', field: 'amount' },
  ] as const)(`B4 /${path} $label 后，迟到 HTTP $status 不恢复已清字段和收盘证据`, async ({ status, field }) => {
    const t = `${day}T15:15:00+08:00`;
    const utc = '2026-11-02T07:15:00Z';
    const pending: Gap = { key: 'quotes.close_pending', reason: 'not_yet_published', message: '虚构终值缺口' };
    const remaining: Gap[] = [
      { key: 'quotes.volume', reason: 'no_source', message: '虚构成交量缺口' },
      { key: 'quotes.latest', reason: 'upstream_error', message: '虚构快照缺口' },
    ];
    // 聚合使用有效的盘后快照。个股额外带旧证据键，验证清理两个键及待终值缺口。
    const stock = { ...oldStock, t, data_as_of: t, closing_snapshot_at: t, formal_close_at: t, gaps: [remaining[0], pending, remaining[1]] };
    const baseline = path === 'quotes' ? { items: [stock] } : aggregate(path, day, t, { closingSnapshot: true });
    const net = serveDelayed(path, baseline, status, baseline);
    const { result } = renderHook(useSnapshot, { wrapper });
    try {
      await waitFor(() => expect(cachedQuote()).toMatchObject({ ...timedQuote, t, closing_snapshot_at: t }));
      if (path === 'quotes') {
        expect(cachedQuote()).toHaveProperty('formal_close_at', t);
        expect(cachedRow()).toHaveProperty('gaps', stock.gaps);
      }
      let refresh!: ReturnType<typeof result.current.refetch>;
      act(() => { refresh = result.current.refetch(); });
      await waitFor(() => expect(net.fetchQuote).toHaveBeenCalledTimes(2));
      pushQuote({ ...security, ...timedQuote, [field]: null, t: utc });
      const expected = { ...timedQuote, [field]: null, t: utc };
      const expectCleared = () => {
        expect(cachedQuote()).toMatchObject(expected);
        expect(cachedQuote()).not.toHaveProperty('closing_snapshot_at');
        expect(cachedQuote()).not.toHaveProperty('formal_close_at');
        expect(cachedRow()?.data_as_of).toBe(utc);
        if (path === 'quotes') expect(cachedRow()).toHaveProperty('gaps', remaining);
      };
      expectCleared();
      await act(async () => {
        net.release();
        expect((await refresh).isSuccess).toBe(true);
      });
      expect(client.getQueryState(key)?.fetchStatus).toBe('idle');
      expectCleared();
    } finally {
      net.release();
    }
  });
}
