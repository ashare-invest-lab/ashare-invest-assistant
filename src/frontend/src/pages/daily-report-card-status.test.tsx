import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { ENUMS } from '../api/enums';
import type { DailyReport, DailyReportStock } from '../api/types';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
import { isPlannedFeatureGap } from '../features/daily/gapFields';
import { server } from '../mocks/server';
import { DailyReportPage } from './DailyReportPage';

const DATE = '2026-11-30';
const CLOSE_TIME = `${DATE}T15:00:00+08:00`;
const GENERATED = `${DATE}T17:30:00+08:00`;
const CODE = '999991.SH';
const SUGGESTION_ID = '00000000-0000-4000-8000-000000000011';
const QFQ_ID = `${CODE}:dimension:f.close_qfq`;
const QFQ_GAP = { key: 'f.close_qfq', reason: 'no_source', message: '六维事实缺口：missing_input_or_warmup' } as const;
const ACTIVE_GAP = {
  key: 'pipeline.active_instances_missing',
  reason: 'no_source',
  message: '策略装配缺口；未填造置信度、止损或正式卡批准。',
} as const;

function stockGap(code: string, suffix: string, message: string, reason: DailyReport['gaps'][number]['reason'] = 'no_source') {
  return { key: `stocks.${code}.${suffix}`, reason, message };
}

function stock(overrides: Partial<DailyReportStock> = {}): DailyReportStock {
  return {
    security_code: CODE, name: '合成逐股卡', close: null, change_pct: null,
    data_status: 'unavailable', max_risk_level: null, suggestion_id: null, suggestion: null,
    change_from_previous: null, change_fields: [], highlights: [], invalidation: [], next_watch: [],
    analysis_snapshot_id: null, dimensions: null, ...overrides,
  };
}

function report(stocks: DailyReportStock[], overrides: Partial<DailyReport> = {}): DailyReport {
  return {
    date: DATE, generated_at: GENERATED, data_status: 'partial', data_as_of: null, account_id: null, account: null,
    market: { regime: null, regime_position_range: null, breadth: null, summary: [] },
    reconciliation: { status: 'not_imported', as_of: null, diff_count: 0, important_count: 0 },
    stocks, gaps: [], pending: { plan_drafts: 0, active_reasons: 0 },
    explanation: { source: 'template', text: '合成日报。', llm_call_id: null }, evidence: [], ...overrides,
  };
}

async function mount(snapshot: DailyReport) {
  server.use(
    http.get('/api/v1/daily-reports/:date', () => HttpResponse.json(snapshot)),
    http.get('/api/v1/daily-reports', () => HttpResponse.json({
      items: [{ date: DATE, generated_at: GENERATED, regime: null, reconciliation_status: 'not_imported', stock_count: snapshot.stocks.length }],
      next_cursor: null,
    })),
    http.get('/api/v1/me', () => HttpResponse.json({ role: 'user' })),
  );
  const router = createMemoryRouter([{ path: '/daily-reports/:date', element: <DailyReportPage /> }], {
    initialEntries: [`/daily-reports/${DATE}`],
  });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
  return within(await screen.findByRole('region', { name: /^逐股卡片/ }));
}

it.each([
  { status: 'unavailable', label: '不可用' },
  { status: 'partial', label: '部分缺失' },
] as const)('同一张合成卡的 $status 只说明整卡归档状态', async ({ status, label }) => {
  const cards = await mount(report([stock({
    close: '12.0000', change_pct: '0.00', data_status: status,
    analysis_snapshot_id: '00000000-0000-4000-8000-000000000012',
    dimensions: ENUMS.dimension.map((dimension) => ({
      dimension, data_status: 'unavailable', data_as_of: null, facts: [],
      gaps: dimension === 'technical' ? [QFQ_GAP] : [],
      feature_refs: dimension === 'technical' ? [{ feature_key: 'f.close_qfq', status: null, evidence_ids: [QFQ_ID] }] : [],
    })),
  })], {
    data_as_of: CLOSE_TIME, gaps: [{ ...QFQ_GAP, key: `stocks.${CODE}.technical.f.close_qfq` }],
    evidence: [{
      id: QFQ_ID, key: 'f.close_qfq', value: null, unit: null, provider: 'system', endpoint: null,
      data_as_of: `${DATE}T00:00:00+08:00`, fetched_at: GENERATED, epistemic_type: 'hypothesis',
    }],
  }));
  const card = within(cards.getByTestId(`stc-${CODE}`));
  const quote = card.getByTestId('stc-close');
  expect(quote).toHaveTextContent('归档行情（未复权） · 收盘价 12.0000 · 涨跌幅 0.00%');
  expect(card.getByText('本期未归档策略建议')).toBeVisible();
  expect(card.getByText(/公告风险 · 参数未验证.*K-1 已知局限/)).toBeVisible();
  const dimensions = within(card.getByTestId(`dimensions-${CODE}`));
  await userEvent.click(dimensions.getByText(/六维事实与缺口/));
  for (const dimension of ENUMS.dimension) {
    const section = within(dimensions.getByTestId(`dimension-${CODE}-${dimension}`));
    expect(section.getByText('不可用', { exact: true })).toBeVisible();
    expect(section.getByText(/暂无已知事实/)).toBeVisible();
  }
  expect(dimensions.getByText('缺口 · 前复权收盘价：缺少输入数据或历史数据不足（无数据源）')).toBeVisible();
  const qfq = dimensions.getByTestId(`dimension-evidence-${QFQ_ID}`);
  expect(qfq).toBeVisible();
  expect(qfq).toHaveTextContent('f.close_qfq = —（缺数据）');
  expect(quote.parentElement).toHaveTextContent(`本卡归档状态 ${label}`);
});

