import { act, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach } from 'vitest';
import { MemoryRouter, Route, Routes } from 'react-router';
import { http, HttpResponse } from 'msw';
import { AppProviders } from '../app/AppProviders';
import { StreamProvider } from '../app/StreamProvider';
import { QuoteStreamFallback } from '../components/QuoteStreamFallback';
import { StreamPollingContext, StreamStatusContext, isStreamEnabled, streamConfig, useStreamStatus } from '../app/streamContext';
import { applyStreamEvent, createStreamConsumer, resyncAfterReconnect } from '../app/streamEvents';
import { mk, useQuote } from '../api/marketQueries';
import { qk, useToday } from '../api/queries';
import type { SecurityProfile } from '../api/marketTypes';
import type { QuoteItem, TerminalResponse, TodayResponse } from '../api/types';
import { isQuoteStale } from '../lib/quoteDisplay';
import { makeQueryClient } from '../app/queryClient';
import { STALE_QUOTE_EXAMPLE, TERMINAL_ROWS } from '../mocks/fixtures';
import { mockLoginAs } from '../mocks/session';
import { server } from '../mocks/server';
import { pushStreamEvent, streamConnectionCount } from '../mocks/streamHandlers';
import { StockPage } from './stock/StockPage';

vi.mock('../components/charts/KlineChart', () => ({ KlineChart: () => <div /> }));
vi.mock('../components/charts/IntradayChart', () => ({ IntradayChart: () => <div /> }));
vi.mock('../components/charts/FundFlowChart', () => ({ FundFlowChart: () => <div /> }));

beforeEach(() => mockLoginAs('demo_user'));
afterEach(() => Object.assign(streamConfig, { enabled: false, retryMs: undefined, maxRetryMs: undefined, idleTimeoutMs: undefined }));

const quoteEvent = (code: string) => ({
  id: '1', type: 'quote' as const,
  data: { items: [{ security_code: code, name: '演示证券', price: '12.34', change_pct: '1.20', amount: '5678', t: '2026-11-02T10:41:00+08:00' }], data_as_of: '2026-11-02T10:41:01+08:00' },
});

