import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { ENUMS } from '../api/enums';
import type { DailyReport, DailyReportStock, Gap, QuoteItem } from '../api/types';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
import { fmtTime } from '../lib/format';
import { server } from '../mocks/server';
import { DailyReportPage } from './DailyReportPage';

const DATE = '2026-10-20';
const GENERATED = `${DATE}T17:32:00+08:00`;
const AS_OF = `${DATE}T06:55:00Z`;
const EVIDENCE_AT = `${DATE}T15:00:00+08:00`;
const FETCHED = `${DATE}T15:14:00+08:00`;
const DIMENSION_AT = `${DATE}T15:04:00+08:00`;
const MARKET_AT = `${DATE}T15:13:00+08:00`;
const CODE_A = '999991.SH';
const CODE_B = '999992.SH';
const CODE_C = '999993.SH';
const CODE_REMOVED = '999994.SH';
const CODE_DIMENSION = '999995.SH';
const CODE_PARTIAL = '999996.SH';
const CODE_SUSPENDED = '999997.SH';
const CODE_UNAVAILABLE = '999998.SH';
const EVIDENCE_ID = `${CODE_A}:close`;
const SUGGESTION_ID = '00000000-0000-4000-8000-000000000001';

function stock(security_code: string, name: string, fields: Partial<DailyReportStock> = {}): DailyReportStock {
  return {
    security_code, name, close: '11.11', change_pct: '1.25', data_status: 'fresh', max_risk_level: null,
    suggestion_id: null, suggestion: null, change_from_previous: 'unchanged', change_fields: [],
    highlights: [], invalidation: [], next_watch: [], analysis_snapshot_id: null, dimensions: null,
    ...fields,
  };
}

function report(): DailyReport {
  return {
    date: DATE, generated_at: GENERATED, data_as_of: AS_OF, data_status: 'partial', account_id: null,
    market: { regime: null, regime_position_range: null, breadth: null, summary: [] },
    account: null,
    reconciliation: { status: 'not_imported', as_of: null, diff_count: 0, important_count: 0 },
    stocks: [stock(CODE_A, '虚构股票甲')],
    pending: { plan_drafts: 0, active_reasons: 0 },
    explanation: { source: 'template', text: '虚构日报原始说明。', llm_call_id: null },
    evidence: [{
      id: EVIDENCE_ID, key: 'close', value: '11.11', unit: '元', provider: 'system', endpoint: null,
      data_as_of: EVIDENCE_AT, fetched_at: FETCHED, epistemic_type: 'fact',
    }],
    gaps: [{ key: 'news', reason: 'no_source', message: '虚构报告没有新闻来源。' }],
  };
}

async function mount(snapshot: DailyReport) {
  server.use(
    http.get('/api/v1/daily-reports/:date', () => HttpResponse.json(snapshot)),
    http.get('/api/v1/daily-reports', () => HttpResponse.json({
      items: [{ date: snapshot.date, generated_at: snapshot.generated_at, regime: null,
        reconciliation_status: snapshot.reconciliation.status, stock_count: snapshot.stocks.length }],
      next_cursor: null,
    })),
    http.get('/api/v1/me', () => HttpResponse.json({ role: 'user' })),
  );
  const router = createMemoryRouter([{ path: '/daily-reports/:date', element: <DailyReportPage /> }], {
    initialEntries: [`/daily-reports/${snapshot.date}`],
  });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
  return within(await screen.findByTestId('daily-report'));
}

function dimensions(gaps: Gap[] = []): NonNullable<DailyReportStock['dimensions']> {
  return ENUMS.dimension.map((dimension) => ({
    dimension, feature_refs: [], gaps: dimension === 'capital' ? gaps : [],
    data_status: dimension === 'technical' ? 'fresh' : 'unavailable',
    data_as_of: dimension === 'technical' ? DIMENSION_AT : null,
    facts: dimension === 'technical' ? [{ text: '虚构收盘事实', expr: null, evidence_ids: [EVIDENCE_ID] }] : [],
  }));
}

function withMarketTime(snapshot: DailyReport, data_as_of: string | null) {
  return { ...snapshot, market: { ...snapshot.market, data_as_of, data_status: 'partial' as const, gaps: [], basis: null } };
}

