import { render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import type { Portfolio } from '../../api/types';
import { server } from '../../mocks/server';
import { PortfolioPage } from './PortfolioPage';

const base: Portfolio = {
  cash: null, total_assets: null, data_as_of: '2026-10-30T15:00:00+08:00', data_status: 'partial',
  positions: [{ security_code: '689901.SH', name: '合成标的', security_type: 'stock', qty: '200',
    sellable_qty: '0', cost_price: '5', market_value: '1000', pnl: '0', pnl_pct: '0', weight_pct: null, estimated: false }],
  exposure: { sector: [] }, gaps: [{ key: 'cash', reason: 'user_input_missing', message: '最新成交未提供末余额。' }],
};

function mount(body: Portfolio) {
  server.use(http.get('/api/v1/portfolio', () => HttpResponse.json(body)));
  const router = createMemoryRouter([{ path: '/portfolio', element: <PortfolioPage /> }], { initialEntries: ['/portfolio'] });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
}

it('缺余额时显示原因和已知市值，仓位没有百分号或估算标签', async () => {
  mount(base);
  const gap = await screen.findByTestId('valuation-gap');
  expect(gap).toHaveTextContent('最新成交未提供末余额');
  expect(screen.getByText('总资产').querySelector('b')).toHaveTextContent('—');
  expect(screen.getByText('现金余额').querySelector('b')).toHaveTextContent('—');
  const cells = within(screen.getByText('合成标的').closest('tr')!).getAllByRole('cell');
  expect(cells[6]).toHaveTextContent('1000');
  expect(cells[9].textContent).toBe('—');
});

it('有凭据的零和实际权重照常显示', async () => {
  mount({ ...base, cash: '0.00', total_assets: '1000.00', gaps: [], data_status: 'fresh',
    positions: [{ ...base.positions[0], weight_pct: '100.00' }] });
  await screen.findByText('合成标的');
  expect(screen.queryByTestId('valuation-gap')).toBeNull();
  expect(screen.getByText('现金余额').querySelector('b')).toHaveTextContent(/^0$/);
  expect(screen.getByText('100.00%')).toBeInTheDocument();
});

it('合并持仓缺成本时保留已知市值，逐行区分未知、旧响应和已证实的零', async () => {
  const position = { ...base.positions[0], pnl: null, pnl_pct: null };
  mount({ ...base, cash: '0', total_assets: '4000',
    gaps: [{ key: 'positions.cost', reason: 'user_input_missing', message: '部分持仓缺少成本，成本价按 0 输出' }],
    positions: [
      { ...position, security_code: '999991.SH', name: '合并缺成本', cost_price: '0.0000', cost_known: false },
      { ...position, security_code: '999992.SH', name: '确认零成本', cost_price: '0.0000', cost_known: true, pnl: '1000' },
      { ...position, security_code: '999993.SH', name: '旧响应零值', cost_price: '0.0000' },
      { ...position, security_code: '999994.SH', name: '旧响应非零', cost_price: '5' },
    ],
  });
  expect(await screen.findByTestId('valuation-gap')).not.toHaveTextContent('按 0 输出');
  const cells = (name: string) => within(screen.getByText(name).closest('tr')!).getAllByRole('cell');
  expect(cells('合并缺成本')[4].textContent).toBe('—');
  expect(cells('合并缺成本')[6]).toHaveTextContent('1000');
  expect(cells('合并缺成本')[7].textContent).toBe('—');
  expect(cells('确认零成本')[4].textContent).toBe('0.000');
  expect(cells('旧响应零值')[4].textContent).toBe('—');
  expect(cells('旧响应非零')[4].textContent).toBe('5.000');
});
