import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import type { SectorFlowsResponse } from '../../api/marketTypes';
import type { MarketOverview } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { routes } from '../../app/routes';
import { server } from '../../mocks/server';
import { preloadRoutes } from '../../test/preloadRoutes';

vi.mock('../stock/PriceChartPanel', () => ({
  PriceChartPanel: () => <div data-testid="index-chart" />,
}));

const marketRoutes = routes.flatMap((route) => route.children ?? []).filter(
  (route) => route.path === 'market' || route.path === 'market/overview',
);

beforeAll(() => preloadRoutes(marketRoutes));

const overview: MarketOverview = {
  trade_date: '2026-11-13',
  session: 'closed',
  basis: null,
  indices: [{
    security_code: '999991.SH', name: '合成指数甲', price: null, change_pct: null, amount: null, t: null,
  }],
  breadth: {
    up: 317, down: 154, flat: 29, limit_up: null, limit_down: null,
    up_ratio: null, down_ratio: null, flat_ratio: null,
  },
  regime: null,
  regime_position_range: null,
  turnover_total: null,
  data_status: 'fresh',
  data_as_of: '2026-11-13T15:00:00+08:00',
  gaps: [],
};

const industry: SectorFlowsResponse = {
  kind: 'industry',
  taxonomy: 'sw_l1',
  trade_date: '2026-11-11',
  data_status: 'partial',
  data_as_of: '2026-11-11T17:31:00+08:00',
  gaps: [{ key: 'sector_flows', reason: 'no_source', message: '合成行业部分来源缺失' }],
  sources: [{ provider: 'system', endpoint: 'industry-source-mo02', fetched_at: null }],
  items: [{
    sector_code: 'synthetic-industry', name: '合成板块甲', change_pct: null,
    amount: '1234000000', main_net: '567800000', up_count: null, down_count: null,
    leader: { security_code: '999992.SH', name: '合成行业领涨', change_pct: null },
  }],
};

const concept: SectorFlowsResponse = {
  kind: 'concept',
  taxonomy: null,
  trade_date: '2026-11-12',
  data_status: 'fresh',
  data_as_of: '2026-11-12T18:42:00+08:00',
  gaps: [],
  sources: [{ provider: 'exchange', endpoint: 'concept-source-mo02', fetched_at: null }],
  items: [{
    sector_code: 'synthetic-concept', name: '合成板块甲', change_pct: null,
    amount: '2345000000', main_net: '678900000', up_count: null, down_count: null,
    leader: { security_code: '999993.SH', name: '合成概念领涨', change_pct: null },
  }],
};

async function mountWithIndustry(respondConcept: () => Response | Promise<Response>) {
  const respondIndustry = vi.fn(() => HttpResponse.json(industry));
  server.use(
    http.get('/api/v1/market/overview', () => HttpResponse.json(overview)),
    http.get('/api/v1/market/sector-flows', ({ request }) => {
      const kind = new URL(request.url).searchParams.get('kind');
      if (kind === 'industry') return respondIndustry();
      if (kind === 'concept') return respondConcept();
      return new HttpResponse(null, { status: 400 });
    }),
  );
  const router = createMemoryRouter(marketRoutes, { initialEntries: ['/market'] });
  render(
    <AppProviders client={makeQueryClient(true)}>
      <RouterProvider router={router} />
    </AppProviders>,
  );
  const panel = await screen.findByTestId('sector-panel');
  await within(panel).findByText('合成板块甲');
  expectIndustryReceipt(panel);
  return { panel, respondIndustry };
}

function holdConceptResponse() {
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  const respond = vi.fn(async () => {
    await held;
    return HttpResponse.json(concept);
  });
  return { release, respond };
}

function expectIndustryReceipt(panel: HTMLElement) {
  expect(within(panel).getByText('12.34亿')).toBeVisible();
  expect(within(panel).getByText('+5.68亿')).toBeVisible();
  expect(within(panel).getByRole('link', { name: '合成行业领涨' })).toHaveAttribute('href', '/stocks/999992.SH');
  expect(within(panel).getByTestId('sector-meta')).toHaveTextContent('2026-11-11 · 申万一级');
  expect(within(panel).getByTestId('sector-meta')).toHaveTextContent('industry-source-mo02');
  expect(within(panel).getByTestId('sector-gap-note')).toHaveTextContent('合成行业部分来源缺失');
}

