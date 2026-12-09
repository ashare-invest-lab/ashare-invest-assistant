import { render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { beforeEach, expect, it, vi } from 'vitest';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { securityProfile } from '../../mocks/marketFixtures';
import { server } from '../../mocks/server';
import { mockLoginAs } from '../../mocks/session';
import { defaultStockFreq, StockPage } from './StockPage';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div data-testid="kline" /> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div data-testid="intraday" /> }));

const code = '600000.SH';

async function renderStockChart(suspended: boolean | null) {
  server.use(http.get(`/api/v1/securities/${code}`, () =>
    HttpResponse.json({ ...securityProfile(code), suspended })));
  const router = createMemoryRouter([{ path: '/stocks/:code', element: <StockPage /> }], {
    initialEntries: [`/stocks/${code}`],
  });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
  return within(await screen.findByTestId('price-chart'));
}

beforeEach(() => mockLoginAs('demo_user'));

// 会让它失败的错误实现：把停牌与非停牌的默认周期写反。
it('suspended=true 时图表区默认日K', async () => {
  const chart = await renderStockChart(true);
  // 行情头也读 1m 取昨收，因此只检查图表区的初始渲染。
  expect(await chart.findByTestId('kline')).toBeInTheDocument();
  expect(chart.queryByTestId('intraday')).not.toBeInTheDocument();
});

// 会让它失败的错误实现：把 initial 写死成 'd'。
it('suspended=false 时图表区默认分时', async () => {
  const chart = await renderStockChart(false);
  expect(await chart.findByTestId('intraday')).toBeInTheDocument();
  expect(chart.queryByTestId('kline')).not.toBeInTheDocument();
});

// 会让它失败的错误实现：用 profile.suspended !== false 判断停牌。
it('suspended=null 时图表区默认分时', async () => {
  const chart = await renderStockChart(null);
  expect(await chart.findByTestId('intraday')).toBeInTheDocument();
  expect(chart.queryByTestId('kline')).not.toBeInTheDocument();
});

// 会让它失败的错误实现：写反停牌分支，或把 null／缺失的停牌状态也当成停牌。
it.each([
  { profile: { suspended: true }, freq: 'd' },
  { profile: { suspended: false }, freq: '1m' },
  { profile: { suspended: null }, freq: '1m' },
  { profile: {}, freq: '1m' },
])('defaultStockFreq($profile) 返回 $freq', ({ profile, freq }) => {
  expect(defaultStockFreq(profile)).toBe(freq);
});
