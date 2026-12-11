import { Tag } from 'antd';
import type { Gap } from '../../api/types';
import { DIMENSION, GAP_REASON } from '../../i18n/labels';
import { labelOf } from '../../lib/explanations';
import { CODE_RE } from '../../lib/securityCode';
import { dimensionGap, GAP_FIELD, isPlannedFeatureGap } from './gapFields';

const OTHER = '其他（未识别）';
const SUSPENDED = '停牌说明';
const DAILY_BAR_PIPELINE_FIELDS = {
  'pipeline.daily_bars_missing': '归档时缺少当日日线',
  'pipeline.daily_bars_after_asof': '归档时当日日线晚于截止',
  'pipeline.daily_bars_not_final': '归档时当日日线未确认终值',
} as const;

interface GapLabel {
  group: string;
  code?: string;
  field?: string;
  detail?: string;
  dimension?: boolean;
  planned?: boolean;
}

interface GapGroup {
  codes: Set<string>;
  items: (Gap & GapLabel)[];
}

function reportGapGroup({ key, reason, message }: Gap): GapLabel {
  // Match the whole exchange-qualified code before reading the dimension and dotted field.
  const stock = /^stocks\.(\d{6}\.(?:SH|SZ|BJ))(?:\.(.+))?$/.exec(key);
  if (stock) {
    const [, code, suffix] = stock;
    if (!suffix) return { group: '本人建议', code };
    if (suffix === 'bars') return { group: '个股行情', code };
    const match = /^([^.]+)\.(.+)$/.exec(suffix);
    const group = match && labelOf(DIMENSION, match[1]);
    if (match && group) {
      const { field, detail } = dimensionGap(match[2], message, match[1]);
      const planned = isPlannedFeatureGap(match[1], match[2], reason, message);
      return { group, code, field: field ?? '未识别字段', detail, dimension: true, planned };
    }
    return { group: OTHER, code };
  }
  if (key === 'stocks.change_from_previous') return { group: '前期对比' };
  const price = /^account\.(.+)\.price$/.exec(key);
  if (price && CODE_RE.test(price[1])) return { group: '账户', code: price[1], field: '持仓现价' };
  if (key === 'cash' || key === 'account' || key === 'account.pnl_day') {
    return { group: '账户', field: key === 'cash' ? '现金' : key === 'account.pnl_day' ? '当日盈亏' : '账户估值' };
  }
  if (key === 'market' || key.startsWith('market.')) return { group: '市场' };
  if (key === 'f.market_regime_idx') return { group: '市场', field: GAP_FIELD[key] };
  if (key === 'pipeline' || key.startsWith('pipeline.')) {
    if (key === 'pipeline.daily_bars_not_ready') {
      return { group: '日线', field: '归档时本人当日日线未就绪' };
    }
    const [issue, code] = key.split(':', 2);
    const barField = labelOf(DAILY_BAR_PIPELINE_FIELDS, issue);
    if (barField && CODE_RE.test(code)) {
      return { group: '日线', code, field: barField };
    }
    const field = key === 'pipeline.active_instances_missing' ? '启用中的策略实例' : undefined;
    return { group: '策略装配', field, code: CODE_RE.test(code) ? code : undefined };
  }
  return { group: OTHER };
}

function addGap(groups: Map<string, GapGroup>, group: string, item: Gap & GapLabel) {
  const section = groups.get(group) ?? { codes: new Set<string>(), items: [] };
  section.items.push(item);
  if (item.code) section.codes.add(item.code);
  groups.set(group, section);
}

function renderGapSections(groups: Map<string, GapGroup>, labelPrefix = '') {
  return [...groups].map(([name, { codes, items }]) => (
    <section key={name} aria-label={`${labelPrefix}${name}`}>
      <h3>{name} · {items.length} 项{codes.size ? ` · ${codes.size} 只股票` : ''}</h3>
      <ul className="report-gap-list">
        {items.map(({ key, code, field, detail, reason, message }, i) => (
          <li key={`${key}-${i}`}>
            <Tag>{labelOf(GAP_REASON, reason) ?? `未知（${reason}）`}</Tag>
            {code && <span className="mono">{code} </span>}{field && <b>{field}</b>}
            {detail && <p>{detail}</p>}
            <p className={detail ? 'muted small' : undefined}>{message}</p>
            <div className="mono muted small">{key}</div>
          </li>
        ))}
      </ul>
    </section>
  ));
}

