import { Fragment } from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { useLogin, useLogout } from '../api/accountQueries';
import { mk, useQuote } from '../api/marketQueries';
import type { QuoteItem } from '../api/types';
import { closeEvidenceCleared, stockClientKey } from '../lib/individualQuote';
import { server } from '../mocks/server';
import { clock, code, empty, frame, heartbeat, other, quote, serveQuotes, t, utc } from '../test/f5Quote';

const key = mk.quote(code);
const evidenced = { ...quote, formal_close_at: t };
const read = (client: QueryClient) => client.getQueryData<QuoteItem | null>(key);
const marked = (client: QueryClient, security = code) =>
  closeEvidenceCleared(client, client.getQueryCache().find({ queryKey: mk.quote(security), exact: true }));

async function open(client = new QueryClient({ defaultOptions: { queries: { retry: false } } }), security = code) {
  const view = renderHook(({ stock }) => useQuote(stock), {
    initialProps: { stock: security },
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  });
  await waitFor(() => expect(view.result.current.isSuccess).toBe(true));
  return { client, ...view };
}

async function refetch(client: QueryClient, beforeCommit?: (candidate: QuoteItem | null) => void) {
  const query = client.getQueryCache().find<QuoteItem | null>({ queryKey: key, exact: true })!;
  const options = query.options;
  const fetchQuote = options.queryFn;
  if (typeof fetchQuote !== 'function') throw new Error('缺少个股查询');
  if (beforeCommit) query.setOptions({ ...options, queryFn: async context => {
    const candidate = await fetchQuote(context);
    beforeCommit(candidate);
    return candidate;
  } });
  try {
    await act(() => client.refetchQueries({ queryKey: key, exact: true }, { throwOnError: true }));
  } finally { query.setOptions(options); }
}

beforeEach(() => vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(clock) }));

it.each([
  ['null 价', { price: null }, { price: null }, false],
  ['幅额显式 null', { change_pct: null, amount: null }, { change_pct: null, amount: null }, true],
  ['Z 与 +08:00 等值', { t: utc }, { t }, true],
  ['Z 与 +08:00 真异价', { t }, { t: utc, price: '11' }, false],
] as const)('F5 真实 304 整组择侧：%s', async (_label, httpPatch, cachedPatch, useHttp) => {
  const body = { ...quote, ...httpPatch };
  const incoming = { ...body, closing_snapshot_at: body.t };
  const wire = JSON.parse(JSON.stringify(incoming)) as QuoteItem;
  const cached = { ...quote, ...cachedPatch, name: '虚构缓存', volume: '800' };
  const api = serveQuotes([incoming]);
  const { client } = await open();
  expect(read(client)).toStrictEqual(wire);
  act(() => { client.setQueryData(key, cached); });
  await refetch(client);
  expect(api.requests).toEqual([{ validator: null, status: 200 }, { validator: '"f5-1"', status: 304 }]);
  expect(read(client)).toStrictEqual(useHttp ? wire : cached);
});

it.each([
  ['不可解析时点', { t: '无效' }],
  ['秒越界', { t: '2026-11-02T15:00:61+08:00' }],
  ['日期自动进位', { t: '2026-11-31T15:00:00+08:00' }],
  ['空价', { price: '' }],
  ['畸形异写', { price: '1e1' }],
  ['同字面畸形重放', { price: '1e1' }],
  ['幅额缺键', { change_pct: undefined, amount: undefined }],
] as const)('F5 畸形 HTTP 实体不得参与 304 仲裁：%s', async (label, patch) => {
  const api = serveQuotes([evidenced]);
  const { client } = await open();
  expect(read(client)).toStrictEqual(evidenced);
  const bad = { ...quote, ...patch };
  api.publish([{ ...bad, closing_snapshot_at: bad.t }]);
  const attempts = label === '同字面畸形重放' ? 2 : 1;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    await expect(refetch(client)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
    expect(read(client)).toStrictEqual(evidenced);
  }
  api.publish([quote]);
  await refetch(client);
  expect(read(client)).toStrictEqual(quote);
  expect(api.requests).toEqual([
    { validator: null, status: 200 }, { validator: '"f5-1"', status: 200 },
    ...Array.from({ length: attempts }, () => ({ validator: null, status: 200 })),
  ]);
});

