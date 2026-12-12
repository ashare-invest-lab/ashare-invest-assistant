import { render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { mk } from '../../api/marketQueries';
import type { Bar, Gap, MarketBasis, MarketIndexQuote, MarketIntradayObservation, MarketOverview } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { routes } from '../../app/routes';
import { MARKET_OVERVIEW, MARKET_OVERVIEW_NO_CERTIFICATE, MARKET_OVERVIEW_REGIME_GATED } from '../../mocks/marketFixtures';
import { server } from '../../mocks/server';
import { preloadRoutes } from '../../test/preloadRoutes';

// 只替换绘图库边界；真实页面、路由、查询、周期切换及缺口展示均参与测试。
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: ({ bars, empty }: { bars: Bar[]; empty: React.ReactNode }) => <div data-testid="minute-bars">{bars.length ? JSON.stringify(bars) : empty}</div> }));
vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: ({ bars }: { bars: Bar[] }) => <div data-testid="daily-bars">{JSON.stringify(bars)}</div> }));

const marketRoutes = routes.flatMap((r) => r.children ?? []).filter((r) => r.path === 'market' || r.path === 'market/overview');
beforeAll(() => preloadRoutes(marketRoutes));
const paths = ['/market', '/market/overview'];
const basis: MarketBasis = { ...MARKET_OVERVIEW.basis!, eligible: 3, observed: 3, trading: 3, suspended: 0, missing: 0 };
const base: MarketOverview = { ...MARKET_OVERVIEW, basis, indices: [], trade_date: '2026-11-02', data_status: 'fresh', gaps: [] };
const chartIndex = MARKET_OVERVIEW.indices[0];
const indexAlpha: MarketIndexQuote = {
  security_code: '999993.SH', name: '虚构指数甲', price: '110', change_pct: '0.5', amount: '10000',
  t: '2026-11-02T09:42:00+08:00',
};
const indexBeta: MarketIndexQuote = {
  security_code: '999994.SH', name: '虚构指数乙', price: null, change_pct: null, amount: null, t: null,
};
const indexGamma: MarketIndexQuote = { ...indexAlpha, security_code: '999995.SH', name: '虚构指数丙' };
const betaSourceGap: Gap = {
  key: `market.indices.${indexBeta.security_code}`, reason: 'data_licence_unavailable', message: '合成：虚构指数乙缺少本人来源',
};
type MarketCaseBody = MarketOverview | Omit<MarketOverview, 'basis'>;
function withoutBasis(body: MarketOverview): Omit<MarketOverview, 'basis'> {
  const copy = { ...body } as Partial<MarketOverview>;
  delete copy.basis;
  return copy as Omit<MarketOverview, 'basis'>;
}
function mount(path: string, body: unknown) {
  server.use(http.get('/api/v1/market/overview', () => HttpResponse.json(body as MarketOverview)));
  const client = makeQueryClient(true);
  return { ...render(<AppProviders client={client}><RouterProvider router={createMemoryRouter(marketRoutes, { initialEntries: [path] })} /></AppProviders>), client };
}
function trackIndexBars() {
  const requested: string[] = [];
  server.use(http.get('/api/v1/securities/:code/bars', ({ params, request }) => {
    const code = String(params.code);
    const url = new URL(request.url);
    const freq = url.searchParams.get('freq') ?? 'd';
    const adjust = url.searchParams.get('adjust') ?? 'none';
    requested.push(code);
    const index = [indexAlpha, indexBeta, indexGamma].find((item) => item.security_code === code);
    return HttpResponse.json({
      security_code: code, name: index?.name ?? code, freq, adjust, items: [],
      pre_close: null, next_before: null, adjust_as_of: null, data_status: 'unavailable', data_as_of: null, gaps: [],
    });
  }));
  return requested;
}

it.each(['non_trading_day', 'afternoon', 'closed'] as const)('按市场交易日给休市页面提供盘后日报入口（%s）', async (session) => {
  const tradeDate = '2026-11-02';
  mount('/market', { ...base, trade_date: tradeDate, session });
  await screen.findByTestId('market-basis');
  const link = screen.queryByRole('link', { name: `查看 ${tradeDate} 盘后日报` });
  if (session === 'non_trading_day') {
    expect(link).toHaveAttribute('href', `/daily-reports/${tradeDate}#report-context`);
  } else {
    expect(link).not.toBeInTheDocument();
  }
});