it('生成、顶层、市场、证据与六维时点分别可读', async () => {
  const snapshot = withMarketTime(report(), MARKET_AT);
  snapshot.stocks[0].dimensions = dimensions();
  const page = await mount(snapshot);
  const info = within(page.getByRole('group', { name: '日报快照信息' }));
  expect(info.getByText(`生成于 ${fmtTime(GENERATED)}`)).toBeVisible();
  expect(info.getByText(`数据截至 ${fmtTime(AS_OF)}`)).toBeVisible();
  expect(info.queryByText(`数据截至 ${fmtTime(GENERATED)}`)).not.toBeInTheDocument();
  expect(page.getByText(`市场数据时点 ${fmtTime(MARKET_AT)}`)).toBeVisible();

  const evidence = within(page.getByRole('region', { name: '证据时点' }));
  await userEvent.click(evidence.getByText('查看 1 项证据时点'));
  expect(evidence.getByText(EVIDENCE_ID)).toBeVisible();
  expect(evidence.getByText(fmtTime(EVIDENCE_AT))).toBeVisible();
  expect(evidence.getByText(fmtTime(FETCHED))).toBeVisible();

  const sixDimensions = within(page.getByTestId(`dimensions-${CODE_A}`));
  await userEvent.click(sixDimensions.getByText('六维事实与缺口（不是策略结论）'));
  expect(within(sixDimensions.getByTestId(`dimension-${CODE_A}-technical`)).getByText(`数据时点：${fmtTime(DIMENSION_AT)}`)).toBeVisible();
  expect(within(sixDimensions.getByTestId(`dimension-${CODE_A}-news`)).getByText('数据时点：—（无来源）')).toBeVisible();
});

it.each(['缺键', '显式 null'] as const)('旧快照的顶层空时点与市场%s均不回填生成时刻', async (marketTime) => {
  const snapshot = { ...report(), data_as_of: null, evidence: [] };
  const page = await mount(marketTime === '显式 null' ? withMarketTime(snapshot, null) : snapshot);
  const info = within(page.getByRole('group', { name: '日报快照信息' }));
  expect(info.getByText(`生成于 ${fmtTime(GENERATED)}`)).toBeVisible();
  expect(info.getByText('数据截至 —（无来源）')).toBeVisible();
  expect(page.getByText('市场数据时点 —（无来源）')).toBeVisible();
  expect(page.queryByText(`数据截至 ${fmtTime(GENERATED)}`)).not.toBeInTheDocument();
  expect(page.queryByText(`市场数据时点 ${fmtTime(GENERATED)}`)).not.toBeInTheDocument();
});