it.each([200, 304])('F5 比较后、最终提交前同刻 SSE 与 %i 竞态', async status => {
  const api = serveQuotes([evidenced]);
  const { client } = await open();
  if (status === 200) api.publish([evidenced]);
  await refetch(client, () => {
    frame(client, { t: '2026-11-02T14:59:59.999+08:00' });
    expect(read(client)).toStrictEqual(evidenced);
    frame(client);
    expect(marked(client)).toBe(true);
  });
  expect(api.requests.at(-1)?.status).toBe(status);
  expect(read(client)).toStrictEqual(status === 200 ? evidenced : {
    ...quote, name: '虚构证券新名', price: '11.00', change_pct: '1.0', amount: '100',
  });
  expect(marked(client)).toBe(status === 304);
});

it('F5 仅改时区原串即清证，等值重放延续，304 采用单快照证后清标', async () => {
  const initial = { ...quote, closing_snapshot_at: t };
  serveQuotes([initial]);
  const { client } = await open();
  act(() => { frame(client, { t: utc, price: '10.0' }); });
  expect(read(client)?.t).toBe(utc);
  expect(read(client)).not.toHaveProperty('closing_snapshot_at');
  expect(marked(client)).toBe(true);
  act(() => { frame(client, { t: utc, price: '10.00' }); });
  expect(marked(client)).toBe(true);
  await refetch(client);
  expect(read(client)).toStrictEqual(initial);
  expect(marked(client)).toBe(false);
});

it.each(['no_source', 'not_yet_published'] as const)('F5 304-2 %s 空态保留 SSE 整项，新 200 空项清六字段', async reason => {
  const baseline = empty(reason);
  const api = serveQuotes([baseline]);
  const { client } = await open();
  client.setQueryData(['terminal', 'all'], {
    server_time: t, session: 'closed', trade_date: '2026-11-02', stale_threshold_s: 30, rows: [],
  });
  act(() => { frame(client); });
  const streamed = { ...baseline, name: '虚构证券新名', price: '11.00', change_pct: '1.0', amount: '100', t, data_as_of: t };
  expect(read(client)).toStrictEqual(streamed);
  act(() => { heartbeat(client); });
  expect(read(client)).toStrictEqual(streamed);
  await refetch(client);
  expect(read(client)).toStrictEqual(streamed);
  api.publish([baseline]);
  await refetch(client);
  expect(read(client)).toStrictEqual(baseline);
  expect(api.requests.map(r => r.status)).toEqual([200, 304, 200]);
});

it.each([
  ['同码', [quote], quote], ['空集合', [], null],
] as const)('F5 304-5 无查询缓存首填：%s，缓存和订阅只收到胜方，记录裸读取的预选值', async (_label, items, expected) => {
  const api = serveQuotes([...items]);
  const first = await open();
  first.unmount();
  first.client.clear();
  const client = new QueryClient();
  const observed: unknown[] = [];
  const unsub = client.getQueryCache().subscribe(event => {
    if (event.type === 'updated' && event.action.type === 'success') observed.push(event.query.state.data);
  });
  frame(client);
  expect(client.getQueryState(key)).toBeUndefined();
  const view = await open(client);
  expect(view.result.current.data).toStrictEqual(expected);
  expect(read(client)).toStrictEqual(expected);
  const query = client.getQueryCache().find<QuoteItem | null>({ queryKey: key })!;
  const result = await client.fetchQuery({ ...query.options, queryKey: key, staleTime: 0 });
  expect(result).toStrictEqual(expected ?? { quote: null });
  expect(observed).toStrictEqual([expected, expected]);
  expect(api.requests.map(r => r.status)).toEqual([200, 304, 304]);
  unsub();
});