it('基本面同因缺项逐一说明，归档原值、证据及不识别的提示原样保留', async () => {
  const keys = ['f.np_yoy_latest', 'f.pe_ttm_pit', 'f.roe_ttm_pit', 'f.ocf_to_np_ttm_pit', 'f.debt_ratio_pit', 'f.pb_pit'];
  const id = `${CODE}:dimension:f.np_yoy_latest`;
  const fact = '归母净利润（年初至报告期末累计）：三季报 2025-09-30 = -13.25 元';
  const cards = await mount(report([stock({
    dimensions: ENUMS.dimension.map((dimension) => dimension === 'fundamental' ? {
      dimension, data_status: 'partial', data_as_of: CLOSE_TIME,
      facts: [{ text: fact, expr: null, evidence_ids: [] }],
      feature_refs: [{ feature_key: keys[0], status: null, evidence_ids: [id] }],
      gaps: [
        ...keys.map((key) => ({ key, reason: 'no_source' as const, message: '六维事实缺口：source_unavailable' })),
        { key: 'financials.net_profit', reason: 'upstream_error', message: 'financial_versions_unreadable' },
        { key: 'f.future', reason: 'not_applicable', message: '六维事实缺口：source_unavailable' },
        { key: 'f.pb_pit', reason: 'quota_deferred', message: '归档提示：稍后再查' },
      ],
    } : { dimension, data_status: 'unavailable', data_as_of: null, facts: [], feature_refs: [], gaps: [] }),
  })], {
    evidence: [{ id, key: keys[0], value: null, unit: null, provider: 'system', endpoint: null,
      data_as_of: CLOSE_TIME, fetched_at: GENERATED, epistemic_type: 'hypothesis' }],
  }));
  const dimensions = within(cards.getByTestId(`dimensions-${CODE}`));
  await userEvent.click(dimensions.getByText(/六维事实与缺口/));
  const section = within(dimensions.getByTestId(`dimension-${CODE}-fundamental`));
  expect(section.getByText(fact)).toBeVisible();
  expect(section.getByText('缺口 · 最新一期归母净利润同比：缺数据，暂不可比较（无数据源）')).toBeVisible();
  for (const label of ['市盈率（近12个月）', '净资产收益率（近12个月）', '经营现金流净额与归母净利润之比（近12个月）', '资产负债率', '市净率']) {
    expect(section.getByText(`缺口 · ${label}：未取得可用数据（无数据源）`)).toBeVisible();
  }
  expect(section.getByText('缺口 · 归母净利润（年初至报告期末累计）：无法读取财报版本（上游错误）')).toBeVisible();
  expect(section.getByText('缺口 · 不适用：六维事实缺口：source_unavailable')).toBeVisible();
  expect(section.getByText(/市净率.*配额顺延.*归档提示：稍后再查/)).toBeVisible();
  const evidence = dimensions.getByTestId(`dimension-evidence-${id}`);
  expect(section.getByRole('link', { name: `证据 ${id}` })).toHaveAttribute('href', '#' + evidence.id);
  expect(evidence).toHaveTextContent('f.np_yoy_latest = —（缺数据）');
});