function expectNoIndustryReceipt(panel: HTMLElement) {
  expect(panel).not.toHaveTextContent(/12\.34亿|5\.68亿|合成行业领涨|industry-source-mo02|2026-11-11|申万一级|合成行业部分来源缺失/);
  expect(panel.querySelector('a[href="/stocks/999992.SH"]')).toBeNull();
}

it('M1206-MO-02 概念延迟时不显示行业回执，指数和主宽度仍可读', async () => {
  const delayed = holdConceptResponse();
  try {
    const { panel } = await mountWithIndustry(delayed.respond);
    fireEvent.click(within(panel).getByRole('radio', { name: '概念' }));
    await waitFor(() => expect(delayed.respond).toHaveBeenCalledTimes(1));

    const indices = screen.getByRole('list', { name: '主要指数' });
    expect(within(indices).getByText('合成指数甲')).toBeVisible();
    const breadth = screen.getByTestId('breadth-panel');
    expect(breadth).toBeVisible();
    expect(breadth).toHaveTextContent(/上涨\s*317.*下跌\s*154/);
    expectNoIndustryReceipt(panel);
    expect(within(panel).getByText(/加载/)).toBeVisible();
    expect(within(panel).queryByText('合成板块甲')).not.toBeInTheDocument();

    delayed.release();
    const leader = await within(panel).findByRole('link', { name: '合成概念领涨' });
    expect(leader).toHaveAttribute('href', '/stocks/999993.SH');
    expect(within(panel).getByRole('columnheader', { name: '概念' })).toBeVisible();
    expect(within(panel).getByText(/合成板块甲/)).toBeVisible();
    expect(within(panel).getByText('23.45亿')).toBeVisible();
    expect(within(panel).getByText('+6.79亿')).toBeVisible();
    expect(within(panel).getByTestId('sector-meta')).toHaveTextContent('2026-11-12');
    expect(within(panel).getByTestId('sector-meta')).toHaveTextContent('concept-source-mo02');
    expectNoIndustryReceipt(panel);
  } finally {
    delayed.release();
  }
});

it('M1206-MO-02 概念无记录时显示概念空态', async () => {
  const { panel } = await mountWithIndustry(() => HttpResponse.json({ ...concept, items: [] }));
  fireEvent.click(within(panel).getByRole('radio', { name: '概念' }));

  expect(await within(panel).findByText('暂无概念资金')).toBeVisible();
  expect(within(panel).getByTestId('sector-meta')).toHaveTextContent('concept-source-mo02');
  expectNoIndustryReceipt(panel);
});

it('M1206-MO-02 概念请求失败时在板块内显示错误', async () => {
  const { panel } = await mountWithIndustry(() => new HttpResponse(null, { status: 500 }));
  fireEvent.click(within(panel).getByRole('radio', { name: '概念' }));

  expect(await within(panel).findByRole('alert')).toHaveTextContent('加载失败');
  expectNoIndustryReceipt(panel);
  expect(screen.getByRole('list', { name: '主要指数' })).toBeVisible();
  expect(screen.getByTestId('breadth-panel')).toBeVisible();
});

it('M1206-MO-02 从未完成的概念请求切回时立即复用行业缓存', async () => {
  const delayed = holdConceptResponse();
  try {
    const { panel, respondIndustry } = await mountWithIndustry(delayed.respond);
    fireEvent.click(within(panel).getByRole('radio', { name: '概念' }));
    await waitFor(() => expect(delayed.respond).toHaveBeenCalledTimes(1));

    fireEvent.click(within(panel).getByRole('radio', { name: '行业' }));
    expectIndustryReceipt(panel);
    expect(respondIndustry).toHaveBeenCalledTimes(1);
  } finally {
    delayed.release();
  }
});
