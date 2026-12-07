import { act, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { http, HttpResponse } from 'msw';
import { AppProviders } from '../app/AppProviders';
import { applyStreamEvent } from '../app/streamEvents';
import { mk } from '../api/marketQueries';
import type { SecurityProfile } from '../api/marketTypes';
import type { QuoteItem } from '../api/types';
import { makeQueryClient } from '../app/queryClient';
import { mockLoginAs } from '../mocks/session';
import { server } from '../mocks/server';
import { StockPage } from './stock/StockPage';

vi.mock('../components/charts/KlineChart', () => ({ KlineChart: () => <div /> }));
vi.mock('../components/charts/IntradayChart', () => ({ IntradayChart: () => <div /> }));
vi.mock('../components/charts/FundFlowChart', () => ({ FundFlowChart: () => <div /> }));

beforeEach(() => mockLoginAs('demo_user'));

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
});