it('只有盘后装配缺口时，缺少建议保持未知的实例状态', async () => {
  const cards = await mount(report([stock({ close: '12.3400', change_pct: null })], {
    data_as_of: CLOSE_TIME,
    gaps: [{ key: 'pipeline.analysis', reason: 'no_source', message: '盘后策略装配尚无本人完成记录。' }],
  }));
  const card = within(cards.getByTestId(`stc-${CODE}`));
  expect(card.getByTestId('stc-close')).toHaveTextContent('收盘价 12.3400 · 涨跌幅 —（缺数据）');
  expect(card.getByText('无比较基准 · 见数据缺口')).toBeVisible();
  expect(card.queryByText(/启用的策略实例/)).not.toBeInTheDocument();
  expect(card.getByText('本期未归档策略建议')).toBeVisible();
});

it('只凭本期明确的启用实例缺口说明装配状态，个股缺价不填零', async () => {
  const cards = await mount(report([stock()], { gaps: [ACTIVE_GAP] }));
  const card = within(cards.getByTestId(`stc-${CODE}`));
  expect(card.getByTestId('stc-close')).toHaveTextContent('收盘价 —（缺数据） · 涨跌幅 —（缺数据）');
  expect(card.getByText('本期未归档策略建议 · 盘后装配未找到启用的策略实例')).toBeVisible();
});

it('已归档建议无动作时保留建议入口和部分缺失状态', async () => {
  const cards = await mount(report([stock({
    data_status: 'partial', suggestion_id: SUGGESTION_ID,
    suggestion: {
      id: SUGGESTION_ID, created_at: GENERATED, status: 'active', consensus: 'none',
      actions: [], executability_status: 'not_applicable', divergent_dimensions: [], top_score: null,
    },
  })]));
  const card = within(cards.getByTestId(`stc-${CODE}`));
  expect(card.getByRole('link', { name: /查看候选信号卡/ })).toHaveAttribute('href', `/suggestions/${SUGGESTION_ID}`);
  expect(card.getByText('本期未归档策略动作')).toBeVisible();
  expect(card.queryByText(/启用的策略实例|未归档策略建议/)).not.toBeInTheDocument();
  expect(card.getByText('本卡归档状态', { exact: false })).toHaveTextContent('本卡归档状态 部分缺失');
});

it('已移出行仍显示移出状态及允许保留的当日归档行情', async () => {
  const cards = await mount(report([stock({
    change_from_previous: 'removed', close: '12.3400', change_pct: '0.00', data_status: 'partial',
  })], { data_as_of: CLOSE_TIME, gaps: [ACTIVE_GAP] }));
  const card = within(cards.getByTestId(`stc-${CODE}`));
  expect(card.getByText('已移出', { exact: true })).toBeVisible();
  expect(card.getByText('已移出持仓与自选，本期不再生成策略结论')).toBeVisible();
  expect(card.getByTestId('stc-close')).toHaveTextContent('收盘价 12.3400 · 涨跌幅 0.00%');
  expect(card.queryByText(/启用的策略实例|未归档策略建议/)).not.toBeInTheDocument();
});

it('顶部按归档条目解释缺口，六维、本人建议、账户和策略按完整证券代码去重', async () => {
  const fields = [
    ['technical.f.close_qfq', '技术', '前复权收盘价'],
    ['capital.f.amount', '资金', '成交额'],
    ['fundamental.financials.net_profit', '基本面', '归母净利润（年初至报告期末累计）'],
    ['sentiment.f.is_limit_up_close', '情绪', '当日收盘是否涨停'],
    ['sector_market.f.ind_rs20', '板块与大盘', '所属行业近20个交易日相对强度'],
    ['news.f.ann_risk_count_10d', '消息', '近10个交易日命中风险关键词的公告数'],
  ];
  const gaps = [
    ...fields.map(([suffix]) => `stocks.${CODE}.${suffix}`),
    `stocks.${CODE}.capital.f.amount`, 'stocks.999992.SH.capital.f.amount',
    `stocks.${CODE}`, 'account.999992.SH.price', 'pipeline.daily_bar_conflict:999993.SH:2026-11-30',
    'market', 'f.market_regime_idx', 'stocks.change_from_previous',
  ].map((key, i) => ({ key, reason: 'no_source' as const, message: `合成归档说明 ${i}` }));
  await mount(report([stock()], { gaps }));
  const alert = within(screen.getByTestId('report-gaps'));
  const details = alert.getByTestId('report-gap-details');
  expect(details).not.toHaveAttribute('open');
  expect(alert.getByText(/数据缺口 14 项/)).toBeVisible();
  expect(alert.getByText(/涉及 3 只股票/)).toBeVisible();
  for (const part of ['六维事实 8 项', '本人建议 1 项', '账户 1 项', '策略装配 1 项', '市场 2 项', '前期对比 1 项']) {
    expect(alert.getByText(new RegExp(part))).toBeVisible();
  }
  await userEvent.click(within(details).getByText('查看全部 14 项缺口与来源说明'));
  for (const [, group, field] of fields) {
    const section = within(details).getByRole('region', { name: group });
    expect(within(section).getAllByText(field)[0]).toBeVisible();
  }
  const capital = within(within(details).getByRole('region', { name: '资金' }));
  expect(capital.getByRole('heading')).toHaveTextContent('资金 · 3 项 · 2 只股票');
  expect(capital.getAllByText(`stocks.${CODE}.capital.f.amount`)).toHaveLength(2);
  expect(within(details).getByText('大盘状态（沪深300指数）')).toBeVisible();
  expect(within(details).getAllByRole('listitem')).toHaveLength(gaps.length);
  for (const gap of gaps) expect(within(details).getByText(gap.message)).toBeVisible();
});

