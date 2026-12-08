import { aggregateFixtureAsOf } from '../test/aggregateFixtureAsOf';
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider, type QueryKey } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { applyStreamEvent, createStreamConsumer } from '../app/streamEvents';
import { terminalQuoteDisplay } from '../features/terminal/terminalQuoteDisplay';
import { quoteFreshnessAt } from '../lib/quoteDisplay';
import { server } from '../mocks/server';
import { CandidateSignalsPage } from '../pages/signals/CandidateSignalsPage';
import { mk } from './marketQueries';
import { qk, useTerminal, useToday } from './queries';
import type { QuoteItem, TerminalResponse, TerminalRow, TodayResponse } from './types';

const start = '2026-11-02T10:30:00+08:00';
const t = '2026-11-02T10:30:10+08:00';
const later = '2026-11-02T10:30:20+08:00';
const close = '2026-11-02T15:00:00+08:00';
const utc = '2026-11-02T07:00:00Z';
const key = qk.terminal('all');
const etag = 'W/"synthetic-aggregate"';

function row(security_code = '999991.SH', at = start): TerminalRow {
  return {
    security_code, name: '虚构证券', quote: { t: at, price: '10', change_pct: '1', amount: '100' },
    data_as_of: at, data_status: 'fresh', security_type: 'stock', in_watchlist: true, focus: true,
    holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
  };
}

function snapshot(rows = [row()]): TerminalResponse {
  return {
    account_id: 'synthetic-account', server_time: start, trade_date: '2026-11-02', session: 'morning',
    stale_threshold_s: 30, account: null, ...aggregateFixtureAsOf(rows), rows, truncated: false, unread_notifications: 0,
  };
}

function serve(path: string, initial: object, headers?: Record<string, string>) {
  const requests: (string | null)[] = [];
  let body = initial;
  server.use(http.get('/api/v1/' + path, ({ request }) => {
    const match = request.headers.get('If-None-Match');
    requests.push(match);
    if (match === etag && body === initial) return new HttpResponse(null, { status: 304, headers });
    return HttpResponse.json(body, { headers: { ETag: etag } });
  }));
  return { requests, replace: (next: object) => { body = next; } };
}

async function openTerminal(initial = snapshot(), headers?: Record<string, string>) {
  const client = new QueryClient();
  const response = serve('terminal', initial, headers);
  const view = renderHook(() => useTerminal('all'), {
    wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
  });
  await waitFor(() => expect(view.result.current.isSuccess).toBe(true));
  const data = () => client.getQueryData<TerminalResponse>(key)!;
  return { client, data, ...response };
}

// 运行真正的 queryFn（含条件请求），将并发写精确插在返回结果与 Query.setData 之间。
async function refetch(client: QueryClient, queryKey: QueryKey, beforeCommit: (result: unknown) => void = () => {}) {
  const query = client.getQueryCache().find({ queryKey, exact: true })!;
  const read = query.options.queryFn;
  if (typeof read !== 'function') throw new Error('缺少已挂载的查询');
  const options = query.options;
  query.setOptions({ ...options, queryFn: async context => {
    const result = await read(context);
    beforeCommit(result);
    return result;
  } });
  try {
    await act(() => client.refetchQueries({ queryKey, exact: true }, { throwOnError: true }));
  } finally { query.setOptions(options); }
}

function send(client: QueryClient, items: { security_code: string; price: string; t: string }[]) {
  const quotes = items.map(item => ({ name: '虚构证券', amount: '100', change_pct: '1', ...item }));
  applyStreamEvent(client, { id: '1', type: 'quote', data: { items: quotes, data_as_of: items[0].t } });
}

