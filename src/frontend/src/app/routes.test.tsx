import { render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { AppProviders } from './AppProviders';
import { makeQueryClient } from './queryClient';
import { PLACEHOLDERS, routes } from './routes';
import { preloadRoutes } from '../test/preloadRoutes';
import { DISCLAIMER_TEXT } from '../components/RiskDisclosure';
import { REPORT_DATE, SUGGESTIONS } from '../mocks/fixtures';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

// 页面模块的冷加载放在等待窗口之外（评审 b23401a N8）
beforeAll(() => preloadRoutes(routes), 30_000);

// jsdom 没有 canvas：图表组件换成占位（图表本身在 Playwright 截图里验证）
vi.mock('../components/charts/KlineChart', () => ({ KlineChart: () => <div data-testid="kline" /> }));
vi.mock('../components/charts/IntradayChart', () => ({ IntradayChart: () => <div data-testid="intraday" /> }));

function renderAt(path: string) {
  Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1440 });
  Object.defineProperty(window, 'innerHeight', { configurable: true, writable: true, value: 900 });
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <AppProviders client={makeQueryClient(true)}>
      <RouterProvider router={router} />
    </AppProviders>,
  );
  return router;
}

describe('路由与页面（MSW 示例数据）', () => {
  it('/ 重定向到 /today（评审 T-F08 m1）；外壳含免责提示、示例数据横幅', async () => {
    const router = renderAt('/');
    await waitFor(() => expect(router.state.location.pathname).toBe('/today'));
    expect(screen.getByTestId('risk-disclosure')).toHaveTextContent(DISCLAIMER_TEXT);
    expect(screen.getByTestId('sample-banner')).toHaveTextContent('示例数据');
    expect(await screen.findByTestId('today-page')).toBeInTheDocument();
  });

  it('终端：三栏 + 底部面板、分隔条、恢复默认布局按钮、候选信号卡共识条', async () => {
    renderAt('/terminal');
    expect(await screen.findByTestId('terminal')).toBeInTheDocument();
    for (const id of ['sep-left', 'sep-right', 'sep-bottom', 'reset-layout', 'watch-table', 'bottom-panel']) {
      expect(screen.getByTestId(id)).toBeInTheDocument();
    }
    expect(screen.getByRole('button', { name: /恢复默认布局/ })).toBeInTheDocument();
    expect(await screen.findByTestId('quote-head')).toBeInTheDocument();
    expect(await screen.findByTestId('consensus-bar')).toBeInTheDocument();
  });

  it('空策略矩阵只描述本卡，原有生成说明仍可读', async () => {
    const sg = SUGGESTIONS.find(s => s.consensus.status === 'none')!;
    const text = '生成时已核实没有启用的策略实例。';
    server.use(http.get('/api/v1/suggestions/:id', () => HttpResponse.json({
      ...sg, explanation: { source: 'template', text, llm_call_id: null },
    })));
    renderAt(`/suggestions/${sg.id}`);
    const page = within(await screen.findByTestId('suggestion-detail'));
    expect(page.getByText('本卡暂无策略结论')).toBeInTheDocument();
    expect(page.getByTestId('sg-explanation')).toHaveTextContent(text);
  });

  it('候选信号卡详情：分歧提示、并列策略卡、不可执行原因与解除条件', async () => {
    const sg = SUGGESTIONS.find((s) => s.consensus.status === 'divergent')!;
    renderAt(`/suggestions/${sg.id}`);
    const page = await screen.findByTestId('suggestion-detail');
    expect(within(page).getByText(/存在分歧，不合并为单一结论/)).toBeInTheDocument();
    expect(within(page).getAllByTestId('strategy-card')).toHaveLength(sg.strategies.length);
    if (sg.executability.reason_ids.length) expect((await within(page).findAllByText(/解除条件/)).length).toBeGreaterThan(0);
    // v0.2.2 周期分类：四个周期都有分数，理由按“支持 / 不支持”分组
    const hz = await within(page).findByTestId('horizon-panel');
    expect((await within(hz).findAllByText('支持')).length).toBeGreaterThanOrEqual(4);
    expect(within(hz).getAllByText('不支持').length).toBeGreaterThanOrEqual(4);
  });

  it('/reports 旧路径重定向到 /daily-reports/:date，并渲染日报', async () => {
    const router = renderAt('/reports');
    await waitFor(() => expect(router.state.location.pathname).toBe(`/daily-reports/${REPORT_DATE}`));
    const page = await screen.findByTestId('daily-report');
    expect(within(page).getByText('盘后日报')).toBeInTheDocument();
  });

  it('/restrictions 渲染真实限制页', async () => {
    renderAt('/restrictions');
    expect(await screen.findByTestId('restrictions-page')).toBeInTheDocument();
    expect(screen.queryByTestId('placeholder')).not.toBeInTheDocument();
  });

  it('/reviews 及详情渲染真实页，不回退占位', async () => {
    const placeholderPaths = Object.fromEntries(PLACEHOLDERS.map(([path]) => [path, true]));
    expect(Object.hasOwn(placeholderPaths, 'reviews')).toBe(false);
    expect(Object.hasOwn(placeholderPaths, 'restrictions')).toBe(false);

    const router = renderAt('/reviews');
    expect(await screen.findByTestId('reviews-page')).toBeInTheDocument();
    expect(screen.queryByTestId('placeholder')).not.toBeInTheDocument();
    await router.navigate('/reviews/review-example-1');
    expect(await screen.findByTestId('review-detail')).toBeInTheDocument();
    expect(screen.queryByTestId('placeholder')).not.toBeInTheDocument();
  });
  it('未知路径', async () => {
    renderAt('/no-such-page');
    expect(await screen.findByTestId('not-found')).toBeInTheDocument();
  });
});
