import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { apiGet } from '../../api/client';
import { routes } from '../../app/routes';
import { preloadRoutes } from '../../test/preloadRoutes';

vi.mock('../../api/client', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/client')>(),
  apiGet: vi.fn(),
}));
vi.mock('../../api/marketQueries', () => ({
  useMarketOverview: () => ({ isPending: true }),
}));

const marketRoutes = routes.flatMap(route => route.children ?? []).filter(route => route.path === 'market');
const get = vi.mocked(apiGet);
const fixture = {
  trade_date: '2026-12-03',
  reference: { adj_type: 'none', open: '5.0501', high: '5.1502', low: '4.9503', close: '5.1204',
    first_registered_at: '2026-12-05T02:30:00Z' },
};

beforeAll(() => preloadRoutes(marketRoutes));
beforeEach(() => { get.mockReset(); });

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

function submit() {
  fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
}

async function openRegisteredDay() {
  const router = createMemoryRouter(marketRoutes, { initialEntries: ['/market'] });
  render(<RouterProvider router={router} />);
  fireEvent.click(await screen.findByRole('button', { name: '已登记日线' }));
  expect(screen.getByRole('heading', { name: '已登记日线' })).toBeVisible();
  change('证券代码', '999991');
  change('交易日', '2026-12-03');
  expect(get).not.toHaveBeenCalled();
}

it('从市场入口说明两类来源、首次登记约束和正式使用范围', async () => {
  await openRegisteredDay();
  expect(screen.getByText(/沪深读取公共通达信记录.*北交所仅查询当前本人许可下的麦蕊记录/)).toBeVisible();
  expect(screen.getByText(/首次登记前的历史可用时点未知.*四价仅供回顾.*正式估值和日报/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '返回市场概览' }));
  expect(screen.getByRole('button', { name: '本机历史行情' })).toBeVisible();
});

it.each([
  ['SH', '公共通达信'],
  ['SZ', '公共通达信'],
  ['BJ', '本人许可麦蕊'],
])('%s 查询无四价时说明实际尝试的来源', async (market, source) => {
  const code = `999991.${market}`;
  get.mockResolvedValueOnce({ code, trade_date: fixture.trade_date, reference: null });
  await openRegisteredDay();
  change('市场', market);
  submit();

  await screen.findByRole('heading', { name: `${code} · ${fixture.trade_date}` });
  expect(within(screen.getByRole('status')).getByText(`该证券在所选交易日没有可核的${source}日线。`)).toBeVisible();
  expect(get).toHaveBeenCalledWith('/market/local-daily-reference', { code, day: fixture.trade_date }, expect.any(AbortSignal));
});

it.each([
  ['SH', 'tdx_local', '本机通达信'],
  ['BJ', 'mairui', '本人许可麦蕊'],
])('%s 有登记四价时展示响应来源和首次登记时点', async (market, source, label) => {
  get.mockResolvedValueOnce({ ...fixture, code: `999991.${market}`, reference: { ...fixture.reference, source } });
  await openRegisteredDay();
  change('市场', market);
  submit();

  expect(await screen.findByText(`来源：${label} · 未复权 · 元/股`)).toBeVisible();
  for (const value of ['5.0501', '5.1502', '4.9503', '5.1204', '2026-12-05 10:30']) {
    expect(screen.getByText(value)).toBeVisible();
  }
});

it('北交查询在途切到深圳后，丢弃迟到的北交空结果', async () => {
  let complete!: (value: unknown) => void;
  get.mockImplementationOnce(() => new Promise(resolve => { complete = resolve; }));
  get.mockResolvedValueOnce({ code: '999991.SZ', trade_date: fixture.trade_date, reference: null });
  await openRegisteredDay();
  change('市场', 'BJ');
  submit();
  expect(screen.getByText('正在读取已登记日线…')).toBeVisible();
  change('市场', 'SZ');
  expect(get.mock.calls[0][2]?.aborted).toBe(true);
  submit();

  expect(await screen.findByText('该证券在所选交易日没有可核的公共通达信日线。')).toBeVisible();
  await act(async () => complete({ code: '999991.BJ', trade_date: fixture.trade_date, reference: null }));
  expect(screen.getByRole('heading', { name: `999991.SZ · ${fixture.trade_date}` })).toBeVisible();
  expect(screen.queryByRole('heading', { name: `999991.BJ · ${fixture.trade_date}` })).toBeNull();
});