const cases: [string, MarketCaseBody, string, boolean, boolean, boolean][] = [
  ['同批', base, '覆盖率：100.0%', false, false, false],
  ['只差两家', { ...base, basis: { ...basis, mode: 'intraday', eligible: 5222, observed: 5220, trading: 5212, suspended: null, missing: 2 } }, '覆盖率：99.96%', true, false, false],
  ['两位也会进位', { ...base, basis: { ...basis, mode: 'intraday', eligible: 1000001, observed: 1000000, missing: 1 } }, '覆盖率：<100%', true, false, false],
  ['部分批', { ...base, data_status: 'partial', breadth: null, turnover_total: null, basis: { ...basis, observed: 8, missing: 2 }, gaps: [{ key: 'market.breadth', reason: 'no_source', message: '合成：缺两个成员' }] }, '缺失家数：2', true, false, false],
  ['部分缺失', { ...base, basis: { ...basis, observed: null, suspended: null, missing: null } }, '覆盖率：—', false, false, false],
  ['旧收盘', { ...base, data_status: 'stale', basis: { ...basis, observed_date: '2026-10-30', mode: 'close' } }, '观察日期：2026-10-30', false, true, false],
  ['旧且部分', { ...base, data_status: 'partial', basis: { ...basis, observed_date: '2026-10-30', missing: 2, observed: 8 } }, '缺失家数：2', true, true, false],
  ['真实零', { ...base, breadth: { up: 0, down: 0, flat: 0, limit_up: 0, limit_down: 0, up_ratio: null, down_ratio: null, flat_ratio: null }, basis: { ...basis, eligible: 0, observed: 0, trading: 0, suspended: 0 } }, '覆盖率：—', false, false, false],
  ['未知资格池', { ...base, basis: { ...basis, eligible: null, observed: null, trading: null, suspended: null, missing: null } }, '资格池家数：—', false, false, false],
  ['旧响应缺失 basis', withoutBasis(base), '市场快照依据：—', false, false, true],
  ['无市场快照', { ...base, basis: null, breadth: null, turnover_total: null, data_status: 'unavailable', data_as_of: null, gaps: [{ key: 'market.breadth', reason: 'no_source', message: '合成：无市场批次' }] }, '市场快照依据：—', false, false, true],
];