it('旧稿未知条目保留原键与原因，停牌单列且不增加缺口涉及的股票数', async () => {
  await mount(report([stock()], { gaps: [
    { ...QFQ_GAP, key: `stocks.${CODE}.technical.f.close_qfq` },
    { key: 'legacy.field', reason: 'upstream_error', message: '旧稿原文' },
    { key: 'stocks.999992.SH.bars', reason: 'suspended', message: '合成停牌' },
  ] }));
  const alert = within(screen.getByTestId('report-gaps'));
  expect(alert.getByText(/数据缺口 2 项/)).toBeVisible();
  expect(alert.getByText(/涉及 1 只股票/)).toBeVisible();
  expect(alert.getByText(/停牌说明 1 项（不计入缺口）/)).toBeVisible();
  await userEvent.click(alert.getByText('查看全部 3 项数据与来源说明'));
  const technical = within(alert.getByRole('region', { name: '技术' }));
  expect(technical.getByText('缺少输入数据或历史数据不足')).toBeVisible();
  expect(technical.getByText(QFQ_GAP.message)).toBeVisible();
  const other = within(alert.getByRole('region', { name: '其他（未识别）' }));
  for (const text of ['legacy.field', '上游错误', '旧稿原文']) expect(other.getByText(text)).toBeVisible();
  expect(within(alert.getByRole('region', { name: '停牌说明' })).getByText('合成停牌')).toBeVisible();
});

it('只有停牌说明时不显示缺口数量或缺口涉及股票数', async () => {
  await mount(report([stock()], { gaps: [
    { key: `stocks.${CODE}.bars`, reason: 'suspended', message: '合成停牌' },
  ] }));
  const alert = within(screen.getByTestId('report-gaps'));
  expect(alert.getByText('已确认停牌')).toBeVisible();
  expect(alert.queryByText(/数据缺口|涉及/)).toBeNull();
  await userEvent.click(alert.getByText('查看全部 1 项数据与来源说明'));
  expect(alert.getByRole('region', { name: '停牌说明' })).toHaveTextContent('合成停牌');
});

it('顶层没有缺口时不从逐股维度重建缺口', async () => {
  await mount(report([stock({
    dimensions: ENUMS.dimension.map((dimension) => ({
      dimension, data_status: 'unavailable', data_as_of: null, facts: [], feature_refs: [], gaps: [QFQ_GAP],
    })),
  })]));
  expect(screen.queryByTestId('report-gaps')).toBeNull();
});

it('归档时缺少日线单列，策略装配与日线缺口保留各自的原文', async () => {
  const keys = ['pipeline.daily_bars_missing:999991.SH', 'pipeline.daily_bars_missing:999992.SH'];
  const barMessage = '截止前缺少当日已确认收盘日线。';
  await mount(report([stock()], { gaps: [
    ...keys.map((key) => ({ key, reason: 'no_source' as const, message: barMessage })), ACTIVE_GAP,
  ] }));
  const alert = within(screen.getByTestId('report-gaps'));
  expect(alert.getByText(/涉及 2 只股票 · 日线 2 项 · 策略装配 1 项/)).toBeVisible();
  await userEvent.click(alert.getByText('查看全部 3 项缺口与来源说明'));
  const bars = within(alert.getByRole('region', { name: '日线' }));
  expect(bars.getAllByText('归档时缺少当日日线')).toHaveLength(2);
  for (const key of keys) expect(bars.getByText(key)).toBeVisible();
  expect(bars.getAllByText(barMessage)).toHaveLength(2);
  const pipeline = within(alert.getByRole('region', { name: '策略装配' }));
  expect(pipeline.getByText(ACTIVE_GAP.key)).toBeVisible();
  expect(pipeline.getByText('启用中的策略实例')).toBeVisible();
  expect(pipeline.getByText(ACTIVE_GAP.message)).toBeVisible();
});