it('F5 304-5 无查询缓存首填：只有别码时错误，订阅及裸读取都收不到报价', async () => {
  const api = serveQuotes([{ ...quote, security_code: other }]);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const observed: unknown[] = [];
  const unsubscribe = client.getQueryCache().subscribe(event => {
    if (event.type === 'updated' && event.action.type === 'success') observed.push(event.query.state.data);
  });
  try {
    frame(client);
    expect(client.getQueryState(key)).toBeUndefined();
    const view = renderHook(() => useQuote(code), {
      wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    });
    await waitFor(() => expect(view.result.current.error).toMatchObject({ code: 'INVALID_RESPONSE' }));
    expect(view.result.current.data).toBeUndefined();
    expect(read(client)).toBeUndefined();
    const query = client.getQueryCache().find<QuoteItem | null>({ queryKey: key })!;
    await expect(client.fetchQuery({ ...query.options, queryKey: key, staleTime: 0 }))
      .rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
    expect(observed).toEqual([]);
    expect(api.requests).toEqual([{ validator: null, status: 200 }, { validator: null, status: 200 }]);
  } finally {
    unsubscribe();
  }
});

it('F5 304-5 最终提交前整项已清为 null，后续 SSE 与 304 保持 null', async () => {
  serveQuotes([evidenced]);
  const { client } = await open();
  await refetch(client, () => client.setQueryData(key, null));
  expect(read(client)).toBeNull();
  act(() => { frame(client); frame(client, { security_code: other }); });
  await refetch(client);
  expect(read(client)).toBeNull();
  expect(client.getQueryState(mk.quote(other))).toBeUndefined();
  expect(marked(client)).toBe(false);
});

it('F5 清证及 304 候选隔离证券、客户端，提交后只按普通写入处理', async () => {
  serveQuotes([evidenced], [{ ...evidenced, security_code: other }]);
  const { client } = await open();
  await open(client, other);
  const second = await open();
  let returned: QuoteItem | null = null;
  await refetch(client, candidate => {
    returned = candidate;
    frame(client);
    expect(marked(client)).toBe(true);
    expect(marked(client, other)).toBe(false);
    // 即便调用方共享底层 QueryCache，清证记录也只属于处理该帧的客户端。
    expect(marked(new QueryClient({ queryCache: client.getQueryCache() }))).toBe(false);
    expect(marked(second.client)).toBe(false);
    for (const [target, security] of [[client, other], [second.client, code]] as const) {
      frame(target, { security_code: security });
      const targetKey = mk.quote(security);
      target.setQueryData(targetKey, candidate);
      expect(target.getQueryData(targetKey)).toStrictEqual(evidenced);
      expect(marked(target, security)).toBe(false);
    }
  });
  expect(read(client)?.price).toBe('11.00');
  expect(marked(client)).toBe(true);
  act(() => { client.setQueryData(key, returned); });
  expect(read(client)).toStrictEqual(evidenced);
  expect(marked(client)).toBe(false);
});

