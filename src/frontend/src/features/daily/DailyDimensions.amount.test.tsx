import { fireEvent, render, screen, within } from '@testing-library/react';
import { ENUMS } from '../../api/enums';
import type { DailyDimensionAnalysis } from '../../api/phase2Types';
import type { DailyReportStock, Evidence, Gap } from '../../api/types';
import { DailyDimensions } from './DailyDimensions';

const A = '999991.SH';
const B = '999992.SH';
const TIME = '2026-12-01T17:25:00+08:00';
const PENDING = '六维事实缺口：documented_unit_scope_pending_live_verification';
const MISSING = '六维事实缺口：missing_input_or_warmup';
const amountId = (code: string) => code + ':dimension:f.amount';

function gap(key: string, message = PENDING): Gap {
  return { key, reason: 'no_source', message };
}

function stock(code: string, value: string | null, gaps: Gap[] = []): DailyReportStock {
  const capital: DailyDimensionAnalysis = {
    dimension: 'capital', data_as_of: value === null ? null : TIME,
    data_status: value === null ? 'unavailable' : gaps.length ? 'partial' : 'fresh',
    facts: value === null ? [] : [{ text: 'f.amount = ' + value, expr: null, evidence_ids: [amountId(code)] }],
    feature_refs: [{ feature_key: 'f.amount', status: 'verified_doc', evidence_ids: [amountId(code)] }],
    gaps,
  };
  return {
    security_code: code, name: '合成股票', close: null, change_pct: null,
    data_status: capital.data_status, max_risk_level: null, suggestion_id: null,
    suggestion: null, change_from_previous: null, change_fields: [],
    highlights: [], invalidation: [], next_watch: [], analysis_snapshot_id: 'synthetic-snapshot',
    dimensions: ENUMS.dimension.map((dimension) =>
      dimension === 'capital' ? capital : {
        dimension, data_as_of: null, data_status: 'unavailable', facts: [], feature_refs: [], gaps: [],
      }),
  };
}

function reading(code: string, value: Evidence['value'], extra: Partial<Evidence> = {}): Evidence {
  return {
    id: amountId(code), key: 'f.amount', value, unit: 'CNY', provider: 'system',
    endpoint: 'reports:cached-facts:' + code, data_as_of: TIME, fetched_at: TIME,
    epistemic_type: value === null ? 'hypothesis' : 'estimate',
    ...extra,
  };
}

function open(code: string) {
  const disclosure = screen.getByTestId('dimensions-' + code);
  fireEvent.click(within(disclosure).getByText('六维事实与缺口（不是策略结论）'));
  return {
    capital: within(disclosure).getByTestId('dimension-' + code + '-capital'),
    disclosure,
  };
}

it.each(['123456789012345.5600', '0.0000'])('金额 %s 保留原始精度，金额和待核在同一事实行', (value) => {
  render(<DailyDimensions stock={stock(A, value, [gap('f.amount')])} evidence={[reading(A, value)]} />);
  expect(screen.getByText(/定稿未验证｜仅供展示/)).toBeVisible();
  const { capital, disclosure } = open(A);
  const label = within(capital).getByText('成交额 ' + value + '（单位待核） · 估算');
  expect(label).toBeVisible();
  expect(capital).not.toHaveTextContent(/documented_unit_scope_pending_live_verification|无数据源/);
  const link = within(label).getByRole('link', { name: '查看六维证据 ' + amountId(A) });
  const evidence = within(disclosure).getByTestId('dimension-evidence-' + amountId(A));
  expect(link).toHaveAttribute('href', '#' + evidence.id);
  expect(evidence).toHaveTextContent(value + ' · 系统记录单位 CNY');
});

it('没有输入时明确显示缺值，证据也保留缺值', () => {
  render(<DailyDimensions stock={stock(A, null, [gap('f.amount', MISSING)])} evidence={[reading(A, null)]} />);
  const { capital, disclosure } = open(A);
  expect(within(capital).getByText('成交额 —（缺数据）')).toBeVisible();
  expect(capital).not.toHaveTextContent(/成交额\s*0/);
  expect(within(disclosure).getByTestId('dimension-evidence-' + amountId(A))).toHaveTextContent('—（缺数据）');
});

it('没有警告时只显示记录单位，不从 CNY 或字段登记推出供应商核实', () => {
  const value = '1234.5600';
  render(<DailyDimensions stock={stock(A, value)} evidence={[reading(A, value, { epistemic_type: 'fact' })]} />);
  const { capital, disclosure } = open(A);
  expect(within(capital).getByText('成交额 ' + value)).toBeVisible();
  const evidence = within(disclosure).getByTestId('dimension-evidence-' + amountId(A));
  expect(evidence).toHaveTextContent('系统记录单位 CNY');
  expect(capital).not.toHaveTextContent(/人民币|供应商已核|单位已核|单位待核/);
  expect(evidence).not.toHaveTextContent(/人民币|供应商已核|单位已核/);
});

it('只有其他字段待核时，普通估算金额仍保留估算标签', () => {
  const value = '1.2500';
  render(<DailyDimensions stock={stock(A, value, [gap('f.main_net_20d')])} evidence={[reading(A, value)]} />);
  const { capital } = open(A);
  const label = within(capital).getByText('成交额 ' + value + ' · 估算');
  expect(label).toBeVisible();
  expect(label).not.toHaveTextContent('单位待核');
  expect(capital).toHaveTextContent(PENDING);
});