it('逐股三态可并列，区分本股缺口、六维缺口、研究状态未验证、停牌与已移出', async () => {
  const snapshot = report();
  const suspended: Gap = { key: `stocks.${CODE_SUSPENDED}.bars`, reason: 'suspended', message: '虚构股票仅有停牌说明。' };
  snapshot.gaps.push(
    { key: `stocks.${CODE_B}.capital.f.main_net_20d`, reason: 'no_source', message: '虚构股票乙缺少资金流。' },
    suspended,
    { ...suspended, key: `stocks.${CODE_UNAVAILABLE}.bars` },
  );
  snapshot.stocks = [
    stock(CODE_A, '虚构股票甲', {
      suggestion_id: SUGGESTION_ID,
      suggestion: { id: SUGGESTION_ID, created_at: GENERATED, status: 'active', consensus: 'single',
        actions: [{ strategy_key: 'synthetic', strategy_name: '虚构策略', action: 'wait', t_leg: null, lifecycle: 'simulating' }],
        executability_status: 'not_applicable', divergent_dimensions: [], top_score: null },
    }),
    stock(CODE_B, '虚构股票乙'),
    stock(CODE_C, '虚构股票丙', { close: null, change_pct: null, data_status: 'unavailable' }),
    stock(CODE_REMOVED, '虚构股票丁', { close: null, change_pct: null, change_from_previous: 'removed' }),
    stock(CODE_DIMENSION, '虚构股票戊', { close: null, change_pct: null, dimensions: dimensions([
      { key: 'f.main_net_20d', reason: 'upstream_error', message: '虚构六维资金流缺口。' },
    ]) }),
    stock(CODE_PARTIAL, '虚构股票己', { data_status: 'partial' }),
    stock(CODE_SUSPENDED, '虚构股票庚', { close: null, change_pct: null, data_status: 'unavailable', dimensions: dimensions([suspended]) }),
    stock(CODE_UNAVAILABLE, '虚构股票辛', { data_status: 'unavailable' }),
  ];
  const page = await mount(snapshot);
  function card(code: string) { return within(page.getByTestId(`stc-${code}`)); }

  expect(card(CODE_A).getByText('收盘价可用')).toBeVisible();
  expect(card(CODE_A).queryByText('研究数据不足')).not.toBeInTheDocument();
  expect(card(CODE_A).queryByText('策略未启用')).not.toBeInTheDocument();
  expect(card(CODE_B).getByText('收盘价可用')).toBeVisible();
  expect(card(CODE_B).getByText('研究数据不足')).toBeVisible();
  expect(card(CODE_B).queryByText('研究状态未验证')).not.toBeInTheDocument();
  expect(card(CODE_B).getByText('策略未启用')).toBeVisible();
  expect(card(CODE_C).getByText('策略未启用')).toBeVisible();
  expect(card(CODE_C).getByText('暂无启用的策略实例')).toBeVisible();
  expect(card(CODE_C).queryByText('收盘价可用')).not.toBeInTheDocument();
  expect(card(CODE_C).queryByText('研究数据不足')).not.toBeInTheDocument();
  expect(card(CODE_C).queryByText('研究状态未验证')).not.toBeInTheDocument();
  expect(card(CODE_REMOVED).getByText('已移出持仓与自选，本期不再生成策略结论')).toBeVisible();
  expect(card(CODE_REMOVED).queryByText('策略未启用')).not.toBeInTheDocument();
  expect(card(CODE_DIMENSION).getByText('研究数据不足')).toBeVisible();
  for (const code of [CODE_PARTIAL, CODE_UNAVAILABLE]) {
    expect(card(code).getByText('收盘价可用')).toBeVisible();
    expect(card(code).getByText('研究状态未验证')).toBeVisible();
    expect(card(code).queryByText('研究数据不足')).not.toBeInTheDocument();
  }
  expect(card(CODE_SUSPENDED).queryByText('研究数据不足')).not.toBeInTheDocument();
  expect(card(CODE_SUSPENDED).queryByText('研究状态未验证')).not.toBeInTheDocument();
});

it('去当日行情只读旧快照，原价格、时点、缺口、证据与说明逐字保留', async () => {
  const snapshot = report();
  snapshot.explanation.paragraphs = [{ text: snapshot.explanation.text, expr: null, evidence_ids: [EVIDENCE_ID] }];
  let quoteRequests = 0;
  server.use(http.get('/api/v1/quotes', () => {
    quoteRequests++;
    const now = '2026-12-01T14:00:00+08:00';
    const quote: QuoteItem = { security_code: CODE_A, name: '虚构股票甲', price: '99.99', change_pct: '9.99',
      volume: null, amount: null, t: now, data_status: 'fresh', data_as_of: now, gaps: [] };
    return HttpResponse.json({ items: [quote] });
  }));
  const page = await mount(snapshot);
  const price = () => within(page.getByTestId(`stc-${CODE_A}`)).getByTestId('stc-close');
  const fields = () => [price(), page.getByRole('group', { name: '日报快照信息' }), page.getByTestId('report-gaps'),
    page.getByTestId(`report-explanation-evidence-${EVIDENCE_ID}`), page.getByTestId('report-explanation')]
    .map((field) => field.textContent);
  const before = fields();

  const entry = page.getByRole('link', { name: `去当日行情 ${DATE}` });
  expect(entry).toHaveAttribute('href', '#report-snapshot-quotes');
  await userEvent.click(entry);
  const quotes = page.getByRole('region', { name: `${DATE} 本快照当日收盘` });
  expect(within(quotes).getByText('11.11')).toBeVisible();
  expect(quotes).not.toHaveTextContent('99.99');
  expect(price()).toHaveTextContent('收盘价 11.11 · 涨跌幅 +1.25%');
  expect(fields()).toEqual(before);
  expect(quoteRequests).toBe(0);
});