it.each(['取消', '切码再切回', '换号', '登出'] as const)('F5 304-4 %s 后交付旧请求，保留当前会话与报价', async scenario => {
  const api = serveQuotes([evidenced], [{ ...quote, security_code: other }]);
  const view = await open();
  const { client } = view;
  act(() => { frame(client); });
  // 让传输层即使收到 abort 也交付旧响应，独立验证查询提交边界。
  const fetch = globalThis.fetch;
  const transport = vi.spyOn(globalThis, 'fetch').mockImplementation((url, options) =>
    fetch(url, { ...options, signal: undefined }));
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const entered = vi.fn();
  const delivered = vi.fn();
  server.use(http.get('/api/v1/quotes', async ({ request }) => {
    if (entered.mock.calls.length || !request.headers.get('If-None-Match')) return;
    entered(request.headers.get('If-None-Match'));
    await gate;
    delivered();
    return new HttpResponse(null, { status: 304 });
  }));
  const query = client.getQueryCache().find({ queryKey: key, exact: true })!;
  const options = query.options;
  const fetchQuote = options.queryFn;
  if (typeof fetchQuote !== 'function') throw new Error('缺少个股查询');
  let completed!: () => void;
  const completedRead = new Promise<void>(resolve => { completed = resolve; });
  query.setOptions({ ...options, queryFn: async context => {
    try { return await fetchQuote(context); } finally { completed(); }
  } });
  const request = client.refetchQueries({ queryKey: key, exact: true });
  try {
    await waitFor(() => expect(entered).toHaveBeenCalledWith('"f5-1"'));
    query.setOptions(options);
    if (scenario === '取消') {
      await client.cancelQueries({ queryKey: key, exact: true });
    } else if (scenario === '切码再切回') {
      view.rerender({ stock: other });
      await waitFor(() => expect(view.result.current.data?.security_code).toBe(other));
      api.publish([{ ...quote, price: '21.00' }]);
      view.rerender({ stock: code });
      await waitFor(() => expect(view.result.current.data?.price).toBe('21.00'));
    } else {
      server.use(
        http.post('/api/v1/auth/login', () => HttpResponse.json({ user: { id: '虚构乙' } })),
        http.post('/api/v1/auth/logout', () => new HttpResponse(null, { status: 204 })),
      );
      const auth = renderHook(() => ({ login: useLogin(), logout: useLogout() }), {
        wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
      });
      await act(async () => {
        if (scenario === '换号') await auth.result.current.login.mutateAsync({ username: '虚构乙', password: '' });
        else await auth.result.current.logout.mutateAsync();
      });
      view.unmount();
      expect(client.getQueryState(key)).toBeUndefined();
      if (scenario === '换号') {
        api.publish([{ ...quote, price: '22.00' }]);
        await open(client);
        expect(api.requests.at(-1)).toEqual({ validator: null, status: 200 });
      }
    }
    release();
    await Promise.all([request, completedRead]);
    expect(delivered).toHaveBeenCalledOnce();
    expect(read(client)?.price).toBe(({ '取消': '11.00', '切码再切回': '21.00', '换号': '22.00', '登出': undefined })[scenario]);
    expect(marked(client)).toBe(scenario === '取消');
    if (scenario === '切码再切回') expect(client.getQueryData(mk.quote(other))).toStrictEqual({ ...quote, security_code: other });
    if (scenario === '登出') expect(client.getQueryState(key)).toBeUndefined();
  } finally { release(); transport.mockRestore(); }
});

it('F5 比较后取消且另有同刻 SSE，已返回的 304 候选不能恢复旧组或清掉标记', async () => {
  serveQuotes([evidenced]);
  const { client } = await open();
  let candidate: QuoteItem | null = null;
  await refetch(client, incoming => {
    candidate = incoming;
    void client.cancelQueries({ queryKey: key, exact: true });
    frame(client);
  });
  expect(candidate).toStrictEqual(evidenced);
  const current = read(client);
  expect(current?.price).toBe('11.00');
  act(() => { client.setQueryData(key, candidate); });
  expect(read(client)).toBe(current);
  expect(marked(client)).toBe(true);
});

it('F5 实际心跳计龄延续清证，销毁查询后同码首填从新实体判定', async () => {
  const morning = '2026-11-02T10:00:00+08:00';
  const initial = { ...quote, t: morning, formal_close_at: morning, data_status: 'fresh' };
  serveQuotes([initial]);
  const view = await open();
  const { client } = view;
  client.setQueryData(['terminal', 'all'], {
    server_time: morning, session: 'morning', trade_date: '2026-11-02', stale_threshold_s: 30, rows: [],
  });
  act(() => { frame(client, { t: morning }); });
  expect(read(client)?.data_status).toBe('fresh');
  act(() => { heartbeat(client); });
  expect(read(client)?.data_status).toBe('stale');
  expect(marked(client)).toBe(true);
  view.unmount();
  client.removeQueries({ queryKey: key, exact: true });
  await open(client);
  expect(read(client)).toStrictEqual(initial);
  expect(marked(client)).toBe(false);
});

it('F5 fix1 空集合 304 保留提交窗口内写入的同码整项，新 200 可清空', async () => {
  const api = serveQuotes([]);
  const { client } = await open();
  expect(read(client)).toBeNull();
  await refetch(client, () => { client.setQueryData(key, evidenced); });
  expect(api.requests.at(-1)).toEqual({ validator: '"f5-1"', status: 304 });
  expect(read(client)).toStrictEqual(evidenced);
  api.publish([]);
  await refetch(client);
  expect(api.requests.at(-1)?.status).toBe(200);
  expect(read(client)).toBeNull();
});

