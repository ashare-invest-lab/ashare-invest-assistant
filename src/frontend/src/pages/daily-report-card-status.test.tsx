import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { ENUMS } from '../api/enums';
import type { DailyReport, DailyReportStock } from '../api/types';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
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
