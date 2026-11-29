import { Tag } from 'antd';
import type { MarketOverview } from '../../api/types';
import { ownValue } from '../../lib/enumValue';

/** v0.2.11 §5.1：只展示响应批次，不用客户端日期或指数样本补造 basis。 */
export function MarketBasis({ m }: { m: MarketOverview }) {
  const b = m.basis ?? null;
  const old = m.data_status === 'stale' || !!(b?.observed_date && b.observed_date < m.trade_date);
  const partial = m.data_status === 'partial' || (b?.missing ?? 0) > 0;
  const coverage = b && b.eligible !== null && b.eligible > 0 && b.observed !== null
    ? `${((b.observed / b.eligible) * 100).toFixed(1)}%` : '—';
  return (
    <section className="panel side-panel" data-testid="market-basis" aria-label="市场快照依据">
      <b>市场快照依据{b ? null : '：—'}</b> {partial ? <Tag color="gold">部分批</Tag> : null} {old ? <Tag>旧批</Tag> : null}
      {!b ? (
        <div className="gap-note small" role="note" data-testid="market-basis-gap">无市场快照证据</div>
      ) : <>
        <div>快照编号：{b.snapshot_id ?? '—'} · 观察日期：{b.observed_date ?? '—'}</div>
        <div className="muted">模式：{b.mode === null ? '—' : ownValue({ intraday: 'intraday', close: 'close' }, b.mode, '未知')} · 统计口径：{b.scope} · 来源：{b.source ?? '—'}</div>
        <div>资格池家数：{b.eligible ?? '—'} · 已观察家数：{b.observed ?? '—'} · 成交家数：{b.trading ?? '—'} · 停牌家数：{b.suspended ?? '—'} · 缺失家数：{b.missing ?? '—'} · 覆盖率：{coverage}</div>
      </>}
    </section>
  );
}