it('顶部成交额单位待核同时显示中文与归档原文', async () => {
  const key = `stocks.${CODE}.capital.f.amount`;
  const message = '六维事实缺口：documented_unit_scope_pending_live_verification';
  await mount(report([stock()], { gaps: [{ key, message, reason: 'no_source' }] }));
  const details = within(screen.getByTestId('report-gap-details'));
  await userEvent.click(details.getByText('查看全部 1 项缺口与来源说明'));
  for (const text of ['归档时成交额单位待核', key, message]) expect(details.getByText(text)).toBeVisible();
});

it('四类日线流水线缺口（含无代码的 daily_bars_not_ready）全部归入日线组，真实策略缺口留在策略装配', async () => {
  const barGaps = [
    { key: 'pipeline.daily_bars_missing:999991.SH', field: '归档时缺少当日日线', message: '截止前缺少当日已确认收盘日线。' },
    { key: 'pipeline.daily_bars_after_asof:999992.SH', field: '归档时当日日线晚于截止', message: '当日收盘日线晚于截止时间到达，未纳入本期分析。' },
    { key: 'pipeline.daily_bars_not_final:999993.SH', field: '归档时当日日线未确认终值', message: '截止前当日日线尚未确认为收盘终值，未纳入本期分析。' },
    { key: 'pipeline.daily_bars_not_ready', field: '归档时本人当日日线未就绪', message: '截止前本人当日收盘日线尚未就绪。' },
  ];
  const conflictGap = {
    key: 'pipeline.daily_bar_conflict:999994.SH:2026-11-30',
    reason: 'no_source' as const,
    message: ACTIVE_GAP.message,
  };
  await mount(report([stock()], {
    gaps: [
      ...barGaps.map(({ key, message }) => ({ key, reason: 'no_source' as const, message })),
      ACTIVE_GAP,
      conflictGap,
    ],
  }));
  const alert = within(screen.getByTestId('report-gaps'));
  expect(alert.getByText(/涉及 4 只股票 · 日线 4 项 · 策略装配 2 项/)).toBeVisible();
  await userEvent.click(alert.getByText('查看全部 6 项缺口与来源说明'));
  const bars = within(alert.getByRole('region', { name: '日线' }));
  expect(bars.getByRole('heading')).toHaveTextContent('日线 · 4 项 · 3 只股票');
  for (const { key, field, message } of barGaps) {
    expect(bars.getByText(field)).toBeVisible();
    expect(bars.getByText(message)).toBeVisible();
    expect(bars.getByText(key)).toBeVisible();
  }
  const pipeline = within(alert.getByRole('region', { name: '策略装配' }));
  expect(pipeline.getByRole('heading')).toHaveTextContent('策略装配 · 2 项 · 1 只股票');
  expect(pipeline.getByText(ACTIVE_GAP.key)).toBeVisible();
  expect(pipeline.getByText(conflictGap.key)).toBeVisible();
  for (const { key } of barGaps) expect(pipeline.queryByText(key)).toBeNull();
});