it('缺口按六维及顶层域分组，保留原键、已知原因和每项独立展开', async () => {
  const snapshot = report();
  const cases = [
    [`stocks.${CODE_A}.capital.f.main_net_20d`, 'capital'],
    ['market.breadth', 'market'],
    [`stocks.${CODE_B}.capital.f.amount`, 'capital'],
    [`stocks.${CODE_A}.news.f.ann_risk_count_10d`, 'news'],
    [`stocks.${CODE_A}.technical.f.rsi14`, 'technical'],
    [`stocks.${CODE_A}.fundamental.f.roe`, 'fundamental'],
    [`stocks.${CODE_A}.sentiment.f.limit_up`, 'sentiment'],
    [`stocks.${CODE_A}.sector_market.f.ind_rs20`, 'sector_market'],
    ['market.turnover_total', 'market'],
    ['market', 'market'],
    ['pipeline.analysis', 'pipeline'],
    ['pipeline', 'pipeline'],
    ['account.pnl_day', 'account'],
    ['cash', 'account'],
    ['account', 'account'],
    [`account.${CODE_A}.price`, 'account'],
    [`stocks.${CODE_C}`, 'stocks'],
    [`stocks.${CODE_SUSPENDED}.bars`, 'stocks'],
    ['stocks.change_from_previous', 'stocks'],
    ['news', 'news 未验证'],
    ['synthetic.demo', 'synthetic.demo 未验证'],
    ['synthetic.other', 'synthetic.other 未验证'],
    [`capital.${CODE_B}`, `capital.${CODE_B} 未验证`],
    ['trades', 'trades 未验证'],
    [`stocks.${CODE_A}.other.f.example`, `stocks.${CODE_A}.other.f.example 未验证`],
  ];
  snapshot.gaps = cases.map(([key], index) => ({
    key, reason: key.endsWith('.bars') ? 'suspended' : index === 1 ? 'upstream_error' : 'no_source',
    message: `虚构缺口说明 ${index + 1}`,
  }));
  const page = await mount(snapshot);
  const details = page.getByTestId('report-gap-details');
  expect(details).not.toHaveAttribute('open');
  expect(page.getByTestId('report-gaps')).toHaveTextContent(`数据缺口 ${cases.length - 1} 项`);
  expect(details.querySelectorAll('li')).toHaveLength(cases.length);
  await userEvent.click(within(details).getByText(`查看全部 ${cases.length} 项数据与来源说明`));
  expect(within(details).getAllByRole('region')).toHaveLength(new Set(cases.map(([, group]) => group)).size);
  expect(within(details).queryByText('未知', { exact: true })).not.toBeInTheDocument();

  for (const [index, gap] of snapshot.gaps.entries()) {
    const [, name] = cases[index];
    const group = within(details).getByRole('region', { name });
    const unverified = name.endsWith(' 未验证');
    if (unverified) {
      expect(within(group).getByRole('heading', { name: gap.key })).toBeVisible();
      expect(within(group).getByText('未验证')).toBeVisible();
    }
    const item = within(within(group).getByRole('list')).getByText(gap.key).closest('li')!;
    const reason = gap.reason === 'suspended' ? '停牌' : gap.reason === 'upstream_error' ? '上游错误' : '无数据源';
    expect(within(item).getByText(reason)).toBeVisible();
    expect(within(item).getByText(gap.message)).toBeVisible();
  }
  const capital = within(within(details).getByRole('region', { name: 'capital' }));
  const firstKey = capital.getByText(snapshot.gaps[0].key);
  const message = capital.getByText(snapshot.gaps[0].message);
  await userEvent.click(firstKey);
  expect(message).not.toBeVisible();
  expect(capital.getByText(snapshot.gaps[2].message)).toBeVisible();
  await userEvent.click(firstKey);
  expect(message).toBeVisible();
});