describe('M1206-RT-02 r4', () => {
  beforeEach(() => vi.useFakeTimers({ toFake: ['Date'], now: Date.parse('2026-11-02T18:00:00+08:00') }));

  it.each(['terminal', 'today'])('F2a %s 真实 304 提交窗口保留两行 SSE（today 经候选信号页）', async path => {
    const rows = [row(), row('999992.SH')];
    const initial = snapshot(rows);
    const client = new QueryClient();
    const queryKey = path === 'terminal' ? key : qk.today;
    const response = serve(path, path === 'terminal' ? initial : {
      account_id: initial.account_id, server_time: start, trade_date: initial.trade_date, session: 'morning',
      stale_threshold_s: 30, ...aggregateFixtureAsOf(rows), focus: { items: rows, more: false },
    });
    if (path === 'terminal') {
      renderHook(() => useTerminal('all'), {
        wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
      });
    } else {
      server.use(http.get('/api/v1/non-executable-reasons', () => HttpResponse.json({ items: [], next_cursor: null })));
      render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/candidate-signals?tab=released']}>
        <CandidateSignalsPage />
      </MemoryRouter></QueryClientProvider>);
      await waitFor(() => expect(screen.getByTestId('released-since')).toHaveTextContent(initial.trade_date));
    }
    await waitFor(() => expect(client.getQueryState(queryKey)?.status).toBe('success'));
    const projected = () => {
      const result = path === 'terminal' ? client.getQueryData<TerminalResponse>(key)!.rows
        : client.getQueryData<TodayResponse>(qk.today)!.focus.items;
      return result.map(r => [r.quote?.price, r.quote?.t, r.data_as_of]);
    };
    const items = rows.map(({ security_code }, i) => ({ security_code, t: i ? later : t, price: '20' }));
    act(() => send(client, items));
    // A3：无建议的两行分别取各自项级截至。
    expect(projected()).toEqual(items.map(item => [item.price, item.t, item.t]));
    const winners = items.map((item, i) => ({ ...item, price: '30', t: i ? '2026-11-02T10:30:30+08:00' : later }));
    const expected = winners.map(item => [item.price, item.t, item.t]);
    await refetch(client, queryKey, () => {
      send(client, winners);
      expect(projected()).toEqual(expected);
    });
    expect(response.requests).toEqual([null, etag]);
    expect(projected()).toEqual(expected);
  });

  it('F2a 304 返回对象只授权本次 scope 提交，同对象再写走普通共享', async () => {
    const s = await openTerminal();
    const otherKey = qk.terminal('holdings');
    const view = renderHook(() => useTerminal('holdings'), {
      wrapper: ({ children }) => <QueryClientProvider client={s.client}>{children}</QueryClientProvider>,
    });
    await waitFor(() => expect(view.result.current.isSuccess).toBe(true));
    act(() => send(s.client, [{ security_code: row().security_code, t, price: '20' }]));
    let result: unknown;
    await refetch(s.client, key, incoming => {
      result = incoming;
      s.client.setQueryData(otherKey, incoming);
    });
    expect(s.client.getQueryData<TerminalResponse>(otherKey)!.rows[0].quote?.price).toBe('10');
    expect(s.data().rows[0].quote?.price).toBe('20');
    act(() => s.client.setQueryData(key, result));
    expect(s.data().rows[0].quote?.price).toBe('10');
  });

  it.each(['account_id', 'trade_date'] as const)('F2a 提交时 %s 已切换，保留新归属的整行', async field => {
    const initial = snapshot();
    const s = await openTerminal(initial);
    act(() => send(s.client, [{ security_code: row().security_code, t, price: '20' }]));
    const current = { ...s.data(), [field]: field === 'trade_date' ? '2026-11-03' : 'changed' };
    await refetch(s.client, key, () => s.client.setQueryData(key, current));
    // M5：旧请求失去对新归属整行的提交资格。
    expect(s.data()).toEqual(current);
  });

  it('F2a 已取消请求的返回对象不能再触发 304 仲裁', async () => {
    const s = await openTerminal();
    act(() => send(s.client, [{ security_code: row().security_code, t, price: '20' }]));
    let result: unknown;
    await refetch(s.client, key, incoming => {
      result = incoming;
      void s.client.cancelQueries({ queryKey: key, exact: true });
    });
    expect(s.requests).toEqual([null, etag]);
    expect(s.data().rows[0].quote?.price).toBe('20');
    act(() => s.client.setQueryData(key, result));
    expect(s.data().rows[0].quote?.price).toBe('10');
  });

  it('F2b 仅逐码带回报价与可空截至，行集合、字段、阈值及缺口来自 HTTP', async () => {
    const a = row();
    const b = row('999992.SH');
    const initial = { ...snapshot([a, b]), gaps: [{ key: 'quotes', reason: 'upstream_error', message: '虚构缺口' }] } satisfies TerminalResponse;
    const s = await openTerminal(initial);
    const quote = { ...a.quote!, price: '25', t };
    const cached = { ...a, quote, data_as_of: null, name: '旧名', active_reason_count: 4 };
    act(() => s.client.setQueryData(key, {
      ...initial, rows: [row('999993.SH'), cached], gaps: [], server_time: later, stale_threshold_s: 1, session: 'closed',
    }));
    await refetch(s.client, key);
    expect(s.data()).toEqual({ ...initial, rows: [{ ...a, quote, data_as_of: null }, b] });
  });

  it('F2b 304 的会话头更新服务端时刻，提交仍按较晚的观察计龄', async () => {
    const s = await openTerminal(snapshot(), {
      'X-Terminal-Session-Checked-At': later, Date: 'Mon, 02 Nov 2026 02:30:31 GMT',
    });
    await refetch(s.client, key);
    expect(s.data().server_time).toBe(later);
    expect(s.data().rows[0]).toMatchObject({ data_status: 'stale', quoteStaleByAge: true });
  });

  it('F2b 空 HTTP 行集合不复活缓存行', async () => {
    const initial = snapshot([]);
    const s = await openTerminal(initial);
    act(() => s.client.setQueryData(key, { ...initial, rows: [row()] }));
    await refetch(s.client, key);
    expect(s.data()).toEqual(initial);
  });

  it('F2b 仅 HTTP 实体有缓存时仍可 304，随后可信报价可胜过 HTTP 空报价', async () => {
    const initial = snapshot([{ ...row(), quote: null, data_as_of: null }]);
    await openTerminal(initial);
    const s = await openTerminal(initial);
    expect(s.requests).toEqual([etag]);
    expect(s.data()).toEqual(initial);
    act(() => send(s.client, [{ security_code: row().security_code, t, price: '20' }]));
    await refetch(s.client, key);
    expect(s.data().rows[0]).toMatchObject({ data_as_of: t, quote: { t, price: '20' } });
  });

  it('F2b read→commit 只到心跳，按最新观察与 HTTP 阈值计龄', async () => {
    const s = await openTerminal();
    await refetch(s.client, key, () => applyStreamEvent(s.client, {
      id: null, type: 'heartbeat', data: { at: '2026-11-02T10:30:31+08:00' },
    }));
    expect(s.data().rows[0]).toMatchObject({ data_status: 'stale', quoteStaleByAge: true, data_as_of: start });
  });

  it.each(['closing_snapshot_at', 'formal_close_at'] as const)('F2c 同价 Z 重发保住 %s，不同价不得借证', async field => {
    const a = row('999991.SH', close);
    const b = row('999992.SH', close);
    for (const item of [a, b]) item.quote = { ...item.quote!, [field]: close };
    const initial = { ...snapshot([a, b]), session: 'closed', server_time: '2026-11-02T16:00:00+08:00' } as const;
    const s = await openTerminal(initial);
    act(() => send(s.client, [{ security_code: a.security_code, price: '10', t: utc }, { security_code: b.security_code, price: '20', t: utc }]));
    const cached = s.data().rows;
    // A5：等瞬时且同价量的重发保留报价原串及其证据。
    expect(cached[0].quote).toEqual(a.quote);
    await refetch(s.client, key);
    const [same, different] = s.data().rows;
    expect(same).toEqual(a);
    const display = (r: TerminalRow) => terminalQuoteDisplay(r, quoteFreshnessAt(s.client, s.data()));
    expect(field === 'formal_close_at' ? display(same).formalLabel : display(same).pendingClose)
      .toBe(field === 'formal_close_at' ? '收盘·2026-11-02' : true);
    expect(different).toEqual(cached[1]);
    // A2 保护已提交的正式终值，A5 要求真正替代待收盘快照的报价清证。
    if (field === 'formal_close_at') {
      expect(different).toEqual(b);
      expect(display(different).formalLabel).toBe('收盘·2026-11-02');
    } else {
      expect(different.quote).toEqual({ price: '20', change_pct: '1', amount: '100', t: utc });
      expect(display(different)).toMatchObject({ pendingClose: false, formalLabel: null, closeTag: null });
    }
  });

  it.each(['change_pct', 'amount'] as const)('F2c 仅 %s 缺失也属不同价，保留无证缓存报价', async field => {
    const item = row('999991.SH', close);
    item.quote!.formal_close_at = close;
    const s = await openTerminal(snapshot([item]));
    const cached = { ...item, quote: { ...item.quote!, t: utc, [field]: null }, data_as_of: utc };
    act(() => s.client.setQueryData(key, { ...s.data(), rows: [cached] }));
    await refetch(s.client, key);
    expect(s.data().rows[0]).toEqual(cached);
  });

  it.each(['formal_close_at', 'closing_snapshot_at'] as const)('F2c 同一 t 原串变价量时，SSE 与 304 按 %s 的来源仲裁', async field => {
    const rows = [row('999991.SH', close), row('999992.SH', close), row('999993.SH', close)];
    for (const r of rows) r.quote![field] = close;
    const initial = { ...snapshot(rows), session: 'closed', server_time: '2026-11-02T16:00:00+08:00' } as const;
    const s = await openTerminal(initial);
    const items = rows.map((r, i) => ({
      security_code: r.security_code, name: r.name, t: close,
      price: i === 0 ? '11' : '10', change_pct: i === 1 ? '2' : '1', amount: i === 2 ? '200' : '100',
    }));
    act(() => applyStreamEvent(s.client, { id: '1', type: 'quote', data: { items, data_as_of: close } }));
    const expectWinner = () => s.data().rows.forEach((r, i) => {
      // A2：REST 正式收盘继续显示，A5 对待收盘快照的变价量逐字段清证。
      if (field === 'formal_close_at') {
        expect(r).toEqual(rows[i]);
        expect(terminalQuoteDisplay(r, quoteFreshnessAt(s.client, s.data())).formalLabel).toBe('收盘·2026-11-02');
        return;
      }
      const { price, change_pct, amount } = items[i];
      expect(r.quote).toEqual({ t: close, price, change_pct, amount });
      expect(terminalQuoteDisplay(r, quoteFreshnessAt(s.client, s.data())))
        .toMatchObject({ pendingClose: false, formalLabel: null, closeTag: null });
    });
    expectWinner();
    await refetch(s.client, key);
    expect(s.requests).toEqual([null, etag]);
    expectWinner();
  });

  it('F2c 只有帧截至变化时保留已证实的缓存报价整组', async () => {
    const a = row('999991.SH', close);
    a.quote!.formal_close_at = close;
    const s = await openTerminal(snapshot([a]));
    const quote = s.data().rows[0].quote;
    act(() => send(s.client, [
      { security_code: '999992.SH', t, price: '20' },
      { security_code: a.security_code, t: close, price: '10' },
    ]));
    expect(s.data().rows[0].quote).toBe(quote);
    // A3：本行可信截至随收盘报价保留。
    expect(s.data().rows[0].data_as_of).toBe(close);
    await refetch(s.client, key);
    expect(s.data().rows[0].quote).toBe(quote);
    // A3：本行可信截至随收盘报价保留。
    expect(s.data().rows[0].data_as_of).toBe(close);
  });

  it('F2c 证据均一致或均缺的等时点保留缓存整组及原偏移', async () => {
    const times = [utc, close, '2026-11-02T07:00:00+00:00'];
    const httpRows = times.map((at, i) => row(String(999991 + i) + '.SH', at));
    httpRows[0].quote!.formal_close_at = utc;
    const s = await openTerminal(snapshot(httpRows));
    for (const shift of [1, 2]) {
      const cached = httpRows.map((r, i) => {
        const at = times[(i + shift) % 3];
        const quote = { ...r.quote!, t: at, ...(i === 0 ? { formal_close_at: at } : {}) };
        return { ...r, quote, data_as_of: at };
      });
      act(() => s.client.setQueryData(key, { ...s.data(), rows: cached }));
      await refetch(s.client, key);
      expect(s.data().rows).toEqual(cached);
    }
  });

  it('F2d 缓存 null、不可解析、进位日均不能赢，含两侧时点同为 null', async () => {
    const rows = [row(), row('999992.SH'), row('999993.SH'), { ...row('999994.SH'), quote: null, data_as_of: null }];
    const initial = snapshot(rows);
    const s = await openTerminal(initial);
    const cached = rows.map((r, i) => ({
      ...r, quote: { ...row().quote!, t: [null, 'zzz', '2026-11-31T10:30:00+08:00', null][i], price: '99' }, data_as_of: t,
    }));
    act(() => s.client.setQueryData(key, { ...initial, rows: cached }));
    await refetch(s.client, key);
    expect(s.data()).toEqual(initial);
  });

  it.each(['2026-11-31Z', '11/31/2026'])('F2d 旧缓存的进位日期 %s 不得借宽松解析胜过 HTTP', async invalid => {
    const a = row();
    const initial = snapshot([a]);
    const s = await openTerminal(initial);
    const cached = { ...a, quote: { ...a.quote!, t: invalid, price: '99' } };
    act(() => s.client.setQueryData(key, { ...initial, rows: [cached] }));
    await refetch(s.client, key);
    expect(s.data()).toEqual(initial);
  });

  it('F2d 新 200 采用 HTTP 整行，合法 unavailable 清空旧报价与截至', async () => {
    const initial = snapshot();
    const s = await openTerminal(initial);
    act(() => send(s.client, [{ security_code: row().security_code, price: '30', t }]));
    await refetch(s.client, key);
    const unavailable = { ...row(), quote: null, data_as_of: null, data_status: 'unavailable' } as const;
    const next = snapshot([unavailable]);
    s.replace(next);
    await refetch(s.client, key);
    expect(s.data()).toEqual(next);
    expect(s.requests).toEqual([null, etag, etag]);
  });
});