it('相同缺口键出现在其他维度时，资金事实不继承待核提示', () => {
  const value = '1.5000';
  const archived = stock(A, value);
  archived.dimensions!.find((d) => d.dimension === 'technical')!.gaps = [gap('f.amount')];
  render(<DailyDimensions stock={archived} evidence={[reading(A, value)]} />);
  const { capital, disclosure } = open(A);
  expect(within(capital).getByText('成交额 ' + value + ' · 估算')).toBeVisible();
  expect(capital).not.toHaveTextContent('单位待核');
  expect(within(disclosure).getByTestId('dimension-' + A + '-technical')).toHaveTextContent(PENDING);
});

it('同股引用编号吻合而证据字段不同，不把数值渲染为已关联成交额', () => {
  const value = '3.0000';
  render(<DailyDimensions stock={stock(A, value, [gap('f.amount')])}
    evidence={[reading(A, value, { key: 'f.main_net_20d' })]} />);
  const { capital } = open(A);
  expect(within(capital).getByText('f.amount = ' + value + '（成交额证据归属待核）')).toBeVisible();
  expect(capital).not.toHaveTextContent('成交额 ' + value);
});

it('两张股票卡共享证据数组，各自只采用自己的金额待核状态', () => {
  const value = '34.0000';
  const shared = [reading(A, value), reading(B, value)];
  render(<>
    <DailyDimensions stock={stock(A, value)} evidence={shared} />
    <DailyDimensions stock={stock(B, value, [gap('f.amount')])} evidence={shared} />
  </>);
  const { capital: a } = open(A);
  const { capital: b } = open(B);
  expect(within(a).getByText('成交额 ' + value + ' · 估算')).toBeVisible();
  expect(a).not.toHaveTextContent('单位待核');
  expect(within(b).getByText('成交额 ' + value + '（单位待核） · 估算')).toBeVisible();
});

it('金额引用属于另一股票时保留原始文字与链接，并明确证据归属待核', () => {
  const value = '250.0000';
  const archived = stock(A, value, [gap('f.amount')]);
  const capital = archived.dimensions!.find((d) => d.dimension === 'capital')!;
  capital.facts[0].evidence_ids = [amountId(B)];
  capital.feature_refs[0].evidence_ids = [amountId(B)];
  render(<DailyDimensions stock={archived} evidence={[reading(B, value)]} />);
  const { capital: rendered, disclosure } = open(A);
  const unbound = within(rendered).getByText('f.amount = ' + value + '（成交额证据归属待核）');
  expect(unbound).toBeVisible();
  expect(rendered).not.toHaveTextContent('成交额 ' + value);
  expect(rendered).toHaveTextContent('成交额单位待核');
  expect(rendered).not.toHaveTextContent('无数据源');
  expect(within(unbound).getByRole('link')).toHaveAttribute('href', '#' + within(disclosure)
    .getByTestId('dimension-evidence-' + amountId(B)).id);
});

it.each([
  { name: '事实与字段登记都引用两股', fact: [A, B], refs: [[A, B]] },
  { name: '只有事实引用两股', fact: [A, B], refs: [[A]] },
  { name: '只有字段登记引用两股', fact: [A], refs: [[A, B]] },
  { name: '事实重复引用同一编号', fact: [A, A], refs: [[A]] },
  { name: '字段登记重复引用同一编号', fact: [A], refs: [[A, A]] },
  { name: '出现两条同字段登记', fact: [A], refs: [[A], [B]] },
])('$name 时不把原文升格为已关联成交额', ({ fact, refs }) => {
  const archived = stock(A, '11.0000', [gap('f.amount')]);
  const capital = archived.dimensions!.find((d) => d.dimension === 'capital')!;
  capital.facts[0].evidence_ids = fact.map(amountId);
  capital.feature_refs = refs.map((codes) => ({
    ...capital.feature_refs[0], evidence_ids: codes.map(amountId),
  }));
  render(<DailyDimensions stock={archived} evidence={[reading(A, '11.0000'), reading(B, '22.0000')]} />);
  const { capital: shown, disclosure } = open(A);
  const unbound = within(shown).getByText('f.amount = 11.0000（成交额证据归属待核）');
  expect(unbound).toBeVisible();
  expect(shown).not.toHaveTextContent('成交额 11.0000');
  expect(within(unbound).getAllByRole('link').map((link) => link.getAttribute('href')))
    .toEqual(fact.map((code) => '#' + within(disclosure).getByTestId('dimension-evidence-' + amountId(code)).id));
  const registrationLinks = within(shown).getAllByRole('link', { name: /^证据 / });
  expect(registrationLinks.map((link) => link.getAttribute('href')))
    .toEqual(refs.flat().map((code) => '#' + within(disclosure).getByTestId('dimension-evidence-' + amountId(code)).id));
  if (fact.includes(B) || refs.flat().includes(B)) {
    expect(within(disclosure).getByTestId('dimension-evidence-' + amountId(B))).toHaveTextContent('22.0000');
  }
});

it('同一资金维度出现相冲突的金额事实时，双方都保留归属待核', () => {
  const archived = stock(A, '11.0000', [gap('f.amount')]);
  const capital = archived.dimensions!.find((d) => d.dimension === 'capital')!;
  capital.facts.push({ ...capital.facts[0], text: 'f.amount = 22.0000' });
  render(<DailyDimensions stock={archived} evidence={[reading(A, '11.0000')]} />);
  const { capital: shown } = open(A);
  expect(within(shown).getByText('f.amount = 11.0000（成交额证据归属待核）')).toBeVisible();
  expect(within(shown).getByText('f.amount = 22.0000（成交额证据归属待核）')).toBeVisible();
  expect(shown).not.toHaveTextContent('成交额 11.0000');
});