describe('T-F82 stream consumption', () => {
  it('only test mode disables the stream', () => {
    expect(isStreamEnabled('test')).toBe(false);
    expect(isStreamEnabled('development')).toBe(true);
    expect(isStreamEnabled('production')).toBe(true);
  });

  it('updates terminal and an existing quote cache without changing data status', () => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((item) => item.quote)!;
    const before = { ...row, quote: { ...row.quote! }, data_status: row.data_status };
    qc.setQueryData<TerminalResponse>(['terminal', 'all'], { rows: [before] } as unknown as TerminalResponse);
    qc.setQueryData(['quotes', row.security_code], { ...row.quote, data_status: 'stale', data_as_of: 'old' });
    applyStreamEvent(qc, quoteEvent(row.security_code));

    const terminal = qc.getQueryData<TerminalResponse>(['terminal', 'all'])!.rows[0];
    const quote = qc.getQueryData<Record<string, unknown>>(['quotes', row.security_code])!;
    expect(terminal.quote).toMatchObject({ price: '12.34', change_pct: '1.20', amount: '5678', t: '2026-11-02T10:41:00+08:00' });
    expect(terminal.data_status).toBe(before.data_status);
    expect(quote).toMatchObject({ price: '12.34', change_pct: '1.20', amount: '5678', t: '2026-11-02T10:41:00+08:00', data_as_of: '2026-11-02T10:41:00+08:00', data_status: 'stale' });
    expect(quote).not.toHaveProperty('source');
    expect(quote).not.toHaveProperty('basis');
    expect(qc.getQueryData(['quotes', '999999.SZ'])).toBeUndefined();
  });

  it('ignores inherited and unknown quote fields', () => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((item) => item.quote)!;
    const invalid = Object.create({ security_code: row.security_code, price: '99.99' });
    applyStreamEvent(qc, { id: '2', type: 'quote', data: { items: [invalid], data_as_of: 'ignored' } } as never);
    expect(qc.getQueryData(['terminal'])).toBeUndefined();
  });

  it('按项 t 判断过期、同步 /today，并拒绝倒退行情', () => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((item) => item.quote)!;
    const snapshot = {
      account_id: null, server_time: '2026-11-02T10:31:00+08:00', trade_date: '2026-11-02', session: 'morning', stale_threshold_s: 30,
      account: null, rows: [{ ...row, quote: { ...row.quote!, t: '2026-11-02T09:00:00+08:00' }, data_status: 'fresh' }], truncated: false, unread_notifications: 0,
    } satisfies TerminalResponse;
    qc.setQueryData<TerminalResponse>(['terminal', 'all'], snapshot);
    qc.setQueryData<TodayResponse>(['today'], {
      server_time: snapshot.server_time, trade_date: snapshot.trade_date, session: snapshot.session, stale_threshold_s: snapshot.stale_threshold_s,
      focus: { items: snapshot.rows, more: false },
    } as unknown as TodayResponse);
    qc.setQueryData<QuoteItem>(['quotes', row.security_code], { ...STALE_QUOTE_EXAMPLE.item, t: '2026-11-02T09:00:00+08:00', data_status: 'fresh' });

    applyStreamEvent(qc, { id: '1', type: 'quote', data: {
      items: [{ security_code: row.security_code, name: row.name, price: '12.34', change_pct: '1.20', amount: '5678', t: '2026-11-02T10:00:00+08:00' }],
      data_as_of: '2026-11-02T10:00:00+08:00',
    } });
    expect(qc.getQueryData<TerminalResponse>(['terminal', 'all'])!.rows[0]).toMatchObject({ data_status: 'stale', quote: { price: '12.34' } });
    expect(qc.getQueryData<TodayResponse>(['today'])!.focus.items[0]).toMatchObject({ data_status: 'stale', quote: { price: '12.34' } });
    expect(qc.getQueryData<QuoteItem>(['quotes', row.security_code])!.data_status).toBe('stale');

    applyStreamEvent(qc, { id: '2', type: 'quote', data: {
      items: [{ security_code: row.security_code, name: row.name, price: '99.99', change_pct: '9.99', amount: '9999', t: '2026-11-02T09:59:00+08:00' }],
      data_as_of: '2026-11-02T09:59:00+08:00',
    } });
    expect(qc.getQueryData<TerminalResponse>(['terminal', 'all'])!.rows[0].quote?.price).toBe('12.34');
  });

  it.each(['fresh', 'stale', 'partial'] as const)('SSE 新价只解除前端计龄标记，保留服务端 %s 与缺口', (serverStatus) => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((item) => item.quote)!;
    const before = { ...row, quote: null, data_status: serverStatus };
    const clock = { server_time: '2026-11-02T10:31:00+08:00', trade_date: '2026-11-02', session: 'morning', stale_threshold_s: 30 } as const;
    qc.setQueryData(qk.terminal('all'), { ...clock, rows: [before] });
    qc.setQueryData(qk.today, { ...clock, focus: { items: [before] } });
    const gaps: QuoteItem['gaps'] = serverStatus === 'partial' ? [{ key: 'quotes', reason: 'upstream_error', message: '模拟行情缺口' }] : [];
    const quoteKey = mk.quote(row.security_code);
    qc.setQueryData<QuoteItem>(quoteKey, { ...STALE_QUOTE_EXAMPLE.item, security_code: row.security_code, t: null, data_status: serverStatus, gaps });

    const consume = createStreamConsumer(qc);
    const sendQuote = (id: string, time: string, price: string) => {
      const t = `2026-11-02T${time}+08:00`;
      const data = { ...quoteEvent(row.security_code).data, data_as_of: t };
      Object.assign(data.items[0], { t, price });
      consume({ id, event: 'quote', data: JSON.stringify(data) });
    };
    const expectQuote = (data_status: QuoteItem['data_status'], price: string) => {
      expect(qc.getQueryData<TerminalResponse>(qk.terminal('all'))!.rows[0]).toMatchObject({ data_status, quote: { price } });
      expect(qc.getQueryData<TodayResponse>(qk.today)!.focus.items[0]).toMatchObject({ data_status, quote: { price } });
      expect(qc.getQueryData<QuoteItem>(quoteKey)).toMatchObject({ data_status, price, gaps });
    };
    const agedStatus = serverStatus === 'fresh' ? 'stale' : serverStatus;
    sendQuote('1', '10:30:10', '12.01');
    expectQuote(agedStatus, '12.01');
    sendQuote('2', '10:30:55', '12.02');
    expectQuote(serverStatus, '12.02');

    // 没有自带 id 的 heartbeat 会沿用解析器记录的上一业务帧 id。
    consume({ id: '2', event: 'heartbeat', data: '{"at":"2026-11-02T10:31:40+08:00"}' });
    expectQuote(agedStatus, '12.02');
    consume({ id: '2', event: 'heartbeat', data: '{"at":"2026-11-02T10:31:01+08:00"}' });
    sendQuote('3', '10:31:00', '12.03');
    expectQuote(agedStatus, '12.03');
    sendQuote('4', '10:31:25', '12.04');
    expectQuote(serverStatus, '12.04');
    expect(qc.getQueryData<TodayResponse>(qk.today)?.server_time).toBe(clock.server_time);
    expect(qc.getQueryData<QuoteItem>(quoteKey)?.data_as_of).toBe('2026-11-02T10:31:25+08:00');
  });

  it.each([
    { snapshotDate: '2026-10-31', session: 'closed', tradeDate: '2026-10-30' },
    { snapshotDate: '2026-10-31', session: 'non_trading_day', tradeDate: '2026-10-30' },
    { snapshotDate: '2026-11-01', session: 'closed', tradeDate: '2026-11-01' },
    { snapshotDate: '2026-11-01', session: 'non_trading_day', tradeDate: '2026-10-30' },
  ] as const)('闭市快照 $snapshotDate（$session）跨日按周末或周一时段计龄', ({ snapshotDate, session, tradeDate }) => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((item) => item.quote)!;
    const close = snapshotDate === '2026-10-31' ? '2026-10-30T15:00:00+08:00' : null;
    const before = { ...row, quote: close ? { ...row.quote!, t: close } : null, data_status: 'fresh' as const };
    const clock = { server_time: `${snapshotDate}T18:00:00+08:00`, trade_date: tradeDate, session, stale_threshold_s: 30 };
    const terminalKey = qk.terminal('all');
    const quoteKey = mk.quote(row.security_code);
    qc.setQueryData(terminalKey, { ...clock, rows: [before] });
    qc.setQueryData(qk.today, { ...clock, focus: { items: [before] } });
    qc.setQueryData<QuoteItem>(quoteKey, { ...STALE_QUOTE_EXAMPLE.item, security_code: row.security_code, t: close, data_status: 'fresh' });

    const heartbeat = (at: string) => applyStreamEvent(qc, { id: null, type: 'heartbeat', data: { at } });
    const sendQuote = (t: string) => {
      const event = quoteEvent(row.security_code);
      event.data.items[0].t = event.data.data_as_of = t;
      applyStreamEvent(qc, event);
    };
    const expectQuote = (t: string, data_status: QuoteItem['data_status']) => {
      expect(qc.getQueryData<TerminalResponse>(terminalKey)!.rows[0]).toMatchObject({ quote: { t }, data_status });
      expect(qc.getQueryData<TodayResponse>(qk.today)!.focus.items[0]).toMatchObject({ quote: { t }, data_status });
      expect(qc.getQueryData<QuoteItem>(quoteKey)).toMatchObject({ t, data_status });
    };

    heartbeat(`${snapshotDate}T18:00:30+08:00`);
    if (close) {
      expectQuote(close, 'fresh');
      for (const time of ['00:00:05', '12:00:00', '18:00:00']) {
        heartbeat(`2026-11-01T${time}+08:00`);
        expectQuote(close, 'fresh');
      }
    }
    heartbeat('2026-11-02T10:31:00+08:00');
    sendQuote('2026-11-02T10:30:10+08:00');
    expectQuote('2026-11-02T10:30:10+08:00', 'stale');
    sendQuote('2026-11-02T10:30:55+08:00');
    expectQuote('2026-11-02T10:30:55+08:00', 'fresh');

    heartbeat('2026-11-02T12:00:00+08:00');
    expectQuote('2026-11-02T10:30:55+08:00', 'stale');
    sendQuote('2026-11-02T11:29:50+08:00');
    expectQuote('2026-11-02T11:29:50+08:00', 'fresh');
    expect(qc.getQueryData(terminalKey)).toMatchObject(clock);
    expect(qc.getQueryData(qk.today)).toMatchObject(clock);
  });

  it.each([
    {
      name: '周四收盘在周五过期后，周末心跳仍标 stale',
      snapshotDate: '2026-10-29', tradeDate: '2026-10-29', session: 'closed',
      observations: [
        ['2026-10-30T10:31:00+08:00', 'stale'],
        ['2026-10-31T00:00:05+08:00', 'stale'],
        ['2026-11-01T00:00:05+08:00', 'stale'],
      ],
    },
    {
      name: '周六非交易日快照的周五收盘到下周六标 stale',
      snapshotDate: '2026-10-31', tradeDate: '2026-10-30', session: 'non_trading_day',
      observations: [['2026-11-07T00:00:05+08:00', 'stale']],
    },
    {
      name: '跨年周六的心跳保留前一天周五收盘为 fresh',
      snapshotDate: '2021-12-31', tradeDate: '2021-12-31', session: 'closed',
      observations: [['2022-01-01T00:00:05+08:00', 'fresh']],
    },
  ] as const)('$name', ({ snapshotDate, tradeDate, session, observations }) => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((item) => item.quote)!;
    const t = `${tradeDate}T15:00:00+08:00`;
    const before = { ...row, quote: { ...row.quote!, t }, data_status: 'fresh' as const };
    const clock = { server_time: `${snapshotDate}T18:00:00+08:00`, trade_date: tradeDate, session, stale_threshold_s: 30 };
    const terminalKey = qk.terminal('all');
    const quoteKey = mk.quote(row.security_code);
    qc.setQueryData(terminalKey, { ...clock, rows: [before] });
    qc.setQueryData(qk.today, { ...clock, focus: { items: [before] } });
    qc.setQueryData<QuoteItem>(quoteKey, { ...STALE_QUOTE_EXAMPLE.item, security_code: row.security_code, t, data_status: 'fresh' });

    for (const [at, data_status] of [[`${snapshotDate}T18:00:30+08:00`, 'fresh'], ...observations] as const) {
      applyStreamEvent(qc, { id: null, type: 'heartbeat', data: { at } });
      expect(qc.getQueryData<TerminalResponse>(terminalKey)!.rows[0]).toMatchObject({ quote: { t }, data_status });
      expect(qc.getQueryData<TodayResponse>(qk.today)!.focus.items[0]).toMatchObject({ quote: { t }, data_status });
      expect(qc.getQueryData<QuoteItem>(quoteKey)).toMatchObject({ t, data_status });
    }
  });

  it('/today 条件补读收到 304 时保留按 t 更新的 SSE 行情', async () => {
    const fixture = await (await fetch('/api/v1/today')).json() as TodayResponse;
    const row = fixture.focus.items.find((item) => item.quote)!;
    const code = row.security_code;
    const original = { ...row.quote!, t: '2026-11-02T10:30:50+08:00' };
    const snapshot: TodayResponse = {
      ...fixture, server_time: '2026-11-02T10:31:00+08:00', trade_date: '2026-11-02', session: 'morning',
      focus: { items: [{ ...row, quote: original, data_status: 'fresh' }], more: false },
    };
    const etag = 'W/"today-reconnect"';
    const seen: (string | null)[] = [];
    server.use(http.get('/api/v1/today', ({ request }) => {
      const match = request.headers.get('If-None-Match');
      seen.push(match);
      if (match === etag) return new HttpResponse(null, { status: 304, headers: { ETag: etag, Date: 'Mon, 02 Nov 2026 02:31:40 GMT' } });
      return HttpResponse.json(snapshot, { headers: { ETag: etag } });
    }));
    const qc = new QueryClient();
    const view = renderHook(useToday, { wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider> });
    await waitFor(() => expect(view.result.current.data?.focus.items[0].quote).toEqual(original));
    const event = quoteEvent(code);
    const t = '2026-11-02T10:30:55+08:00';
    event.data.items[0].t = event.data.data_as_of = t;
    act(() => applyStreamEvent(qc, event));
    expect(qc.getQueryData<TodayResponse>(qk.today)?.focus.items[0]).toMatchObject({ quote: { t, price: '12.34' }, data_status: 'fresh' });

    await act(() => resyncAfterReconnect(qc));
    await waitFor(() => expect(view.result.current.isFetching).toBe(false));
    expect(seen).toEqual([null, etag]);
    const updated = qc.getQueryData<TodayResponse>(qk.today);
    expect(updated?.focus.items[0]).toMatchObject({ quote: { t, price: '12.34' }, data_status: 'stale' });
    expect(updated?.server_time).toBe(snapshot.server_time);
  });

  it('按 #387 时段表使用 30 秒 stale_threshold_s', () => {
    expect(isQuoteStale('2026-11-02T10:30:31+08:00', { now: '2026-11-02T10:31:00+08:00', session: 'morning', staleThresholdS: 30 })).toBe(false);
    expect(isQuoteStale('2026-11-02T10:30:00+08:00', { now: '2026-11-02T10:31:00+08:00', session: 'morning', staleThresholdS: 30 })).toBe(true);
    expect(isQuoteStale('2026-11-02T11:29:00+08:00', { now: '2026-11-02T12:30:00+08:00', session: 'lunch_break', staleThresholdS: 30 })).toBe(true);
    expect(isQuoteStale('2026-11-02T15:00:00+08:00', { now: '2026-11-02T15:00:20+08:00', session: 'closed', staleThresholdS: 30 })).toBe(false);
    expect(isQuoteStale('2026-10-30T15:00:00+08:00', { now: '2026-11-02T09:20:00+08:00', session: 'call_auction', tradeDate: '2026-10-30', staleThresholdS: 30 })).toBe(false);
    expect(isQuoteStale('2026-10-30T15:00:00+08:00', { now: '2026-11-02T09:00:00+08:00', session: 'pre_open', tradeDate: '2026-10-30', staleThresholdS: 30 })).toBe(false);
    expect(isQuoteStale('2026-09-30T14:59:29+08:00', { now: '2026-10-05T09:00:00+08:00', session: 'non_trading_day', tradeDate: '2026-09-30', staleThresholdS: 30 })).toBe(true);
    expect(isQuoteStale('2026-09-30T14:59:30+08:00', { now: '2026-10-05T09:00:00+08:00', session: 'non_trading_day', tradeDate: '2026-09-30', staleThresholdS: 30 })).toBe(false);
    expect(isQuoteStale('2026-09-30T15:00:00+08:00', { now: '2026-10-05T09:00:00+08:00', session: 'non_trading_day', tradeDate: '2026-09-30', staleThresholdS: 30 })).toBe(false);
    expect(isQuoteStale('2026-09-30T00:00:00+08:00', { now: '2026-10-05T09:00:00+08:00', session: 'non_trading_day', tradeDate: '2026-09-30', staleThresholdS: 30 })).toBe(true);
    expect(isQuoteStale('2026-09-28T15:00:00+08:00', { now: '2026-10-05T09:00:00+08:00', session: 'non_trading_day', tradeDate: '2026-09-30', staleThresholdS: 30 })).toBe(true);
    expect(isQuoteStale('2026-11-02T09:00:00+08:00', { now: '2026-11-02T09:31:00+08:00', session: 'pre_open', tradeDate: '2026-11-02', staleThresholdS: 30 })).toBe(true);
    expect(isQuoteStale('2026-11-02T09:15:00+08:00', { now: '2026-11-02T09:46:00+08:00', session: 'call_auction', tradeDate: '2026-11-02', staleThresholdS: 30 })).toBe(true);
  });

  it('显式传入 45 秒阈值时，仅超过边界才标过期', () => {
    const freshness = { now: '2026-11-02T10:31:00+08:00', session: 'morning', staleThresholdS: 45 };
    expect(isQuoteStale('2026-11-02T10:30:15+08:00', freshness)).toBe(false);
    expect(isQuoteStale('2026-11-02T10:30:14+08:00', freshness)).toBe(true);
  });

  it('盘前快照交易日等于观察日时，盘前同日行情以观察时点计龄', () => {
    expect(isQuoteStale('2026-11-02T08:59:55+08:00', {
      now: '2026-11-02T09:00:00+08:00', session: 'pre_open', tradeDate: '2026-11-02', staleThresholdS: 30,
    })).toBe(false);
  });

  it.each([
    ['pre_open', '2026-10-08T09:00:00+08:00'],
    ['call_auction', '2026-10-08T09:20:00+08:00'],
  ] as const)('%s 跨假期按快照交易日比较，缺少上一开市日时按 now 计龄', (session, now) => {
    const priorDay = { now, session, tradeDate: '2026-09-30', staleThresholdS: 30 };
    expect(isQuoteStale('2026-09-28T15:00:00+08:00', priorDay)).toBe(true);
    expect(isQuoteStale('2026-09-30T00:00:00+08:00', priorDay)).toBe(true);
    expect(isQuoteStale('2026-09-30T15:00:00+08:00', priorDay)).toBe(false);

    const currentDay = { now, session, tradeDate: '2026-10-08', staleThresholdS: 30 };
    expect(isQuoteStale('2026-09-28T15:00:00+08:00', currentDay)).toBe(true);
    expect(isQuoteStale('2026-09-30T15:00:00+08:00', currentDay)).toBe(true);
    expect(isQuoteStale('2026-09-30T15:00:00+08:00', { now, session, staleThresholdS: 30 })).toBe(true);
  });

  it('盘前快照的无效日期不得被归一化成收盘参考日', () => {
    expect(isQuoteStale('2026-03-02T15:00:00+08:00', {
      now: '2026-03-03T09:00:00+08:00', session: 'pre_open', tradeDate: '2026-02-30', staleThresholdS: 30,
    })).toBe(true);
  });

  it.each([
    { tradeDate: '2026-10-08', time: '2026-09-25T15:00:00+08:00', status: 'stale' },
    { tradeDate: '2026-09-30', time: '2026-09-25T15:00:00+08:00', status: 'stale' },
    { tradeDate: '2026-09-30', time: '2026-09-30T15:00:00+08:00', status: 'fresh' },
  ] as const)('盘前 SSE 快照交易日 $tradeDate，行情 $time 更新为 $status', ({ tradeDate, time, status }) => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((item) => item.quote)!;
    const serverTime = '2026-10-08T09:00:00+08:00';
    const before = { ...row, quote: null, data_status: 'fresh' as const };
    const snapshot = {
      account_id: null, server_time: serverTime, trade_date: tradeDate, session: 'pre_open', stale_threshold_s: 30,
      account: null, rows: [before], truncated: false, unread_notifications: 0,
    } satisfies TerminalResponse;
    qc.setQueryData<TerminalResponse>(['terminal', 'all'], snapshot);
    qc.setQueryData<TodayResponse>(['today'], {
      server_time: serverTime, trade_date: tradeDate, session: snapshot.session, stale_threshold_s: snapshot.stale_threshold_s,
      focus: { items: [before], more: false },
    } as unknown as TodayResponse);
    qc.setQueryData<QuoteItem>(['quotes', row.security_code], { ...STALE_QUOTE_EXAMPLE.item, t: null, data_status: 'fresh' });

    const event = quoteEvent(row.security_code);
    event.data.items[0].t = time;
    event.data.data_as_of = time;
    applyStreamEvent(qc, event);

    expect(qc.getQueryData<TerminalResponse>(['terminal', 'all'])!.rows[0]).toMatchObject({ data_status: status, quote: { t: time } });
    expect(qc.getQueryData<TodayResponse>(['today'])!.focus.items[0]).toMatchObject({ data_status: status, quote: { t: time } });
    expect(qc.getQueryData<QuoteItem>(['quotes', row.security_code])).toMatchObject({ data_status: status, t: time });
  });

  it('/quotes 条件读取返回 304，复用 ETag', async () => {
    const first = await fetch('/api/v1/quotes?codes=600000.SH');
    const etag = first.headers.get('ETag');
    expect(etag).toBeTruthy();
    const second = await fetch('/api/v1/quotes?codes=600000.SH', { headers: { 'If-None-Match': etag! } });
    expect(second.status).toBe(304);
  });

  it('delivers an opened stream quote to terminal and mounted /quotes cache', async () => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((item) => item.quote)!;
    qc.setQueryData<TerminalResponse>(['terminal', 'all'], { rows: [row] } as unknown as TerminalResponse);
    Object.assign(streamConfig, { enabled: true, retryMs: 20, maxRetryMs: 80, idleTimeoutMs: 2_000 });

    function Consumer() {
      const quote = useQuote(row.security_code);
      const status = useStreamStatus();
      return <div data-testid="stream-state" data-state={status}>{quote.data?.price ?? 'loading'}</div>;
    }

    render(<AppProviders client={qc}><StreamProvider><Consumer /></StreamProvider></AppProviders>);
    await waitFor(() => expect(screen.getByTestId('stream-state')).toHaveAttribute('data-state', 'open'));
    await waitFor(() => expect(streamConnectionCount()).toBe(1));
    act(() => void pushStreamEvent('quote', quoteEvent(row.security_code).data));
    await waitFor(() => expect(screen.getByTestId('stream-state')).toHaveTextContent('12.34'));
    expect(qc.getQueryData<TerminalResponse>(['terminal', 'all'])!.rows[0].quote).toMatchObject({ price: '12.34', amount: '5678' });
    expect(qc.getQueryData<Record<string, unknown>>(['quotes', row.security_code])).not.toHaveProperty('source');
    expect(qc.getQueryData<Record<string, unknown>>(['quotes', row.security_code])).not.toHaveProperty('basis');
  });

  it('useQuote 固定每 15 秒轮询，与推送状态无关', () => {
    for (const polling of [false, true]) {
      const qc = new QueryClient();
      const view = renderHook(() => useQuote('600000.SH'), {
        wrapper: ({ children }) => <StreamPollingContext.Provider value={polling}><QueryClientProvider client={qc}>{children}</QueryClientProvider></StreamPollingContext.Provider>,
      });
      expect(qc.getQueryCache().find({ queryKey: mk.quote('600000.SH') })!.observers[0].options.refetchInterval).toBe(15_000);
      view.unmount();
    }
  });

  it('useQuote 的后续读取带 If-None-Match 并接受 304', async () => {
    const seen: (string | null)[] = [];
    const item = STALE_QUOTE_EXAMPLE.item;
    server.use(http.get('/api/v1/quotes', ({ request }) => {
      const inm = request.headers.get('If-None-Match');
      seen.push(inm);
      if (inm === 'W/"quote-test"') return new HttpResponse(null, { status: 304, headers: { ETag: 'W/"quote-test"' } });
      return HttpResponse.json({ items: [item] }, { headers: { ETag: 'W/"quote-test"' } });
    }));
    const qc = new QueryClient();
    const view = renderHook(() => useQuote(item.security_code), { wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider> });
    await waitFor(() => expect(view.result.current.data?.security_code).toBe(item.security_code));
    await qc.refetchQueries({ queryKey: mk.quote(item.security_code) });
    expect(seen).toEqual([null, 'W/"quote-test"']);
    expect(view.result.current.data?.price).toBe(item.price);
    view.unmount();
  });
  it('FE-1 聚合快照缺 stale_threshold_s 时聚合行按 stale，个股缓存不回退常数、保留服务端状态', () => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((item) => item.quote)!;
    const t = '2026-11-02T10:30:50+08:00';
    const clock = { server_time: '2026-11-02T10:31:00+08:00', trade_date: '2026-11-02', session: 'morning' };
    const before = { ...row, quote: { ...row.quote!, t }, data_status: 'fresh' as const };
    qc.setQueryData(qk.terminal('all'), { ...clock, rows: [before] });
    const quoteKey = mk.quote(row.security_code);
    qc.setQueryData<QuoteItem>(quoteKey, { ...STALE_QUOTE_EXAMPLE.item, security_code: row.security_code, t, data_status: 'fresh' });

    applyStreamEvent(qc, { id: null, type: 'heartbeat', data: { at: '2026-11-02T10:31:05+08:00' } });
    expect(qc.getQueryData<TerminalResponse>(qk.terminal('all'))!.rows[0].data_status).toBe('stale');
    expect(qc.getQueryData<QuoteItem>(quoteKey)!.data_status).toBe('fresh');

    const event = quoteEvent(row.security_code);
    event.data.items[0].t = event.data.data_as_of = '2026-11-02T10:31:04+08:00';
    applyStreamEvent(qc, event);
    expect(qc.getQueryData<TerminalResponse>(qk.terminal('all'))!.rows[0]).toMatchObject({ data_status: 'stale', quote: { price: '12.34' } });
    expect(qc.getQueryData<QuoteItem>(quoteKey)).toMatchObject({ data_status: 'fresh', price: '12.34', t: '2026-11-02T10:31:04+08:00' });
  });

  it('FE-1 个股缓存在聚合快照带阈值时按该阈值计龄', () => {
    const qc = new QueryClient();
    const row = TERMINAL_ROWS.find((item) => item.quote)!;
    const t = '2026-11-02T10:30:50+08:00';
    const clock = { server_time: '2026-11-02T10:31:00+08:00', trade_date: '2026-11-02', session: 'morning', stale_threshold_s: 10 };
    qc.setQueryData(qk.terminal('all'), { ...clock, rows: [{ ...row, quote: { ...row.quote!, t }, data_status: 'fresh' as const }] });
    const quoteKey = mk.quote(row.security_code);
    qc.setQueryData<QuoteItem>(quoteKey, { ...STALE_QUOTE_EXAMPLE.item, security_code: row.security_code, t, data_status: 'fresh' });

    applyStreamEvent(qc, { id: null, type: 'heartbeat', data: { at: '2026-11-02T10:31:00+08:00' } });
    expect(qc.getQueryData<QuoteItem>(quoteKey)!.data_status).toBe('fresh');
    applyStreamEvent(qc, { id: null, type: 'heartbeat', data: { at: '2026-11-02T10:31:00.001+08:00' } });
    expect(qc.getQueryData<QuoteItem>(quoteKey)!.data_status).toBe('stale');
    expect(qc.getQueryData<TerminalResponse>(qk.terminal('all'))!.rows[0].data_status).toBe('stale');
  });
});