describe('M1206-RT-02 r5', () => {
  beforeEach(() => vi.useFakeTimers({ toFake: ['Date'], now: Date.parse(close) }));

  describe.each(['terminal', 'today'] as const)('%s 真实 304', path => {
    it.each(['closing_snapshot_at', 'formal_close_at'] as const)('%s 同值异写按本侧证据选整组', async field => {
      const fields = ['price', 'change_pct', 'amount'] as const;
      const codes = ['999991.SH', '999992.SH', '999993.SH', '999994.SH', '999995.SH'];
      const httpRows = codes.map((code, i) => {
        const r = row(code, close);
        // 末两行的 HTTP 证据只在毫秒上匹配，自身 t 原串不同。
        return { ...r, quote: { ...r.quote!, [field]: i < 3 ? close : utc } };
      });
      const cachedRows = httpRows.map((r, i) => {
        const decimal = fields[i % fields.length];
        const quote = { ...row(r.security_code, utc).quote!, [decimal]: r.quote[decimal] + '.0000' };
        if (i === 3) quote[field] = utc;
        return { ...r, quote, data_as_of: later };
      });
      const initial = { ...snapshot(httpRows), session: 'closed', server_time: close } as const;
      const today = {
        account_id: initial.account_id, server_time: close, trade_date: initial.trade_date,
        session: initial.session, stale_threshold_s: initial.stale_threshold_s, ...aggregateFixtureAsOf(httpRows), focus: { items: httpRows, more: false },
      };
      const client = new QueryClient();
      const queryKey = path === 'terminal' ? key : qk.today;
      const response = serve(path, path === 'terminal' ? initial : today);
      const wrapper = ({ children }: React.PropsWithChildren) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
      if (path === 'terminal') renderHook(() => useTerminal('all'), { wrapper });
      else renderHook(() => useToday(), { wrapper });
      await waitFor(() => expect(client.getQueryState(queryKey)?.status).toBe('success'));
      await refetch(client, queryKey, () => {
        if (path === 'terminal') client.setQueryData(key, { ...initial, rows: cachedRows });
        else client.setQueryData(qk.today, { ...today, focus: { ...today.focus, items: cachedRows } });
      });

      expect(response.requests).toEqual([null, etag]);
      const result = client.getQueryData<TerminalResponse | TodayResponse>(queryKey)!;
      const winners = 'rows' in result ? result.rows : result.focus.items;
      expect(winners).toStrictEqual([...httpRows.slice(0, 3), ...cachedRows.slice(3)]);
      winners.forEach((winner, i) => {
        const display = terminalQuoteDisplay(winner, quoteFreshnessAt(client, result));
        expect(display.pendingClose).toBe(i < 4 && field === 'closing_snapshot_at');
        expect(display.formalLabel).toBe(i < 4 && field === 'formal_close_at' ? '收盘·2026-11-02' : null);
      });
    });
  });

  function openStream() {
    const r = row('999991.SH', close);
    const quote = { ...r.quote!, closing_snapshot_at: close, formal_close_at: close };
    const rows = [{ ...r, quote }];
    const initial = { ...snapshot(rows), server_time: close, session: 'closed' } as const;
    const stock = {
      ...quote, name: r.name, security_code: r.security_code, data_as_of: start, data_status: 'fresh',
      volume: '300', gaps: [{ key: 'volume', reason: 'upstream_error', message: '虚构缺口' }],
    } satisfies QuoteItem;
    const client = new QueryClient();
    client.setQueryData(key, initial);
    client.setQueryData(qk.today, {
      account_id: initial.account_id, server_time: close, session: initial.session, trade_date: initial.trade_date,
      stale_threshold_s: initial.stale_threshold_s, focus: { items: rows, more: false },
    });
    client.setQueryData(mk.quote(r.security_code), stock);
    const consume = createStreamConsumer(client);
    const item = { name: r.name, security_code: r.security_code, price: '10', change_pct: '1', amount: '100', t: close };
    return {
      quote, stock, item,
      frame(id: string, items: typeof item[], data_as_of: string) {
        consume({ event: 'quote', id, data: JSON.stringify({ items, data_as_of }) });
      },
      aggregates: () => [
        client.getQueryData<TerminalResponse>(key)!.rows[0],
        client.getQueryData<TodayResponse>(qk.today)!.focus.items[0],
      ],
      individual: () => client.getQueryData<QuoteItem>(mk.quote(r.security_code))!,
    };
  }

  it('新事件重放同值异写和仅行截至变化，两聚合与个股保留原串和证据', () => {
    const s = openStream();
    const originalQuotes = s.aggregates().map(r => r.quote);
    const replay = { ...s.item, price: '10.000', change_pct: '1.0', amount: '100.00' };
    expect(s.individual().data_as_of).toBe(start);
    s.frame('1', [replay], close);
    expect(s.individual()).toStrictEqual({ ...s.stock, data_as_of: close });
    for (const [id, item, at] of [['2', replay, t], ['3', s.item, later]] as const) {
      s.frame(id, [item, { ...item, security_code: '999992.SH', t: at }], at);
      s.aggregates().forEach((r, i) => {
        // A3：邻码仅影响帧截至。
        expect(r.data_as_of).toBe(close);
        expect(r.quote).toBe(originalQuotes[i]);
        expect(r.quote).toStrictEqual(s.quote);
      });
      expect(s.individual()).toStrictEqual({ ...s.stock, data_as_of: close });
    }
  });

  it.each([
    ['价', { price: '11' }], ['幅', { change_pct: '2' }], ['额', { amount: '101' }],
  ] as const)('SSE 只变%s，两聚合与个股写入本帧并删除两个证据键', (_label, delta) => {
    const s = openStream();
    const changed = { ...s.item, ...delta };
    s.frame('1', [changed], changed.t);
    const { price, change_pct, amount, t } = changed;
    for (const r of s.aggregates()) {
      expect(r.quote).toStrictEqual({ price, change_pct, amount, t });
      expect(r.data_as_of).toBe(t);
    }
    expect(s.individual()).toStrictEqual({
      ...changed, data_as_of: t, volume: s.stock.volume, gaps: s.stock.gaps, data_status: 'fresh',
    });
  });

  it('SSE 只变 t 原串换偏移时两聚合与个股保留证据', () => {
    const s = openStream();
    s.frame('1', [{ ...s.item, t: utc }], utc);
    // A5：只换时区写法时整组沿用原值，包括两种证据。
    for (const r of s.aggregates()) {
      expect(r.quote).toStrictEqual(s.quote);
      expect(r.data_as_of).toBe(close);
    }
    expect(s.individual()).toStrictEqual({ ...s.stock, data_as_of: close });
  });
});
