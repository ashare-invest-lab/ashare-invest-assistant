import { Tag } from 'antd';
import type { Gap } from '../../api/types';
import { DIMENSION, GAP_REASON } from '../../i18n/labels';
import { labelOf } from '../../lib/explanations';
import { CODE_RE } from '../../lib/securityCode';
import { dimensionGap, GAP_FIELD } from './gapFields';

const OTHER = '其他（未识别）';
const SUSPENDED = '停牌说明';

interface GapLabel { group: string; code?: string; field?: string; detail?: string; dimension?: boolean }

function reportGapGroup({ key, message }: Gap): GapLabel {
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
      return { group, code, field: field ?? '未识别字段', detail, dimension: true };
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
    const [issue, code] = key.split(':', 2);
    if (issue === 'pipeline.daily_bars_missing' && CODE_RE.test(code)) {
      return { group: '日线', code, field: '归档时缺少当日日线' };
    }
    const field = key === 'pipeline.active_instances_missing' ? '启用中的策略实例' : undefined;
    return { group: '策略装配', field, code: CODE_RE.test(code) ? code : undefined };
  }
  return { group: OTHER };
}

export function ReportGapDetails({ gaps, gapCount }: { gaps: Gap[]; gapCount: number }) {
  const groups = new Map<string, { codes: Set<string>; items: (Gap & GapLabel)[] }>();
  const counts = new Map<string, number>();
  const affected = new Set<string>();
  for (const gap of gaps) {
    const label = reportGapGroup(gap);
    const suspended = gap.reason === 'suspended';
    const group = suspended ? SUSPENDED : label.group;
    const section = groups.get(group) ?? { codes: new Set<string>(), items: [] };
    section.items.push({ ...gap, ...label });
    if (label.code) section.codes.add(label.code);
    groups.set(group, section);
    if (suspended) continue;
    if (label.code) affected.add(label.code);
    const category = label.dimension ? '六维事实' : group;
    counts.set(category, (counts.get(category) ?? 0) + 1);
  }
  const breakdown = [...counts].map(([name, count]) => `${name} ${count} 项`);
  if (affected.size) breakdown.unshift(`涉及 ${affected.size} 只股票`);
  if (gapCount && gaps.length > gapCount) breakdown.push(`另有停牌说明 ${gaps.length - gapCount} 项（不计入缺口）`);
  return <>
    {gapCount ? <div className="report-gap-breakdown">{breakdown.join(' · ')}</div> : null}
    <details className="report-gap-details" data-testid="report-gap-details">
      <summary className="focusable">查看全部 {gaps.length} 项{gapCount === gaps.length ? '缺口与来源说明' : '数据与来源说明'}</summary>
      {[...groups].map(([name, { codes, items }]) => (
        <section key={name} aria-label={name}>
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
      ))}
    </details>
  </>;
}