export function ReportGapDetails({ gaps, gapCount }: { gaps: Gap[]; gapCount: number }) {
  const runtimeGroups = new Map<string, GapGroup>();
  const plannedGroups = new Map<string, GapGroup>();
  const runtimeCounts = new Map<string, number>();
  const runtimeAffected = new Set<string>();
  const plannedCodes = new Set<string>();
  let runtimeGapCount = 0;
  let plannedCount = 0;

  for (const gap of gaps) {
    const label = reportGapGroup(gap);
    const suspended = gap.reason === 'suspended';
    const item = { ...gap, ...label };
    if (!suspended && label.planned) {
      addGap(plannedGroups, label.group, item);
      plannedCount += 1;
      if (label.code) plannedCodes.add(label.code);
      continue;
    }
    const group = suspended ? SUSPENDED : label.group;
    addGap(runtimeGroups, group, item);
    if (suspended) continue;
    runtimeGapCount += 1;
    if (label.code) runtimeAffected.add(label.code);
    const category = label.dimension ? '六维事实' : group;
    runtimeCounts.set(category, (runtimeCounts.get(category) ?? 0) + 1);
  }

  const runtimeBreakdown = [...runtimeCounts].map(([name, count]) => `${name} ${count} 项`);
  const suspendedCount = Math.max(0, gaps.length - gapCount);

  if (plannedCount === 0) {
    const breakdown = [...runtimeBreakdown];
    if (runtimeAffected.size) breakdown.unshift(`涉及 ${runtimeAffected.size} 只股票`);
    if (gapCount && suspendedCount > 0) breakdown.push(`另有停牌说明 ${suspendedCount} 项（不计入缺口）`);
    return <>
      {gapCount ? <div className="report-gap-breakdown">{breakdown.join(' · ')}</div> : null}
      <details className="report-gap-details" data-testid="report-gap-details">
        <summary className="focusable">查看全部 {gaps.length} 项{gapCount === gaps.length ? '缺口与来源说明' : '数据与来源说明'}</summary>
        {renderGapSections(runtimeGroups)}
      </details>
    </>;
  }

  const runtimeSummaryParts = [`当日运行缺口 ${runtimeGapCount} 项`];
  if (runtimeGapCount > 0) {
    if (runtimeAffected.size) runtimeSummaryParts.push(`涉及 ${runtimeAffected.size} 只股票`);
    runtimeSummaryParts.push(...runtimeBreakdown);
  } else {
    runtimeSummaryParts.push('当日已接入运行链无缺口');
  }
  const plannedSummaryParts = [
    `未立项/待接入特征占位 ${plannedCount} 项`,
    `涉及 ${plannedCodes.size} 只股票（财报估值PIT / 资金流 / 申万行业 / 公告风险 / 综合环境尚未接入生产源，默认折叠，不计为已就绪）`,
  ];
  if (suspendedCount > 0) plannedSummaryParts.push(`另有停牌说明 ${suspendedCount} 项（不计入缺口）`);

  return <>
    {gapCount ? (
      <div className="report-gap-breakdown">
        <div data-testid="report-gap-runtime-summary">{runtimeSummaryParts.join(' · ')}</div>
        <div className="muted small" data-testid="report-gap-planned-summary">{plannedSummaryParts.join(' · ')}</div>
      </div>
    ) : null}
    <details className="report-gap-details" data-testid="report-gap-details">
      <summary className="focusable">查看全部 {gaps.length} 项{gapCount === gaps.length ? '缺口与来源说明' : '数据与来源说明'}</summary>
      <div data-testid="report-gap-tier-runtime">
        {runtimeGroups.size
          ? renderGapSections(runtimeGroups)
          : <p className="muted small">当日已接入运行链无运行缺口。</p>}
      </div>
      <details className="report-gap-planned" data-testid="report-gap-tier-planned">
        <summary className="focusable">查看未立项/待接入特征占位（{plannedCount} 项 · {plannedCodes.size} 只股票 · 尚未接入生产源）</summary>
        {renderGapSections(plannedGroups, '待接入 · ')}
      </details>
    </details>
  </>;
}
