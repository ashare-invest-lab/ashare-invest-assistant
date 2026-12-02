import { Tag } from 'antd';
import type { MarketBasis as MarketBasisData, MarketOverview } from '../../api/types';
import { ownValue } from '../../lib/enumValue';

const snapshotLabels = { close: '收盘已核实比例（含停牌）', intraday: '盘中观察覆盖率' };

function snapshotPercentage({ mode, eligible, observed, trading, suspended, missing }: MarketBasisData): string {
  if (eligible === null || !Number.isSafeInteger(eligible) || eligible <= 0
    || observed === null || !Number.isSafeInteger(observed) || observed < 0) return '—';

  let known = observed;
  if (mode === 'close') {
    if (suspended === null || !Number.isSafeInteger(suspended) || suspended < 0) return '—';
    if (suspended > 0) {
      // The remaining count distinguishes old snapshots (suspensions inside observed)
      // from new closes (suspensions counted separately). Both keep their stored counts.
      if (missing == null) return '—';
      const included = observed + missing === eligible && (trading ?? 0) + suspended <= observed;
      if (!included) known += suspended;
    }
  } else if (mode !== 'intraday') {
    return '—';
  }

  if (known > eligible || (missing != null && known + missing !== eligible)) return '—';
  return `${((known / eligible) * 100).toFixed(1)}%`;
}

/** v0.2.11 §5.1：只展示响应批次，不用客户端日期或指数样本补造 basis。 */
export function MarketBasis({ m }: { m: MarketOverview }) {
  const b = m.basis ?? null;
  const old = m.data_status === 'stale' || !!(b?.observed_date && b.observed_date < m.trade_date);
  const partial = m.data_status === 'partial' || (b?.missing ?? 0) > 0;
  return (
    <section className="panel side-panel" data-testid="market-basis" aria-label="市场快照依据">
      <b>市场快照依据{b ? null : '：—'}</b> {partial ? <Tag color="gold">部分批</Tag> : null} {old ? <Tag>旧批</Tag> : null}
      {!b ? (
        <div className="gap-note small" role="note" data-testid="market-basis-gap">无市场快照证据</div>
      ) : <>
        <div>快照编号：{b.snapshot_id ?? '—'} · 观察日期：{b.observed_date ?? '—'}</div>
        <div className="muted">模式：{b.mode === null ? '—' : ownValue({ intraday: 'intraday', close: 'close' }, b.mode, '未知')} · 统计口径：{b.scope} · 来源：{b.source ?? '—'}</div>
        <div>资格池家数：{b.eligible ?? '—'} · 已观察家数：{b.observed ?? '—'} · 成交家数：{b.trading ?? '—'} · 停牌家数：{b.suspended ?? '—'} · 缺失家数：{b.missing ?? '—'}</div>
        <div>{ownValue(snapshotLabels, b.mode ?? '', '快照覆盖率')}：{snapshotPercentage(b)}</div>
        {b.mode === 'close' && <div className="muted">有效收盘覆盖率：—（缺少分交易所统计）</div>}
      </>}
    </section>
  );
}