it('G11 混合当日运行缺口与 已接入 3B 与 3C/3D 待接入特征占位时双层折叠、总数与原文守恒', async () => {
  const unavailable = '六维事实缺口：source_unavailable';
  const unverified = '六维事实缺口：unit_identity_or_frozen_producer_unverified';
  const runtimeGaps = [
    { key: 'pipeline.daily_bars_missing:999991.SH', reason: 'no_source' as const, message: '截止前缺少当日已确认收盘日线。' },
    { key: 'pipeline.daily_bars_after_asof:999992.SH', reason: 'no_source' as const, message: '当日收盘日线晚于截止时间到达，未纳入本期分析。' },
    { key: 'pipeline.daily_bars_not_final:999993.SH', reason: 'no_source' as const, message: '截止前当日日线尚未确认为收盘终值，未纳入本期分析。' },
    { key: 'pipeline.daily_bars_not_ready', reason: 'no_source' as const, message: '截止前本人当日收盘日线尚未就绪。' },
    ACTIVE_GAP,
    { key: 'f.market_regime_idx', reason: 'no_source' as const, message: '沪深300指数历史预热不足' },
    stockGap('999991.SH', 'technical.f.close_qfq', '六维事实缺口：adjust_not_run'),
    stockGap('999991.SH', 'fundamental.f.np_yoy_latest', unavailable),
    // G1 已接通生产口：f.market_regime 移出待接入白名单，归入当日运行缺口
    stockGap('999991.SH', 'sector_market.f.market_regime', unavailable),
    stockGap('999991.SH', 'news.f.ann_risk_count_10d', unverified),
  ];
  const suspendedGap = stockGap('999992.SH', 'bars', '合成停牌说明', 'suspended');
  const valuationGaps = [
    stockGap('999991.SH', 'fundamental.f.pe_ttm_pit', unavailable),
    stockGap('999991.SH', 'fundamental.f.pb_pit', unavailable),
    stockGap('999991.SH', 'fundamental.f.roe_ttm_pit', unavailable),
    stockGap('999991.SH', 'fundamental.f.debt_ratio_pit', unavailable),
    stockGap('999991.SH', 'fundamental.f.ocf_to_np_ttm_pit', unavailable),
    stockGap('999992.SH', 'fundamental.f.pe_ttm_pit', unavailable),
  ];
  runtimeGaps.push(stockGap('999991.SH', 'capital.f.main_net_20d', unverified));
  runtimeGaps.push(stockGap('999992.SH', 'capital.f.main_net_20d', unverified));
  const plannedGaps = [
    stockGap('999991.SH', 'sector_market.f.ind_rs20', unverified),
    stockGap('999991.SH', 'sector_market.f.sw_l1', '六维事实缺口：sw_l1_v9_pending'),
  ];
  const allGaps = [...runtimeGaps, ...valuationGaps, suspendedGap, ...plannedGaps];
  await mount(report([stock()], { gaps: allGaps }));

  expect(screen.getByRole('link', { name: '数据缺口（20）' })).toBeVisible();
  const alertEl = screen.getByTestId('report-gaps');
  const alert = within(alertEl);
  expect(alert.getByText('数据缺口 20 项（缺失不臆测；相关维度标为“未知”）')).toBeVisible();
  expect(alert.getByTestId('report-gap-runtime-summary')).toHaveTextContent(
    '当日运行缺口 18 项 · 涉及 3 只股票 · 日线 4 项 · 策略装配 1 项 · 市场 1 项 · 六维事实 12 项',
  );
  expect(alert.getByTestId('report-gap-planned-summary')).toHaveTextContent(
    '未立项/待接入特征占位 2 项 · 涉及 1 只股票（申万行业尚未接入生产源，默认折叠，不计为已就绪） · 另有停牌说明 1 项（不计入缺口）',
  );

  const details = alert.getByTestId('report-gap-details');
  expect(details).not.toHaveAttribute('open');
  expect(details.querySelectorAll('li')).toHaveLength(allGaps.length);
  for (const gap of allGaps) {
    expect(alertEl.textContent).toContain(gap.key);
    expect(alertEl.textContent).toContain(gap.message);
  }

  await userEvent.click(within(details).getByText('查看全部 21 项数据与来源说明'));
  expect(details).toHaveAttribute('open');

  const runtimeTier = within(alert.getByTestId('report-gap-tier-runtime'));
  expect(runtimeTier.getByRole('region', { name: '日线' })).toBeVisible();
  expect(runtimeTier.getByRole('region', { name: '基本面' })).toBeVisible();
  expect(runtimeTier.getByRole('region', { name: '停牌说明' })).toBeVisible();
  expect(runtimeTier.getByText('stocks.999991.SH.fundamental.f.np_yoy_latest')).toBeVisible();
  expect(runtimeTier.getByText('stocks.999991.SH.sector_market.f.market_regime')).toBeVisible();
  expect(runtimeTier.getByText('f.market_regime_idx')).toBeVisible();
  expect(runtimeTier.getByText('stocks.999991.SH.news.f.ann_risk_count_10d')).toBeVisible();
  for (const gap of valuationGaps) expect(runtimeTier.getByText(gap.key)).toBeVisible();

  const plannedTier = alert.getByTestId('report-gap-tier-planned');
  expect(plannedTier).not.toHaveAttribute('open');
  expect(within(plannedTier).queryByText('stocks.999991.SH.fundamental.f.pe_ttm_pit')).toBeNull();
  expect(within(plannedTier).queryByText('stocks.999991.SH.sector_market.f.market_regime')).toBeNull();
  expect(within(plannedTier).getByText('stocks.999991.SH.sector_market.f.ind_rs20')).not.toBeVisible();
  expect(runtimeTier.getByText('stocks.999991.SH.capital.f.main_net_20d')).toBeVisible();

  await userEvent.click(within(plannedTier).getByText('查看未立项/待接入特征占位（2 项 · 1 只股票 · 尚未接入生产源）'));
  expect(plannedTier).toHaveAttribute('open');
  for (const name of ['待接入 · 板块与大盘']) {
    expect(within(plannedTier).getByRole('region', { name })).toBeVisible();
  }
  for (const gap of plannedGaps) {
    expect(within(plannedTier).getByText(gap.key)).toBeVisible();
  }
});