describe('T-F82 fallback status', () => {
  function renderFallback(status: string, polling: boolean, path?: '/terminal' | '/today') {
    return render(
      <StreamStatusContext.Provider value={status as never}>
        <StreamPollingContext.Provider value={polling}><QuoteStreamFallback {...(path ? { path } : {})} /></StreamPollingContext.Provider>
      </StreamStatusContext.Provider>,
    );
  }

  it.each(['/terminal', '/today'] as const)('显示 %s 回退轮询和状态属性', (path) => {
    renderFallback('closed', true, path);
    expect(screen.getByTestId('quote-stream-fallback')).toHaveTextContent(`实时推送已断开，已回退 ${path} 轮询`);
    expect(screen.getByTestId('quote-stream-fallback')).toHaveAttribute('data-state', 'closed');
    expect(screen.getByTestId('quote-stream-fallback')).toHaveAttribute('data-polling', 'true');
  });

  it('个股页省略 path 时不显示 /quotes 来源', () => {
    renderFallback('closed', true);
    expect(screen.getByTestId('quote-stream-fallback')).toHaveTextContent('实时推送已断开');
    expect(screen.getByTestId('quote-stream-fallback')).not.toHaveTextContent('/quotes');
  });

  it('仅重连且尚未轮询时显示重连文案', () => {
    renderFallback('retrying', false, '/terminal');
    expect(screen.getByTestId('quote-stream-fallback')).toHaveTextContent('实时推送已断开，正在重连');
  });

  it('未启用推送且轮询开启时不显示断线提示', () => {
    renderFallback('off', true, '/terminal');
    expect(screen.queryByTestId('quote-stream-fallback')).not.toBeInTheDocument();
  });

  it.each(['unknown', '__proto__', 'constructor'])('状态 %s 显示未知', (status) => {
    renderFallback(status, true, '/terminal');
    expect(screen.getByTestId('quote-stream-fallback')).toHaveTextContent('未知');
  });

  it.each(['__proto__', 'constructor'])('path %s 不当成合法回退路径', (path) => {
    renderFallback('closed', true, path as '/terminal');
    expect(screen.getByTestId('quote-stream-fallback')).toHaveTextContent('实时推送已断开');
    expect(screen.getByTestId('quote-stream-fallback')).not.toHaveTextContent('轮询');
  });
});