describe.each(paths)('%s 共用市场展示', (path) => {
  it.each(cases)('%s', async (_name, body, text, partial, old, missingBasis) => {
    const { container } = mount(path, body);
    const panel = await screen.findByTestId('market-basis');
    const responseBasis = 'basis' in body ? body.basis : undefined;
    const title = responseBasis?.mode === 'close' ? '正式日线依据'
      : responseBasis?.mode === 'intraday' ? '盘中报价依据' : '市场快照依据';
    expect(screen.getByRole('region', { name: title })).toBe(panel);
    expect(within(panel).getByText(missingBasis ? `${title}：—` : title)).toBeInTheDocument();
    expect(panel).toHaveTextContent(text);
    if (responseBasis?.eligible === null) expect(panel).toHaveTextContent('覆盖率：—');
    if (responseBasis?.mode === 'intraday') expect(panel).toHaveTextContent('模式：盘中');
    if (responseBasis?.mode === 'close') expect(panel).toHaveTextContent('模式：收盘');
    if (responseBasis) expect(panel).toHaveTextContent('统计口径：沪深股票口径');
    if (missingBasis) {
      expect(panel).toHaveTextContent('无市场快照证据');
      expect(panel).toHaveTextContent('市场快照依据：—');
      expect(panel).not.toHaveTextContent('快照编号');
      expect(screen.queryByRole('region', { name: '当日全市场批量报价' })).not.toBeInTheDocument();
    }
    expect(!!within(panel).queryByText('部分批')).toBe(partial);
    expect(!!within(panel).queryByText('旧批')).toBe(old);
    if (responseBasis) {
      expect(panel).toHaveTextContent(`来源：${responseBasis.source}`);
      expect(panel).toHaveTextContent(`快照编号：${responseBasis.snapshot_id ?? '—'}`);
      expect(panel).toHaveTextContent(`已观察家数：${responseBasis.observed ?? '—'}`);
      expect(panel).toHaveTextContent(`成交家数：${responseBasis.trading ?? '—'}`);
      expect(panel).toHaveTextContent(`停牌家数：${responseBasis.suspended ?? '—'}`);
    }
    if (body.gaps.length) expect(screen.getByTestId('market-gap-note')).toHaveTextContent(body.gaps[0].message);
    const breadth = screen.getByTestId('breadth-panel');
    if (!body.breadth) expect(breadth).toHaveTextContent('涨跌家数暂不可用');
    if (body.turnover_total === null) expect(breadth).toHaveTextContent('两市成交额—');
    if (responseBasis?.eligible === 0) {
      expect(breadth.querySelector('.breadth-bar')).toBeNull();
      expect(breadth).toHaveTextContent('上涨占比—');
      expect(breadth).toHaveTextContent('涨停0');
    }
    expect(container.innerHTML).not.toMatch(/NaN|Infinity|undefined/);
  });

  it.each(['__proto__', 'constructor', 'future_value'])('枚举白名单拒绝 %s', async (value) => {
    server.use(http.get('/api/v1/market/sector-flows', () => HttpResponse.json({ kind: 'industry', taxonomy: value, trade_date: null, items: [], sources: [], data_status: value, data_as_of: null, gaps: [{ key: 'sector_flows', reason: value, message: '合成未知板块' }] })));
    mount(path, { ...base, session: value, regime: value, data_status: value, basis: { ...basis, mode: value }, gaps: [{ key: 'market.breadth', reason: value, message: '合成未知原因' }] });
    const panel = await screen.findByTestId('market-basis');
    expect(screen.getByRole('region', { name: '市场快照依据' })).toBe(panel);
    expect(panel).toHaveTextContent('模式：未知');
    expect(screen.getByTestId('regime-panel')).toHaveTextContent('市场状态 未知');
    expect(screen.getByTestId('market-gap-note')).toHaveTextContent('未知（合成未知原因）');
    expect(screen.getByTestId('market-page')).toHaveTextContent('未知');
    expect(await screen.findByText('暂无板块资金：未知')).toBeInTheDocument();
    expect(screen.getByTestId('sector-meta')).toHaveTextContent('未知');
  });

  it('涨跌停或计数为 null 时显示破折号并保留缺口说明', async () => {
    mount(path, {
      ...base,
      breadth: { ...base.breadth!, limit_up: null, limit_down: null, up: null, down: null, flat: null },
      gaps: [
        { key: 'market.breadth.limit_counts', reason: 'no_source', message: '合成：无涨跌停来源' },
        { key: 'market.breadth', reason: 'no_source', message: '合成：缺少涨跌家数' },
      ],
    });
    const panel = await screen.findByTestId('breadth-panel');
    expect(panel).toHaveTextContent('涨停—');
    expect(panel).toHaveTextContent('跌停—');
    expect(panel).toHaveTextContent(/上涨\s*—/);
    expect(panel).toHaveTextContent(/平盘\s*—/);
    expect(panel).toHaveTextContent(/下跌\s*—/);
    expect(screen.getByTestId('market-gap-note')).toHaveTextContent('合成：无涨跌停来源');
    expect(panel.querySelector('.breadth-bar')).not.toBeNull();
  });

  const fullObservation: MarketIntradayObservation = {
    scope: '沪深京股票口径', eligible: 5577, data_as_of: '2026-11-02T15:01:02+08:00',
    observed: 5575, trading: 5567, suspended: null,
    breadth: { ...base.breadth!, up: 2790, down: 2777, flat: 0, limit_up: null, limit_down: null },
  };

  it.each(['intraday', 'close'] as const)('%s 分开展示沪深主口径和沪深京观察', async (mode) => {
    const close = mode === 'close';
    const observationData = close ? fullObservation : { ...fullObservation, data_as_of: '2026-11-02T14:31:02+08:00' };
    mount(path, {
      ...base,
      session: close ? 'closed' : 'afternoon',
      basis: close
        ? { ...basis, mode, eligible: 5222, observed: 17, trading: 1, suspended: 1, missing: 5204 }
        : { ...basis, mode, eligible: 5222, observed: 5220, trading: 5212, suspended: null, missing: 2 },
      breadth: { ...base.breadth!, up: 0, down: 1, flat: 0, up_ratio: '0.0000', down_ratio: '1.0000' },
      intraday_observation: observationData,
    });
    const observation = await screen.findByTestId('market-intraday-observation');
    expect(screen.getByRole('region', { name: '当日全市场批量报价' })).toBe(observation);
    expect(within(observation).getByText('当日全市场批量报价')).toBeVisible();
    expect(observation).toHaveTextContent('沪深京股票口径');
    expect(observation.querySelector('time')).toHaveAttribute('datetime', observationData.data_as_of);
    expect(observation).toHaveTextContent('已观察 5575 / 5577 家 · 成交 5567 · 停牌 —');
    expect(observation).toHaveTextContent('上涨 2790 · 平盘 0 · 下跌 2777');
    expect(observation).toHaveTextContent('涨停 — · 跌停 —');
    const main = screen.getByTestId('market-basis');
    expect(main).toHaveTextContent('沪深股票口径');
    expect(main).toHaveTextContent('资格池家数：5222');
    if (close) {
      expect(screen.getByRole('region', { name: '正式日线依据' })).toBe(main);
      expect(main).toHaveTextContent('已观察家数：17');
      expect(main).toHaveTextContent('收盘已核实比例（含停牌）：0.3%');
      const breadth = screen.getByRole('region', { name: '正式日线涨跌分布' });
      expect(breadth).toHaveTextContent(/正式日线涨跌分布.*上涨\s*0/);
      expect(breadth).toHaveTextContent('按 1 家计算');
    } else {
      expect(screen.getByRole('region', { name: '盘中报价依据' })).toBe(main);
      expect(screen.getByRole('region', { name: '盘中涨跌分布' })).toBeVisible();
      expect(main).toHaveTextContent('盘中观察覆盖率：99.96%');
    }
  });

  it('缺来源的旧收盘快照保留日期和计数', async () => {
    mount(path, { ...base, basis: { ...basis, mode: 'close', observed_date: '2026-10-30', source: null } });
    const main = await screen.findByRole('region', { name: '市场快照依据' });
    expect(main).toHaveTextContent('旧批');
    expect(main).toHaveTextContent('观察日期：2026-10-30');
    expect(main).toHaveTextContent('已观察家数：3');
    expect(main).toHaveTextContent('资格池家数：3');
    expect(main).toHaveTextContent('来源：—');
    expect(screen.getByRole('region', { name: '涨跌分布' })).toBeVisible();
    expect(screen.queryByRole('region', { name: /正式日线|全市场批量报价/ })).not.toBeInTheDocument();
  });

  it('主盘中口径和观察范围一致时只显示一组', async () => {
    const { scope, eligible, observed, trading, suspended } = fullObservation;
    mount(path, {
      ...base,
      basis: { ...basis, mode: 'intraday', scope, eligible, observed, trading, suspended, missing: 2 },
      intraday_observation: fullObservation,
    });
    expect(await screen.findByTestId('market-basis')).toHaveTextContent(scope);
    expect(screen.queryByTestId('market-intraday-observation')).not.toBeInTheDocument();
  });

  it('上涨占比直接采用后端比例，不按计数自算', async () => {
    mount(path, { ...base, breadth: { ...base.breadth!, up: 9000, down: 500, flat: 500, up_ratio: '0.2500' } });
    const panel = await screen.findByTestId('breadth-panel');
    expect(panel).toHaveTextContent('上涨占比25.0%');
    expect(panel).toHaveTextContent('按 10000 家计算');
  });

  it.each([
    { eligible: 5222, observed: 5, trading: 5, up: 0, flat: 2, down: 3, percent: '0.0%', total: 5 },
    { eligible: 12, observed: 9, trading: 7, up: 1, flat: 1, down: 2, percent: '25.0%', total: 4 },
    { eligible: 3, observed: 3, trading: 3, up: 2, flat: 0, down: 1, percent: '66.7%', total: 3 },
  ])('观察 $observed 家时，在上涨占比旁显示实际计入的 $total 家', async (s) => {
    mount(path, {
      ...base,
      basis: { ...basis, eligible: s.eligible, observed: s.observed, trading: s.trading, missing: s.eligible - s.observed },
      breadth: { ...base.breadth!, up: s.up, flat: s.flat, down: s.down,
        up_ratio: (s.up / s.total).toFixed(4), flat_ratio: (s.flat / s.total).toFixed(4), down_ratio: (s.down / s.total).toFixed(4) },
    });
    const panel = await screen.findByTestId('breadth-panel');
    expect(panel).toHaveTextContent(`上涨占比${s.percent}按 ${s.total} 家计算`);
  });

  it.each([
    { up: 0, flat: 0, down: 0 },
    { up: 0, flat: -1, down: 4 },
    { up: 0.5, flat: 0.5, down: 1 },
    { up: Number.MAX_SAFE_INTEGER, flat: 0, down: 1 },
  ])('家数 $up / $flat / $down 不合格时保留服务端比例', async (counts) => {
    mount(path, { ...base, breadth: { ...base.breadth!, ...counts, up_ratio: '0.0000' } });
    const panel = await screen.findByTestId('breadth-panel');
    expect(panel).toHaveTextContent('上涨占比0.0%计算家数未知');
  });

  it('计数部分缺失时仍按完整比例绘制条形', async () => {
    mount(path, { ...base, breadth: { ...base.breadth!, up: null } });
    const panel = await screen.findByTestId('breadth-panel');
    expect(panel).toHaveTextContent(/上涨\s*—/);
    expect(panel).toHaveTextContent('平盘 0');
    expect(panel).toHaveTextContent('下跌 1');
    expect(panel).toHaveTextContent('上涨占比66.7%');
    expect(panel).toHaveTextContent('计算家数未知');
    expect(panel.querySelector('.breadth-bar')).not.toBeNull();
  });

  it('比例缺失时不显示上涨占比或条形', async () => {
    mount(path, { ...base, breadth: { ...base.breadth!, up_ratio: null } });
    const panel = await screen.findByTestId('breadth-panel');
    expect(panel).toHaveTextContent('上涨占比—');
    expect(panel).not.toHaveTextContent(/按 \d+ 家计算/);
    expect(panel.querySelector('.breadth-bar')).toBeNull();
  });

  it('缺证指标保持空态，不以零值或仓位区间补结论', async () => {
    const { container } = mount(path, MARKET_OVERVIEW_NO_CERTIFICATE);
    const index = await screen.findByRole('listitem');
    expect(index).toHaveTextContent('—');
    expect(index).toHaveTextContent(/成交\s*—/);

    const breadth = screen.getByTestId('breadth-panel');
    expect(breadth).toHaveTextContent('涨跌家数暂不可用');
    expect(breadth).toHaveTextContent(/上涨\s*—/);
    expect(breadth).toHaveTextContent(/平盘\s*—/);
    expect(breadth).toHaveTextContent(/下跌\s*—/);
    expect(breadth).toHaveTextContent(/涨停—/);
    expect(breadth).toHaveTextContent(/跌停—/);
    expect(breadth).toHaveTextContent(/两市成交额—/);
    expect(breadth).toHaveTextContent(/上涨占比—/);

    const regime = screen.getByTestId('regime-panel');
    expect(regime).toHaveTextContent(/市场状态\s*—/);
    expect(regime).toHaveTextContent('参考仓位区间暂不可用');
    expect(regime).not.toHaveTextContent(/参考仓位区间\s*0/);
    expect(within(regime).getByText('参数未验证｜仅供展示')).toBeVisible();
    expect(within(regime).getByText('工程覆盖保护门槛（95%，参数未验证）')).toBeVisible();

    const gap = screen.getByTestId('market-gap-note');
    expect(gap).toHaveTextContent('无本人行情来源（虚构夹具）');
    expect(gap).toHaveTextContent('无本人成交额来源（虚构夹具）');
    expect(gap).toHaveTextContent('未生成市场环境结论（虚构夹具）');
    expect(container.innerHTML).not.toMatch(/NaN|Infinity|undefined/);
  });

  it('未批准 regime 保持 null 与 market.regime/no_source 一级直显缺口及双未验证提示', async () => {
    mount(path, MARKET_OVERVIEW_REGIME_GATED);
    const regime = await screen.findByTestId('regime-panel');
    expect(regime).toHaveTextContent(/市场状态\s*—/);
    expect(regime).toHaveTextContent('参考仓位区间暂不可用');
    expect(within(regime).getByText('参数未验证｜仅供展示')).toBeVisible();
    expect(within(regime).getByText('工程覆盖保护门槛（95%，参数未验证）')).toBeVisible();
    const gap = screen.getByTestId('market-gap-note');
    expect(gap).toHaveTextContent('F25/G-02 参数未批准，未生成市场环境结论（虚构夹具）');
    expect(gap.querySelector('[data-reason="no_source"]')).not.toBeNull();
  });

  it('已知 regime 与参考仓位区间旁常显双未验证提示', async () => {
    mount(path, { ...base, regime: 'uptrend', regime_position_range: { min_pct: '60', max_pct: '90' } });
    const regime = await screen.findByTestId('regime-panel');
    expect(regime).toHaveTextContent('市场状态 上行');
    expect(regime).toHaveTextContent('参考仓位区间 60–90%');
    expect(within(regime).getByText('参数未验证｜仅供展示')).toBeVisible();
    expect(within(regime).getByText('工程覆盖保护门槛（95%，参数未验证）')).toBeVisible();
  });

  it('初始指数名单为空时显示独立空态，且不请求指数图', async () => {
    const requested = trackIndexBars();
    const { client, container } = mount(path, base);

    expect(await screen.findByTestId('index-strip-empty')).toHaveTextContent('当前没有指数名单');
    expect(screen.queryByRole('list', { name: '主要指数' })).not.toBeInTheDocument();
    expect(container.querySelector('.chart-caption')).toBeNull();
    expect(screen.queryByTestId('index-chart')).not.toBeInTheDocument();
    await client.refetchQueries({ queryKey: ['bars'], type: 'active' });
    expect(requested).toEqual([]);
  });

  it.each([
    { label: '改选新名单第一项', nextIndices: [indexGamma, indexAlpha] },
    { label: '新名单为空时卸掉旧图', nextIndices: [] },
  ])('所选指数被移除后$label', async ({ nextIndices }) => {
    const requested = trackIndexBars();
    const { client, container } = mount(path, { ...base, indices: [indexAlpha, indexBeta] });
    await screen.findByTestId('daily-bars');
    await userEvent.click(within(screen.getByRole('list', { name: '主要指数' })).getByText(indexBeta.name));
    await waitFor(() => expect(requested).toEqual([indexAlpha.security_code, indexBeta.security_code]));
    expect(container.querySelector('.chart-caption')).toHaveTextContent(indexBeta.name);
    const requestCountBeforeRefresh = requested.length;

    let finishResponse!: () => void;
    const pendingResponse = new Promise<void>((resolve) => { finishResponse = resolve; });
    server.use(http.get('/api/v1/market/overview', async () => {
      await pendingResponse;
      return HttpResponse.json({ ...base, indices: nextIndices });
    }));
    const refreshed = client.invalidateQueries({ queryKey: mk.overview });
    try {
      await waitFor(() => expect(client.getQueryState(mk.overview)?.fetchStatus).toBe('fetching'));
      expect(container.querySelector('.chart-caption')).toHaveTextContent(indexBeta.name);
      expect(screen.getByTestId('index-chart')).toBeInTheDocument();
    } finally {
      finishResponse();
      await refreshed;
    }

    if (nextIndices.length) {
      const strip = await screen.findByRole('list', { name: '主要指数' });
      const remainingName = await within(strip).findByText(indexGamma.name);
      expect(remainingName.closest('button')).toHaveAttribute('aria-pressed', 'true');
      expect(container.querySelector('.chart-caption')).toHaveTextContent(indexGamma.name);
      await waitFor(() => expect(requested.slice(requestCountBeforeRefresh)).toEqual([indexGamma.security_code]));
    } else {
      expect(await screen.findByTestId('index-strip-empty')).toHaveTextContent('当前没有指数名单');
      expect(screen.queryByTestId('index-chart')).not.toBeInTheDocument();
      expect(container.querySelector('.chart-caption')).toBeNull();
      expect(requested.slice(requestCountBeforeRefresh)).toEqual([]);
    }
    expect(screen.queryByText(indexBeta.security_code)).not.toBeInTheDocument();
    await client.refetchQueries({ queryKey: ['bars', indexBeta.security_code], type: 'active' });
    expect(requested.slice(requestCountBeforeRefresh)).not.toContain(indexBeta.security_code);
  });

  it('有名单但报价为空时保留卡片和占位，只按对应代码展示来源缺口', async () => {
    trackIndexBars();
    mount(path, {
      ...base,
      indices: [indexBeta],
      data_status: 'unavailable',
      data_as_of: null,
      gaps: [{ ...betaSourceGap, key: 'market.indices' }],
    });
    const card = await screen.findByRole('listitem');
    expect(within(card).getByText(indexBeta.name)).toBeInTheDocument();
    expect(within(card).getByText(indexBeta.security_code)).toBeInTheDocument();
    expect(within(card).getAllByText('—')).toHaveLength(2);
    expect(within(card).getByText('成交 —')).toBeInTheDocument();
    expect(within(card).getByText('无行情时点')).toBeInTheDocument();
    expect(card).not.toHaveTextContent(/\d{2}:\d{2}|行情来源缺口/);
  });

  it('旧批仍显示指数上一收盘时点，按北京时间换算', async () => {
    trackIndexBars();
    const t = '2026-10-30T07:00:00Z';
    mount(path, {
      ...base, indices: [{ ...indexAlpha, t }], data_status: 'stale', data_as_of: t,
      basis: { ...basis, observed_date: '2026-10-30', mode: 'close' },
    });
    const card = await screen.findByRole('listitem');
    expect(within(card).getByTitle('2026-10-30 15:00')).toHaveTextContent('行情时点 15:00');
    expect(card).not.toHaveTextContent('无行情时点');
  });

  it('仅折叠同卡单位核实提示，另一卡原包异常直显，展开不切换指数', async () => {
    trackIndexBars();
    mount(path, {
      ...base, indices: [indexAlpha, indexGamma].map((i) => ({ ...i, amount: null })), data_status: 'partial',
      gaps: [
        { key: `market.indices.${indexAlpha.security_code}`, reason: 'no_source', message: '指数成交额原包字段缺失或异常。' },
        { key: `market.indices.${indexGamma.security_code}`, reason: 'no_source', message: '指数成交额单位核实中。' },
      ],
    });
    const strip = await screen.findByRole('list', { name: '主要指数' });
    const [alpha, gamma] = within(strip).getAllByRole('listitem');
    expect(within(alpha).getByText(/行情来源缺口.*原包字段缺失或异常/)).toBeVisible();
    expect(alpha.querySelector('details')).toBeNull();
    expect(gamma).not.toHaveTextContent('行情来源缺口');
    const explanation = within(gamma).getByText(/原包成交额已存/);
    expect(explanation).not.toBeVisible();
    await userEvent.click(within(gamma).getByText('单位核实中'));
    expect(explanation).toBeVisible();
    expect(within(alpha).getByRole('button')).toHaveAttribute('aria-pressed', 'true');
  });

  it('部分缺失时按卡独立显示时点和来源缺口', async () => {
    trackIndexBars();
    mount(path, {
      ...base, indices: [{ ...indexAlpha, amount: null }, indexBeta], data_status: 'partial',
      gaps: [
        { key: `market.indices.${indexAlpha.security_code}`, reason: 'no_source', message: '合成：缺少虚构成交额来源' },
        betaSourceGap,
      ],
    });
    const strip = await screen.findByRole('list', { name: '主要指数' });
    const [alpha, beta] = within(strip).getAllByRole('listitem');
    expect(alpha).toHaveTextContent(indexAlpha.name);
    expect(beta).toHaveTextContent(indexBeta.name);
    expect(within(alpha).getByTitle('2026-11-02 09:42')).toHaveTextContent('行情时点 09:42');
    expect(alpha).toHaveTextContent('行情来源缺口：无数据源（合成：缺少虚构成交额来源）');
    expect(alpha).not.toHaveTextContent('无行情时点');
    expect(alpha).not.toHaveTextContent(betaSourceGap.message);
    expect(within(beta).getByText('无行情时点')).toBeInTheDocument();
    expect(beta).toHaveTextContent(`行情来源缺口：你的数据证书不可用（${betaSourceGap.message}）`);
    expect(beta).not.toHaveTextContent(/09:42|缺少虚构成交额来源/);
  });

  it('已放行指数展示真实元成交额且无单位核实折叠，未放行指数保持破折号与折叠提示', async () => {
    trackIndexBars();
    const verifiedCard: MarketIndexQuote = { ...indexAlpha, amount: '851878483470' };
    const foldedCard: MarketIndexQuote = {
      ...indexGamma, security_code: '999994.SZ', name: '虚构未放行指数', amount: null,
    };
    mount(path, {
      ...base,
      indices: [verifiedCard, foldedCard],
      data_status: 'partial',
      gaps: [
        { key: `market.indices.${foldedCard.security_code}`, reason: 'no_source', message: '指数成交额单位核实中。' },
      ],
    });
    const strip = await screen.findByRole('list', { name: '主要指数' });
    const [okEl, foldEl] = within(strip).getAllByRole('listitem');
    expect(okEl).toHaveTextContent('成交 8518.78亿');
    expect(within(okEl).queryByText('单位核实中')).toBeNull();
    expect(foldEl).toHaveTextContent('成交 —');
    const details = foldEl.querySelector('details') as HTMLDetailsElement;
    expect(details).not.toBeNull();
    expect(details.open).toBe(false);
    expect(within(foldEl).getByText('单位核实中')).toBeVisible();
  });

  it('稀疏 1m 原样传图，不插值或补零', async () => {
    const bars: Bar[] = ['09:31', '09:33'].map((t) => ({ t: `2026-11-02T${t}:00+08:00`, open: '10', high: '11', low: '9', close: '10', pre_close: null, volume: '1', amount: '10', avg_price: null, is_final: true }));
    server.use(http.get('/api/v1/securities/:code/bars', ({ request }) => {
      const freq = new URL(request.url).searchParams.get('freq')!;
      return HttpResponse.json({ security_code: chartIndex.security_code, name: chartIndex.name, freq, adjust: 'none', items: freq === '1m' ? bars : [], pre_close: null, next_before: null, adjust_as_of: null, data_status: freq === '1m' ? 'partial' : 'unavailable', data_as_of: freq === '1m' ? bars[0].t : null, gaps: [{ key: 'bars', reason: '__proto__', message: '合成：缺 09:32' }] });
    }));
    mount(path, { ...base, indices: MARKET_OVERVIEW.indices.slice(0, 1) });
    await screen.findByTestId('daily-bars');
    await userEvent.click(screen.getByText('分时'));
    expect(await screen.findByTestId('minute-bars')).toHaveTextContent(JSON.stringify(bars));
    expect(screen.getByTestId('chart-gap-note')).toHaveTextContent('未知（合成：缺 09:32）');
  });

  it('首屏直发 d+none 命中指数日K（0 次 qfq），缺少 1m 不从日 K 造数', async () => {
    const requested: string[] = [];
    const daily: Bar = { t: '2026-10-30', open: '10', high: '11', low: '9', close: '10', pre_close: null, volume: null, amount: null, avg_price: null, is_final: true };
    server.use(http.get('/api/v1/securities/:code/bars', ({ request }) => {
      const url = new URL(request.url);
      const freq = url.searchParams.get('freq')!;
      const adjust = url.searchParams.get('adjust')!;
      requested.push(`${freq}:${adjust}`);
      if (adjust === 'qfq') {
        return HttpResponse.json({ security_code: chartIndex.security_code, name: chartIndex.name, freq, adjust: 'qfq', items: [], next_before: null, pre_close: null, adjust_as_of: null, data_status: 'unavailable', data_as_of: null, gaps: [{ key: 'bars', reason: 'no_source', message: '前复权不可用：adjust_held' }] });
      }
      return HttpResponse.json({ security_code: chartIndex.security_code, name: chartIndex.name, freq, adjust: 'none', items: freq === '1m' ? [] : [daily], next_before: null, pre_close: null, adjust_as_of: null,
        data_status: freq === '1m' ? 'unavailable' : 'partial', data_as_of: freq === '1m' ? null : '2026-10-30T15:30:00+08:00', gaps: freq === '1m' ? [{ key: 'bars', reason: 'no_source', message: '合成：缺少 1m' }] : [] });
    }));
    mount(path, { ...base, indices: MARKET_OVERVIEW.indices.slice(0, 1) });
    expect(await screen.findByTestId('daily-bars')).toHaveTextContent(JSON.stringify([daily]));
    expect(screen.getByTestId('chart-adjust-label')).toHaveTextContent('不复权');
    expect(screen.getByTestId('chart-adjust-label')).not.toHaveTextContent('已回落');
    expect(requested).toEqual(['d:none']);
    await userEvent.click(screen.getByText('分时'));
    await waitFor(() => expect(screen.getByTestId('minute-bars')).toHaveTextContent('无分时数据'));
    expect(screen.queryByTestId('daily-bars')).toBeNull();
    expect(screen.getByTestId('chart-gap-note')).toHaveTextContent('合成：缺少 1m');
    expect(requested).toEqual(['d:none', '1m:none']);
  });
});

it('切回市场概览时复核已经过期的交易时段', async () => {
  const { client } = mount('/market', { ...base, session: 'lunch_break' });
  await screen.findByText('午间休市');
  server.use(http.get('/api/v1/market/overview', () => HttpResponse.json({ ...base, session: 'closed' })));

  await client.invalidateQueries({ queryKey: mk.overview, refetchType: 'none' });
  const visibility = vi.spyOn(document, 'visibilityState', 'get');
  try {
    visibility.mockReturnValue('hidden');
    window.dispatchEvent(new Event('visibilitychange'));
    expect(screen.getByText('午间休市')).toBeInTheDocument();
    visibility.mockReturnValue('visible');
    window.dispatchEvent(new Event('visibilitychange'));
    expect(await screen.findByText('已收盘')).toBeInTheDocument();
  } finally {
    visibility.mockRestore();
  }
});