it('仅有待接入特征占位且无运行缺口时，仍保留总缺口数并明确提示运行链无缺口', async () => {
  const gaps = [
    stockGap('999991.SH', 'sector_market.f.sw_l1', '六维事实缺口：sw_l1_v9_pending'),
    stockGap('999991.SH', 'sector_market.f.ind_rs20', '六维事实缺口：unit_identity_or_frozen_producer_unverified'),
  ];
  await mount(report([stock()], { gaps }));
  const alert = within(screen.getByTestId('report-gaps'));
  expect(alert.getByText('数据缺口 2 项（缺失不臆测；相关维度标为“未知”）')).toBeVisible();
  expect(alert.getByTestId('report-gap-runtime-summary')).toHaveTextContent('当日运行缺口 0 项 · 当日已接入运行链无缺口');
  await userEvent.click(alert.getByText('查看全部 2 项缺口与来源说明'));
  expect(within(alert.getByTestId('report-gap-tier-runtime')).getByText('当日已接入运行链无运行缺口。')).toBeVisible();
  expect(alert.getByTestId('report-gap-tier-planned')).not.toHaveAttribute('open');
});

it('禁止将运行故障或已接入特征误折入二级待接入折叠区', async () => {
  for (const key of ['f.pe_ttm_pit', 'f.pb_pit', 'f.roe_ttm_pit', 'f.debt_ratio_pit', 'f.ocf_to_np_ttm_pit']) {
    expect(isPlannedFeatureGap('fundamental', key, 'no_source', '六维事实缺口：source_unavailable')).toBe(false);
  }
  expect(isPlannedFeatureGap('sector_market', 'f.market_regime', 'no_source', '六维事实缺口：source_unavailable')).toBe(false);
  expect(isPlannedFeatureGap('fundamental', 'f.pe_ttm_pit', 'no_source', '六维事实缺口：financial_pit_receipt_unavailable')).toBe(false);
  expect(isPlannedFeatureGap('fundamental', 'f.pe_ttm_pit', 'upstream_error', '六维事实缺口：source_unavailable')).toBe(false);
  expect(isPlannedFeatureGap('fundamental', 'f.pb_pit', 'quota_deferred', '六维事实缺口：source_unavailable')).toBe(false);
  expect(isPlannedFeatureGap('fundamental', 'f.np_yoy_latest', 'no_source', '六维事实缺口：source_unavailable')).toBe(false);
  expect(isPlannedFeatureGap('sector_market', 'f.market_regime_idx', 'no_source', '六维事实缺口：source_unavailable')).toBe(false);
  expect(isPlannedFeatureGap('capital', 'f.main_net_20d', 'no_source', '六维事实缺口：source_unavailable')).toBe(false);
  expect(isPlannedFeatureGap('technical', 'f.pe_ttm_pit', 'no_source', '六维事实缺口：source_unavailable')).toBe(false);
  expect(isPlannedFeatureGap('sector_market:f', 'market_regime', 'no_source', '六维事实缺口：source_unavailable')).toBe(false);

  const unavailable = '六维事实缺口：source_unavailable';
  const nonPlannedRuntimeGaps = [
    stockGap('999991.SH', 'fundamental.f.pe_ttm_pit', '六维事实缺口：financial_pit_receipt_unavailable'),
    stockGap('999992.SH', 'fundamental.f.pe_ttm_pit', unavailable, 'upstream_error'),
    stockGap('999993.SH', 'fundamental.f.pb_pit', unavailable, 'quota_deferred'),
    stockGap('999991.SH', 'fundamental.f.np_yoy_latest', unavailable),
    { key: 'f.market_regime_idx', reason: 'no_source' as const, message: unavailable },
    stockGap('999991.SH', 'sector_market.f.market_regime_idx', unavailable),
    stockGap('999991.SH', 'capital.f.main_net_20d', unavailable),
    stockGap('999991.SH', 'sector_market.f.market_regime', unavailable),
    stockGap('999991.SH', 'sector_market.f.market_regime', '六维事实缺口：upstream_null_reason'),
  ];
  const sentinelPlanned = stockGap(
    '999994.SH',
    'sector_market.f.ind_rs20',
    '六维事实缺口：unit_identity_or_frozen_producer_unverified',
  );
  await mount(report([stock()], { gaps: [...nonPlannedRuntimeGaps, sentinelPlanned] }));

  const alert = within(screen.getByTestId('report-gaps'));
  expect(alert.getByTestId('report-gap-runtime-summary')).toHaveTextContent('当日运行缺口 9 项');
  expect(alert.getByTestId('report-gap-planned-summary')).toHaveTextContent('未立项/待接入特征占位 1 项 · 涉及 1 只股票');
  await userEvent.click(alert.getByText('查看全部 10 项缺口与来源说明'));

  const runtimeTier = within(alert.getByTestId('report-gap-tier-runtime'));
  const plannedTier = within(alert.getByTestId('report-gap-tier-planned'));
  for (const gap of nonPlannedRuntimeGaps) {
    expect(runtimeTier.getAllByText(gap.key)[0]).toBeVisible();
    expect(plannedTier.queryByText(gap.key)).toBeNull();
  }
  expect(plannedTier.getByText(sentinelPlanned.key)).toBeInTheDocument();
  expect(runtimeTier.queryByText(sentinelPlanned.key)).toBeNull();
});

