import { act, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter, Route, Routes } from 'react-router';
import { mk } from '../api/marketQueries';
import type { SecurityProfile } from '../api/marketTypes';
import { qk } from '../api/queries';
import type { QuoteItem, TerminalResponse, TerminalRow } from '../api/types';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
import { applyStreamEvent } from '../app/streamEvents';
import { terminalQuoteDisplay } from '../features/terminal/terminalQuoteDisplay';
import { mockLoginAs } from '../mocks/session';
import { server } from '../mocks/server';
import { StockPage } from './stock/StockPage';

vi.mock('../components/charts/KlineChart', () => ({ KlineChart: () => <div /> }));
vi.mock('../components/charts/IntradayChart', () => ({ IntradayChart: () => <div /> }));
vi.mock('../components/charts/FundFlowChart', () => ({ FundFlowChart: () => <div /> }));

const code = '999991.SH';
const t = '2026-11-02T15:00:10+08:00';
const close = '2026-11-02T15:00:00+08:00';
const preOpen = '2026-11-03T08:30:00+08:00';
const afterClose = '2026-11-02T17:20:00+08:00';
const profile: SecurityProfile = {
  security_code: code, name: '虚构证券甲', type: 'stock', exchange: 'SH',
  board: null, list_date: null, list_date_basis: null, delist_date: null,
  listing_status: 'listed', risk_flag: null, former_names: [], code_history: [],
  master_as_of: t, attribution: '合成测试夹具', industry: null, concepts: [],
  total_shares: null, float_shares: null, suspended: false, sources: [],
  data_status: 'fresh', data_as_of: t, gaps: [],
};

async function openStock(at: string, wallClock: string, withGap: boolean) {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date(wallClock));
  mockLoginAs('demo_user');
  const queryClient = makeQueryClient(true);
  const initial = {
    security_code: code, name: profile.name, price: '10.10', change_pct: '0.1', amount: '150', volume: '500',
    t: at, data_as_of: at, data_status: 'stale', closing_snapshot_at: at,
    gaps: withGap ? [{
      key: 'quotes.close_pending', reason: 'not_yet_published',
      message: '盘后报价／待日线终值 2026-11-02 15:00:10（北京时间）',
    }] : [],
  } satisfies QuoteItem & { closing_snapshot_at: string };
  server.use(
    http.get('/api/v1/securities/' + code, () => HttpResponse.json(profile)),
    http.get('/api/v1/quotes', () => HttpResponse.json({ items: [initial] })),
  );
  render(<AppProviders client={queryClient}>
    <MemoryRouter initialEntries={['/stocks/' + code]}>
      <Routes><Route path="/stocks/:code" element={<StockPage />} /></Routes>
    </MemoryRouter>
  </AppProviders>);
  const head = within(await screen.findByTestId('stock-head'));
  expect(await head.findByText('10.10', { exact: true })).toBeVisible();
  const change = async (newTime: string) => {
    const item = { security_code: code, name: profile.name, price: '11.11', change_pct: '0.1', amount: '150', t: newTime };
    act(() => applyStreamEvent(queryClient, { id: '1', type: 'quote', data: { items: [item], data_as_of: newTime } }));
    await waitFor(() => expect(head.getByText('11.11', { exact: true })).toBeVisible());
    return queryClient.getQueryData<QuoteItem>(mk.quote(code))!;
  };
  return { head, change };
}

describe.each([
  ['盘前', preOpen, 'pre_open', '2026-11-03'],
  ['收盘后', afterClose, 'closed', '2026-11-02'],
] as const)('r5 %s清签', (_label, wallClock, session, date) => {
  it.each([
    ['变价', t], ['变价并变时点', '2026-11-02T15:00:11+08:00'],
  ])('聚合 %s 后从两个缓存移除证据，徽标时点同步', (_label, newTime) => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(wallClock));
    const client = makeQueryClient(true);
    const row: TerminalRow = {
      security_code: code, name: profile.name, security_type: 'stock', in_watchlist: true, focus: true,
      holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null, data_status: 'stale',
      data_as_of: t, quote: { price: '10.10', change_pct: '0.1', amount: '150', t, closing_snapshot_at: t },
    };
    const terminal: TerminalResponse = {
      account_id: 'fictional-r5', server_time: wallClock, trade_date: date, session,
      stale_threshold_s: 30, account: null, rows: [row], truncated: false, unread_notifications: 0,
    };
    const freshness = { now: new Date(), session, tradeDate: date, staleThresholdS: 30 };
    expect(terminalQuoteDisplay(row, freshness).pendingClose).toBe(session === 'closed');
    client.setQueryData(qk.terminal('all'), terminal);
    client.setQueryData(qk.today, { server_time: wallClock, trade_date: date, session,
      stale_threshold_s: 30, focus: { items: [row], more: false } });
    const item = { security_code: code, name: profile.name, price: '11.11', change_pct: '0.1', amount: '150', t: newTime };
    applyStreamEvent(client, { id: '1', type: 'quote', data: { items: [item], data_as_of: newTime } });
    const terminalRow = client.getQueryData<TerminalResponse>(qk.terminal('all'))!.rows[0];
    const todayRow = client.getQueryData<{ focus: { items: TerminalRow[] } }>(qk.today)!.focus.items[0];
    for (const changed of [terminalRow, todayRow]) {
      expect(changed.quote).toEqual({ price: item.price, change_pct: item.change_pct, amount: item.amount, t: newTime });
      expect(changed.data_as_of).toBe(newTime);
      expect(terminalQuoteDisplay(changed, freshness)).toMatchObject({
        asOf: newTime, pendingClose: false, closeTag: null, formalLabel: null,
      });
    }
  });

  // reason: T-M1206-835-F4
  it.fails('个股变价变时点后不能把旧待终值说明显示在新报价旁', async () => {
    const { head, change } = await openStock(t, wallClock, true);
    expect(head.getByTestId('quote-gap-note')).toHaveTextContent('待日线终值');
    const cached = await change('2026-11-02T15:00:11+08:00');
    expect.soft(Object.hasOwn(cached, 'closing_snapshot_at')).toBe(false);
    expect(head.queryByTestId('quote-stale-tag')).toBeNull();
    expect(head.getByTestId('quote-gap-note')).toHaveTextContent('截至 2026-11-02 15:00:11');
    expect(head.getByTestId('quote-gap-note')).not.toHaveTextContent('待日线终值');
  });

  it('个股同一收盘整点原串变价后不能标记无证的新价格为收盘价', async () => {
    const { head, change } = await openStock(close, wallClock, false);
    expect(head.queryByTestId('quote-stale-tag')).toBeNull();
    expect(head.getByText('2026-11-02 15:00', { exact: true })).toBeVisible();
    const cached = await change(close);
    expect.soft(Object.hasOwn(cached, 'closing_snapshot_at')).toBe(false);
    expect(head.queryByTestId('quote-stale-tag')).toBeNull();
  });
});
