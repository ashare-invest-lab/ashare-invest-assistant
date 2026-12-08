import { render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter, Route, Routes } from 'react-router';
import { expect, it, vi } from 'vitest';
import { mk } from '../../api/marketQueries';
import type { FinancialsResponse, SecurityProfile } from '../../api/marketTypes';
import type { BarsResponse, QuoteItem } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { applyStreamEvent } from '../../app/streamEvents';
import { DATA_STATUS } from '../../i18n/labels';
import { server } from '../../mocks/server';
import { mockLoginAs } from '../../mocks/session';
import { actOnQueryUpdate } from '../../test/timing';
import { StockPage } from './StockPage';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div /> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div /> }));
vi.mock('../../components/charts/FundFlowChart', () => ({ FundFlowChart: () => <div /> }));

it('B1 个股报价头显示超龄盘中报价的过期文字', async () => {
  const security = { security_code: '999991.SH', name: '虚构证券' };
  const day = '2026-11-02';
  const serverTime = `${day}T10:31:00+08:00`;
  const t = `${day}T10:30:10+08:00`;
  const initialTime = `${day}T10:30:00+08:00`;
  const profile: SecurityProfile = {
    ...security, type: 'stock', exchange: 'SH', board: null, list_date: null, list_date_basis: null,
    delist_date: null, listing_status: 'listed', risk_flag: null, former_names: [], code_history: [],
    master_as_of: day, attribution: '虚构证券主数据', industry: null, concepts: [], total_shares: null,
    float_shares: null, suspended: false, sources: [], data_status: 'fresh', data_as_of: null, gaps: [],
  };
  const quote: QuoteItem = {
    ...security, price: '86.90', change_pct: '1.0', amount: '200', volume: '300',
    t: initialTime, data_as_of: initialTime, data_status: 'fresh', gaps: [],
  };
  const empty = { ...security, data_status: 'unavailable', data_as_of: null, items: [], gaps: [] } as const;
  mockLoginAs('demo_user');
  vi.setSystemTime(new Date(serverTime));
  server.use(
    http.get('/api/v1/quotes', () => HttpResponse.json({ items: [quote] })),
    http.get('/api/v1/securities/:code', () => HttpResponse.json(profile)),
    http.get('/api/v1/securities/:code/bars', ({ request }) => {
      const intraday = new URL(request.url).searchParams.get('freq') === '1m';
      return HttpResponse.json({
        ...empty, items: [], gaps: [], freq: intraday ? '1m' : 'd', adjust: intraday ? 'none' : 'qfq',
        pre_close: null, adjust_as_of: null, next_before: null,
      } satisfies BarsResponse);
    }),
    http.get('/api/v1/securities/:code/financials', () => HttpResponse.json({
      ...empty, items: [], gaps: [], sources: [],
    } satisfies FinancialsResponse)),
  );
  const client = makeQueryClient(true);
  client.setQueryData(['terminal', 'all'], {
    server_time: serverTime, trade_date: day, session: 'morning', stale_threshold_s: 30, rows: [],
  });
  render(<AppProviders client={client}><MemoryRouter initialEntries={[`/stocks/${security.security_code}`]}>
    <Routes><Route path="/stocks/:code" element={<StockPage />} /></Routes>
  </MemoryRouter></AppProviders>);
  const head = within(await screen.findByTestId('stock-head'));
  expect(await head.findByText(quote.price!)).toBeVisible();
  expect(head.queryByText(DATA_STATUS.stale.text)).not.toBeInTheDocument();

  const item = { ...security, t, price: '77.77', change_pct: '1.0', amount: '1000' };
  await actOnQueryUpdate(() => applyStreamEvent(client, {
    id: '1', type: 'quote', data: { data_as_of: t, items: [item] },
  }, Date.parse(serverTime)));
  expect(client.getQueryData(mk.quote(security.security_code))).toMatchObject({ t, data_status: 'stale', quoteStaleByAge: true });
  expect(head.getByText(item.price)).toBeVisible();
  expect(head.getByText(DATA_STATUS.stale.text)).toBeVisible();
  expect(head.queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
});