it('申万周快照未验证提示在折叠区外，双包缺证进入运行缺口', async () => {
  const gap = stockGap('999991.SH', 'sector_market.f.sw_l1', '六维事实缺口：sw_l1_proof_invalid');
  await mount(report([stock()], { gaps: [gap, stockGap('999992.SH', 'sector_market.f.ind_rs20', '六维事实缺口：unit_identity_or_frozen_producer_unverified')] }));
  const notice = screen.getByTestId('sw-l1-notice');
  expect(notice).toBeVisible();
  expect(notice.closest('details')).toBeNull();
  expect(notice).toHaveTextContent('参数未验证｜仅供展示（申万周快照/PIT，不解除策略门禁）');
  expect(screen.getByTestId('report-gap-runtime-summary')).toHaveTextContent('当日运行缺口 1 项');
  expect(isPlannedFeatureGap('sector_market', 'f.sw_l1', 'no_source', '六维事实缺口：unit_identity_or_frozen_producer_unverified')).toBe(false);
});

it('日报大盘环境在有账户与无账户、已知与缺数时均常显双未验证提示', async () => {
  await mount(report([stock()], {
    account: null,
    market: { regime: 'uptrend', regime_position_range: { min_pct: '60', max_pct: '90' }, breadth: null, summary: [] },
  }));
  const noAcctRegime = screen.getByTestId('report-market-regime');
  expect(screen.getByTestId('report-no-account')).toBeVisible();
  expect(noAcctRegime).toBeVisible();
  expect(noAcctRegime).toHaveTextContent('上行');
  expect(noAcctRegime).toHaveTextContent('参考仓位区间 60–90%');
  expect(noAcctRegime).toHaveTextContent('参数未验证｜仅供展示');
  expect(noAcctRegime).toHaveTextContent('工程覆盖保护门槛（95%，参数未验证）');
});

it('缺证时在大盘结论旁直显归档 market.gaps 明细，顶层只含市场合并项', async () => {
  const message = '前一开市日缺少可证宽度';
  await mount(report([stock()], {
    gaps: [{ key: 'market', reason: 'no_source', message: '市场数据不足' }],
    market: {
      regime: null, regime_position_range: null, breadth: null, summary: [],
      gaps: [{ key: 'market.regime', reason: 'no_source', message }],
    },
  }));
  expect(screen.getByTestId('report-regime-gap')).toBeVisible();
  expect(screen.getByTestId('report-regime-gap')).toHaveTextContent(message);
  expect(screen.getByText('宽度阈值 0.50 / 0.40（参数未验证）')).toBeVisible();
});
