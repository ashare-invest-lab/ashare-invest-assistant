import { render, screen, within } from '@testing-library/react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router';
import { beforeAll, beforeEach, expect, it, vi } from 'vitest';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { routes } from '../../app/routes';
import { mockLoginAs } from '../../mocks/session';
import { preloadRoutes } from '../../test/preloadRoutes';
import { PriceChartPanel } from '../stock/PriceChartPanel';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div data-testid="kline" /> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div data-testid="intraday" /> }));

beforeAll(() => preloadRoutes(routes), 30_000);
beforeEach(() => mockLoginAs('demo_user'));

// 会让它失败的错误实现：把图表状态或市场页 initial 写死为 'd'，或按证券代码推断周期导致指数默认日K。
it('市场页指数图表默认选中分时并渲染分时图', async () => {
  const router = createMemoryRouter(routes, { initialEntries: ['/market'] });
  render(
    <AppProviders client={makeQueryClient(true)}>
      <RouterProvider router={router} />
    </AppProviders>,
  );

  const chart = within(await screen.findByTestId('index-chart'));
  expect(screen.getByTestId('index-chart').querySelector('.ant-segmented-item-selected')?.textContent).toBe('分时');
  expect(await chart.findByTestId('intraday')).toBeInTheDocument();
  expect(chart.queryByTestId('kline')).not.toBeInTheDocument();
});

// 会让它失败的错误实现：把 PriceChartPanel 的 initial 默认值改为 '1m'。
it('直接挂载 PriceChartPanel 省略 initial 时默认选中并渲染日K', async () => {
  render(
    <AppProviders client={makeQueryClient(true)}>
      <MemoryRouter><PriceChartPanel code="600000.SH" /></MemoryRouter>
    </AppProviders>,
  );

  const chart = within(screen.getByTestId('price-chart'));
  expect(chart.getByRole('radio', { name: '日K' })).toBeChecked();
  expect(await chart.findByTestId('kline')).toBeInTheDocument();
  expect(chart.queryByTestId('intraday')).not.toBeInTheDocument();
});