function renderStockQuote(item: QuoteItem) {
  server.use(http.get('/api/v1/quotes', () => HttpResponse.json({ items: [item] })));
  render(<AppProviders client={makeQueryClient(true)}><MemoryRouter initialEntries={['/stocks/688001.SH']}>
    <Routes><Route path="/stocks/:code" element={<StockPage />} /></Routes>
  </MemoryRouter></AppProviders>);
}

function quoteWithExtraFields(overrides: Partial<QuoteItem>): QuoteItem {
  const quote: Record<string, unknown> = { ...STALE_QUOTE_EXAMPLE.item, ...overrides };
  for (const key of ['source', 'basis', '__proto__', 'constructor', 'unknown', 'close']) {
    Object.defineProperty(quote, key, { value: '示例来源字段', enumerable: true, configurable: true });
  }
  return quote as unknown as QuoteItem;
}

describe('T-F82 行情展示口径', () => {
  it('M1206-RT-02 两个已打开的个股页显示各自的价格和截至时点，重放旧帧后保持原值', async () => {
    const quotes = [
      { security_code: '999991.SH', name: '虚构证券甲', price: '12.34', t: '2026-11-02T10:30:10+08:00', shownAt: '2026-11-02 10:30:10' },
      { security_code: '999992.SH', name: '虚构证券乙', price: '23.45', t: '2026-11-02T10:30:20+08:00', shownAt: '2026-11-02 10:30:20' },
    ];
    const before = '2026-11-02T09:59:00+08:00';
    const qc = makeQueryClient(true);
    server.use(
      http.get('/api/v1/securities/:code', ({ params }) => {
        const quote = quotes.find(({ security_code }) => security_code === params.code);
        if (!quote) return new HttpResponse(null, { status: 404 });
        const profile = {
          security_code: quote.security_code, name: quote.name, type: 'stock', exchange: 'SH',
          board: null, list_date: null, list_date_basis: null, delist_date: null,
          listing_status: 'listed', risk_flag: null, former_names: [], code_history: [],
          master_as_of: before, attribution: '合成测试夹具', industry: null, concepts: [],
          total_shares: null, float_shares: null, suspended: false, sources: [],
          data_status: 'fresh', data_as_of: before, gaps: [],
        } satisfies SecurityProfile;
        return HttpResponse.json(profile);
      }),
      http.get('/api/v1/quotes', () => HttpResponse.json({
        items: quotes.map(({ security_code, name }): QuoteItem => ({
          security_code, name, price: '10.00', change_pct: null, volume: null, amount: null,
          t: before, data_as_of: before, data_status: 'stale', gaps: [],
        })),
      })),
    );
    render(<AppProviders client={qc}>
      {quotes.map(({ security_code }) => (
        <section key={security_code} aria-label={security_code}>
          <MemoryRouter initialEntries={[`/stocks/${security_code}`]}>
            <Routes><Route path="/stocks/:code" element={<StockPage />} /></Routes>
          </MemoryRouter>
        </section>
      ))}
    </AppProviders>);

    const pages = quotes.map(({ security_code }) => within(screen.getByRole('region', { name: security_code })));
    for (const page of pages) {
      expect(await page.findByText('10.00', { exact: true })).toBeVisible();
      expect(page.getByTestId('quote-gap-note')).toHaveTextContent('截至 2026-11-02 09:59');
    }
    const items = quotes.map(({ security_code, name, price, t }) => ({
      security_code, name, price, t, change_pct: '1.25', amount: '2300',
    }));
    const expectCurrentDisplay = () => {
      for (const [index, { price, shownAt }] of quotes.entries()) {
        const header = within(pages[index].getByTestId('stock-head'));
        expect(header.getByText(price, { exact: true })).toBeVisible();
        expect(header.getByText(shownAt, { exact: true })).toBeVisible();
        expect(header.getByTestId('quote-gap-note')).toHaveTextContent(`数据已过期（截至 ${shownAt}）`);
      }
    };
    act(() => applyStreamEvent(qc, { id: '2', type: 'quote', data: { items, data_as_of: items[0].t } }));
    await waitFor(expectCurrentDisplay);

    const oldTime = '2026-11-02T10:29:00+08:00';
    const oldItems = items.map((item) => ({ ...item, price: '9.00', t: oldTime }));
    await act(async () => applyStreamEvent(qc, { id: '1', type: 'quote', data: { items: oldItems, data_as_of: oldTime } }));
    for (const { security_code, price, t } of items) {
      expect(qc.getQueryData(mk.quote(security_code))).toMatchObject({ price, t, data_as_of: t });
    }
    expectCurrentDisplay();
  });

  it('fresh 且有 t 时不显示收盘价标签，行上的来源字段不参与展示', async () => {
    renderStockQuote(quoteWithExtraFields({ data_status: 'fresh', t: '2026-11-02T10:41:00+08:00', data_as_of: '2026-11-02T10:41:01+08:00' }));
    const head = await screen.findByTestId('stock-head');
    expect(within(head).queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
    expect(head).not.toHaveTextContent('示例来源字段');
    expect(head).not.toHaveTextContent('source');
    expect(head).not.toHaveTextContent('basis');
  });

  it('stale 且 t 为北京时间 15:00 时显示收盘价标签', async () => {
    renderStockQuote(quoteWithExtraFields({ data_status: 'stale', t: '2026-10-30T15:00:00+08:00', data_as_of: '2026-11-02T08:20:00+08:00' }));
    expect(await screen.findByTestId('quote-stale-tag')).toHaveTextContent('收盘价·10-30');
  });

  it('unavailable 不展示旧价', async () => {
    renderStockQuote(quoteWithExtraFields({ data_status: 'unavailable', price: '86.90', change_pct: '-1.81', t: '2026-10-30T15:00:00+08:00', data_as_of: null,
      gaps: [{ key: 'quotes', reason: 'data_licence_unavailable', message: '本人数据证书不可用' }] }));
    const head = await screen.findByTestId('stock-head');
    await waitFor(() => expect(head.querySelector('.q-price')).not.toBeNull());
    expect(head.querySelector('.q-price')).toHaveTextContent('—');
    expect(head).not.toHaveTextContent('86.90');
    expect(head).not.toHaveTextContent('-1.81%');
    expect(within(head).queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
  });
});

describe('G-REVIEW-573 裁定 1/3：个股无有效阈值时保留服务端状态', () => {
  const row = TERMINAL_ROWS.find((item) => item.quote)!;
  const quoteT = '2026-11-02T10:30:00+08:00';
  const heartbeatAt = '2026-11-02T10:31:20+08:00';

  function seedFreshQuote(qc: QueryClient) {
    qc.setQueryData<QuoteItem>(['quotes', row.security_code], {
      ...STALE_QUOTE_EXAMPLE.item,
      security_code: row.security_code,
      t: quoteT,
      data_status: 'fresh',
    });
  }

  function todaySnapshot(threshold?: unknown) {
    const snapshot: Record<string, unknown> = {
      account_id: null,
      server_time: '2026-11-02T10:31:00+08:00',
      trade_date: '2026-11-02',
      session: 'morning',
      market: { regime: null, regime_position_range: null, data_status: 'fresh' },
      focus: { items: [], more: false },
      pending_plan_drafts: { items: [], more: false },
      released_reasons: { items: [], more: false },
      risk_flags: { items: [], more: false },
      invalidations_today: { items: [], more: false },
      daily_report: { date: '2026-11-02', status: 'not_yet' },
      reconciliation: { status: 'not_started', as_of: null, diff_count: 0, important_count: 0 },
      unread_notifications: 0,
      alerts: { items: [], more: false },
      plan_triggers: { items: [], more: false },
      data_gaps: { items: [], more: false },
      evidence: [],
    };
    if (threshold !== undefined) snapshot.stale_threshold_s = threshold;
    return snapshot as unknown as TodayResponse;
  }

  it('裁定1：无任何聚合快照时，心跳后仍保留服务端 fresh', () => {
    const qc = makeQueryClient(true);
    seedFreshQuote(qc);
    applyStreamEvent(qc, { id: '1', type: 'heartbeat', data: { at: heartbeatAt } });
    expect(qc.getQueryData<QuoteItem>(['quotes', row.security_code])).toMatchObject({ data_status: 'fresh' });
  });

  it('裁定1：只有 Today 快照且未带阈值时，心跳后仍保留服务端 fresh', () => {
    const qc = makeQueryClient(true);
    qc.setQueryData<TodayResponse>(['today'], todaySnapshot());
    seedFreshQuote(qc);
    applyStreamEvent(qc, { id: '1', type: 'heartbeat', data: { at: heartbeatAt } });
    expect(qc.getQueryData<QuoteItem>(['quotes', row.security_code])).toMatchObject({ data_status: 'fresh' });
  });

  it.each([0, -1, 0.5, 1.5, Number.NaN, Number.POSITIVE_INFINITY, '30'])(
    '裁定1+3：快照阈值 %s 无效时，心跳后仍保留服务端 fresh',
    (threshold) => {
      const qc = makeQueryClient(true);
      qc.setQueryData<TodayResponse>(['today'], todaySnapshot(threshold));
      seedFreshQuote(qc);
      applyStreamEvent(qc, { id: '1', type: 'heartbeat', data: { at: heartbeatAt } });
      expect(qc.getQueryData<QuoteItem>(['quotes', row.security_code])).toMatchObject({ data_status: 'fresh' });
    },
  );
});

describe('G-REVIEW-573：Today 快照阈值与个股心跳计龄', () => {
  const tradeDate = '2026-11-02';
  const quoteAt = `${tradeDate}T10:30:00+08:00`;
  const securityCode = '999993.SH';
  const quoteKey = mk.quote(securityCode);

  function seedCaches(qc: QueryClient, threshold: number | null) {
    qc.setQueryData<TodayResponse>(qk.today, {
      account_id: null,
      server_time: quoteAt,
      trade_date: tradeDate,
      session: 'morning',
      stale_threshold_s: threshold,
      market: { regime: null, regime_position_range: null, data_status: 'fresh' },
      focus: { items: [], more: false },
      pending_plan_drafts: { items: [], more: false },
      released_reasons: { items: [], more: false },
      risk_flags: { items: [], more: false },
      invalidations_today: { items: [], more: false },
      daily_report: { date: tradeDate, status: 'not_yet' },
      reconciliation: { status: 'not_imported', as_of: null, diff_count: 0, important_count: 0 },
      unread_notifications: 0,
      alerts: { items: [], more: false },
      plan_triggers: { items: [], more: false },
      data_gaps: { items: [], more: false },
      evidence: [],
    });
    qc.setQueryData<QuoteItem>(quoteKey, {
      security_code: securityCode,
      name: '虚构证券',
      price: '12.34',
      change_pct: '1.20',
      volume: '100',
      amount: '1234.00',
      t: quoteAt,
      data_as_of: quoteAt,
      data_status: 'fresh',
      gaps: [],
    });
  }

  it('Today 阈值为 null 时，心跳后个股仍保留服务端 fresh', () => {
    const qc = makeQueryClient(true);
    seedCaches(qc, null);

    applyStreamEvent(qc, { id: '1', type: 'heartbeat', data: { at: `${tradeDate}T10:31:00+08:00` } });

    expect(qc.getQueryData<QuoteItem>(quoteKey)?.data_status).toBe('fresh');
  });

  it('Today 阈值为 1 时，个股报价满 1 秒仍 fresh，再过 1ms 变 stale', () => {
    const qc = makeQueryClient(true);
    seedCaches(qc, 1);

    applyStreamEvent(qc, { id: '1', type: 'heartbeat', data: { at: `${tradeDate}T10:30:01+08:00` } });
    expect(qc.getQueryData<QuoteItem>(quoteKey)?.data_status).toBe('fresh');

    applyStreamEvent(qc, { id: '2', type: 'heartbeat', data: { at: `${tradeDate}T10:30:01.001+08:00` } });
    expect(qc.getQueryData<QuoteItem>(quoteKey)?.data_status).toBe('stale');
  });
});