it('F5 fix3 无证基线收到 SSE 后，空集合 304 清六字段并保留许可缺口', async () => {
  const baseline = empty('data_licence_unavailable');
  const api = serveQuotes([baseline]);
  const first = await open();
  expect(first.result.current.data).toStrictEqual(baseline);
  act(() => { frame(first.client); });
  expect(read(first.client)).toMatchObject({ price: '11.00', t, data_as_of: t, gaps: baseline.gaps });

  api.publish([]);
  const second = await open();
  expect(read(second.client)).toBeNull();
  await refetch(first.client);
  expect(api.requests).toStrictEqual([
    { validator: null, status: 200 }, { validator: '"f5-1"', status: 200 }, { validator: '"f5-2"', status: 304 },
  ]);
  expect(read(first.client)).toMatchObject({
    price: null, change_pct: null, volume: null, amount: null, t: null, data_as_of: null,
    data_status: baseline.data_status, gaps: baseline.gaps,
  });
  await waitFor(() => expect(first.result.current.data).toStrictEqual(read(first.client)));
});

it('F5 fix1 只有别码的 200 不触发报价提交，后续合法空集合 200 可清空', async () => {
  const api = serveQuotes([evidenced]);
  const { client } = await open();
  const beforeCommit = vi.fn();
  api.publish([{ ...quote, security_code: other }]);
  await expect(refetch(client, beforeCommit)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
  expect(beforeCommit).not.toHaveBeenCalled();
  expect(read(client)).toStrictEqual(evidenced);

  api.publish([]);
  await refetch(client);
  expect(api.requests).toEqual([
    { validator: null, status: 200 }, { validator: '"f5-1"', status: 200 }, { validator: null, status: 200 },
  ]);
  expect(read(client)).toBeNull();
});

it('F5 fix3 无证基线收到 SSE 后，只有别码的 200 保留旧整项及许可缺口', async () => {
  const baseline = empty('data_licence_unavailable');
  const api = serveQuotes([baseline]);
  const first = await open();
  expect(first.result.current.data).toStrictEqual(baseline);
  act(() => { frame(first.client); });
  const streamed = read(first.client);
  expect(streamed).toMatchObject({ price: '11.00', t, data_as_of: t, gaps: baseline.gaps });

  api.publish([{ ...quote, security_code: other }]);
  await expect(refetch(first.client)).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
  expect(read(first.client)).toBe(streamed);

  api.publish([baseline]);
  await refetch(first.client);
  expect(api.requests).toEqual([
    { validator: null, status: 200 }, { validator: '"f5-1"', status: 200 }, { validator: null, status: 200 },
  ]);
  expect(read(first.client)).toStrictEqual(baseline);
  await waitFor(() => expect(first.result.current.data).toStrictEqual(baseline));
});

it('F5 fix1 另一客户端取得空集合 200 后，甲的缺码 304 保留 SSE 价和缺口', async () => {
  const api = serveQuotes([empty('no_source')]);
  const first = await open();
  act(() => { frame(first.client); });
  const streamed = read(first.client);
  expect(streamed?.price).toBe('11.00');
  api.publish([]);
  const second = await open();
  expect(read(second.client)).toBeNull();
  await refetch(first.client);
  expect(api.requests.map(r => r.status)).toEqual([200, 200, 304]);
  expect(read(first.client)).toStrictEqual(streamed);
});

it.each(['请求前', '提交窗口内'] as const)('F5 fix1 %s清空后缓存为 null，记录发起及去重读者的预选值', async timing => {
  const api = serveQuotes([evidenced]);
  const { client } = await open();
  const query = client.getQueryCache().find<QuoteItem | null>({ queryKey: key, exact: true })!;
  const fetchQuote = query.options.queryFn;
  if (typeof fetchQuote !== 'function') throw new Error('缺少个股查询');
  if (timing === '请求前') act(() => { client.setQueryData(key, null); });
  const pending = client.fetchQuery({
    ...query.options, queryKey: key, staleTime: 0,
    queryFn: async context => {
      const candidate = await fetchQuote(context);
      if (timing === '提交窗口内') client.setQueryData(key, null);
      return candidate;
    },
  });
  const joined = client.fetchQuery({ ...query.options, queryKey: key, staleTime: 0 });
  const preview = timing === '请求前' ? { quote: null } : evidenced;
  expect(await Promise.all([pending, joined])).toStrictEqual([preview, preview]);
  expect(api.requests.map(r => r.status)).toEqual([200, 304]);
  expect(read(client)).toBeNull();
});

it('F5 fix1 原地换客户端后，旧 304 完成时钩子继续订阅新客户端', async () => {
  const api = serveQuotes([evidenced]);
  const first = new QueryClient();
  const second = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  const next = { ...quote, price: '22.00' };
  second.setQueryData(key, next);
  let active = first;
  const view = renderHook(() => useQuote(code), {
    wrapper: ({ children }) => (
      <QueryClientProvider client={active}>
        <Fragment key={stockClientKey(active)}>{children}</Fragment>
      </QueryClientProvider>
    ),
  });
  await waitFor(() => expect(view.result.current.data).toStrictEqual(evidenced));
  act(() => { frame(first); });
  await waitFor(() => expect(view.result.current.data?.price).toBe('11.00'));
  const streamed = read(first);
  const query = first.getQueryCache().find({ queryKey: key, exact: true })!;
  const fetchQuote = query.options.queryFn;
  if (typeof fetchQuote !== 'function') throw new Error('缺少个股查询');
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const received = vi.fn();
  const delivered = vi.fn();
  query.setOptions({ ...query.options, queryFn: async context => {
    const candidate = await fetchQuote(context);
    received();
    await gate;
    delivered();
    return candidate;
  } });
  const pending = first.refetchQueries({ queryKey: key, exact: true });
  try {
    await waitFor(() => expect(received).toHaveBeenCalledOnce());
    expect(api.requests.at(-1)?.status).toBe(304);
    active = second;
    view.rerender();
    expect(view.result.current.data).toStrictEqual(next);
  } finally {
    await act(async () => { release(); await pending; });
  }
  expect(delivered).toHaveBeenCalledOnce();
  expect(read(first)).toStrictEqual(streamed);
  expect(read(second)).toStrictEqual(next);
  expect(view.result.current.data).toStrictEqual(next);
  act(() => { frame(second, { price: '23.00' }); });
  await waitFor(() => expect(view.result.current.data?.price).toBe('23.00'));
  expect(read(first)).toStrictEqual(streamed);
});

it('F5 fix1 查询销毁后直接 fetchQuery 首填，保留缺码 304 提交窗口内的同码报价', async () => {
  const api = serveQuotes([]);
  const view = await open();
  const { client } = view;
  const options = client.getQueryCache().find<QuoteItem | null>({ queryKey: key, exact: true })!.options;
  const fetchQuote = options.queryFn;
  if (typeof fetchQuote !== 'function') throw new Error('缺少个股查询');
  view.unmount();
  client.removeQueries({ queryKey: key, exact: true });
  expect(read(client)).toBeUndefined();
  const result = await client.fetchQuery({ ...options, queryKey: key, queryFn: async context => {
    const candidate = await fetchQuote(context);
    expect(candidate).toStrictEqual({ quote: null });
    client.setQueryData(key, evidenced);
    return candidate;
  } });
  expect(api.requests.at(-1)).toEqual({ validator: '"f5-1"', status: 304 });
  expect(read(client)).toStrictEqual(evidenced);
  expect(result).toStrictEqual({ quote: null });
});

it('F5 fix3 同键刷新替换裸读取后，缓存提交 null，记录首位读者的返回值', async () => {
  const api = serveQuotes([evidenced]);
  const { client } = await open();
  const query = client.getQueryCache().find({ queryKey: key, exact: true })!;
  const fetchQuote = query.options.queryFn;
  if (typeof fetchQuote !== 'function') throw new Error('缺少个股查询');
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const received = vi.fn();
  const reader = client.fetchQuery({
    ...query.options, queryKey: key, staleTime: 0,
    queryFn: async context => {
      const preview = await fetchQuote(context);
      received();
      if (received.mock.calls.length === 1) await gate;
      else client.setQueryData(key, null);
      return preview;
    },
  });
  try {
    await waitFor(() => expect(received).toHaveBeenCalledOnce());
    await act(() => client.refetchQueries({ queryKey: key, exact: true }, { cancelRefetch: true, throwOnError: true }));
  } finally { release(); }
  expect(await reader).toStrictEqual(evidenced);
  expect(read(client)).toBeNull();
  expect(api.requests.map(r => r.status)).toEqual([200, 304, 304]);
});
