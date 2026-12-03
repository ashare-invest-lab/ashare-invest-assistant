import { fireEvent, render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import type { SectorFlowsResponse } from '../../api/marketTypes';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { MARKET_OVERVIEW } from '../../mocks/marketFixtures';
import { server } from '../../mocks/server';
import { MarketPage } from './MarketPage';

const INDUSTRY: SectorFlowsResponse = {
  kind: 'industry',
  taxonomy: 'csrc',
  trade_date: '2026-12-03',
  items: [
    {
      sector_code: 'SYN-A', name: '合成同名板块', change_pct: '1.5',
      main_net: null, amount: null, up_count: null, down_count: null,
      leader: { security_code: '999991.SH', name: '合成甲', change_pct: null },
      net_inflow: '200000000', net_inflow_pct: '40.1', inflow: '500000000', outflow: '300000000',
      received_at: '2026-12-03T15:45:00+08:00', is_revision: false,
    },
    {
      sector_code: 'SYN-B', name: '合成零值行业', change_pct: '0',
      main_net: null, amount: null, up_count: null, down_count: null, leader: null,
      net_inflow: '0', net_inflow_pct: '0', inflow: '0', outflow: '0',
      received_at: '2026-12-03T18:05:00+08:00', is_revision: true,
    },
    {
      sector_code: 'SYN-C', name: '合成缺值行业', change_pct: null,
      main_net: null, amount: null, up_count: null, down_count: null, leader: null,
      net_inflow: null, net_inflow_pct: null, inflow: null, outflow: null,
      received_at: '2026-12-03T15:45:00+08:00', is_revision: false,
    },
  ],
  sources: [{ provider: 'mairui', endpoint: '/hibk/zjhhy', fetched_at: '2026-12-03T15:45:00+08:00' }],
  data_status: 'partial',
  data_as_of: '2026-12-03T15:45:00+08:00',
  gaps: [{ key: 'sector_flows.industry.main_net', reason: 'no_source', message: '来源不提供主力净流入口径，改按流入资金排序' }],
  query_as_of: '2026-12-03T16:00:00+08:00',
};

const CONCEPT: SectorFlowsResponse = {
  kind: 'concept',
  taxonomy: null,
  trade_date: '2026-12-03',
  items: [
    {
      sector_code: 'SYN-K', name: '合成同名板块', change_pct: '3.5',
      main_net: null, amount: null, up_count: null, down_count: null,
      leader: { security_code: '999992.SH', name: '合成乙', change_pct: null },
      net_inflow: '400000000', net_inflow_pct: '79.95', inflow: '500000000', outflow: '100000000',
      received_at: '2026-12-03T15:45:00+08:00', is_revision: false,
    },
  ],
  sources: [{ provider: 'mairui', endpoint: '/hibk/gnbk', fetched_at: '2026-12-03T15:45:00+08:00' }],
  data_status: 'partial',
  data_as_of: '2026-12-03T15:45:00+08:00',
  gaps: [{ key: 'sector_flows.concept.main_net', reason: 'no_source', message: '来源不提供主力净流入口径，改按流入资金排序' }],
  query_as_of: '2026-12-03T16:00:00+08:00',
};

it('市场页按净流入展示合成行业与同名概念，不伪造主力净流入或零值', async () => {
  server.use(
    http.get('/api/v1/market/overview', () => HttpResponse.json({ ...MARKET_OVERVIEW, indices: [] })),
    http.get('/api/v1/market/sector-flows', ({ request }) => {
      const kind = new URL(request.url).searchParams.get('kind');
      return HttpResponse.json(kind === 'concept' ? CONCEPT : INDUSTRY);
    }),
  );
  render(<AppProviders client={makeQueryClient(true)}><MemoryRouter><MarketPage /></MemoryRouter></AppProviders>);
  const panel = await screen.findByTestId('sector-panel');
  const meta = await within(panel).findByTestId('sector-meta');
  expect(meta).toHaveTextContent('按流入资金排序');
  expect(meta).toHaveTextContent('证监会行业');
  expect(meta).toHaveTextContent('本人许可');
  expect(meta).toHaveTextContent('/hibk/zjhhy');
  expect(meta).toHaveTextContent('查询截至 2026-12-03 16:00');
  expect(await within(panel).findByRole('columnheader', { name: '净流入' })).toBeInTheDocument();
  expect(within(panel).queryByRole('columnheader', { name: '主力净流入' })).toBeNull();
  const rows = within(panel).getAllByRole('row');
  expect(rows[1]).toHaveTextContent('合成同名板块');
  expect(rows[1]).toHaveTextContent('+2.00亿');
  expect(rows[1]).toHaveTextContent('实收 2026-12-03 15:45');
  expect(rows[2]).toHaveTextContent('合成零值行业');
  expect(rows[2]).toHaveTextContent('修订 2026-12-03 18:05');
  expect(rows[3]).toHaveTextContent('合成缺值行业');
  // 切到概念：同名但保留概念自己的标识，不挂证监会行业分类。
  fireEvent.click(within(panel).getByText('概念'));
  expect(await within(panel).findByText('SYN-K')).toBeInTheDocument();
  expect(within(panel).getByTestId('sector-meta')).toHaveTextContent('/hibk/gnbk');
  expect(within(panel).getByTestId('sector-meta')).not.toHaveTextContent('证监会行业');
  expect(within(panel).getByText('+4.00亿')).toBeInTheDocument();
});
