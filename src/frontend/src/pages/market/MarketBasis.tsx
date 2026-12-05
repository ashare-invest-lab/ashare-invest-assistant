import { Tag } from 'antd';
import type { MarketBasis as MarketBasisData, MarketOverview } from '../../api/types';
import { ownValue } from '../../lib/enumValue';

const snapshotLabels = { close: '收盘已核实比例（含停牌）', intraday: '盘中观察覆盖率' };
const modeLabels = { close: '收盘', intraday: '盘中' };

function snapshotPercentage({ mode, source, eligible, observed, trading, suspended, missing }: MarketBasisData): string {
  if ((mode !== 'close' && mode !== 'intraday') || typeof source !== 'string' || !source.trim()
    || eligible == null || !Number.isSafeInteger(eligible) || eligible <= 0 || observed == null) return '—';
  const counts = [observed, trading, suspended, missing];
  if (counts.some(n => n != null && (!Number.isSafeInteger(n) || n < 0 || n > eligible))
    || (trading ?? 0) > observed || (mode === 'close' && suspended == null)) return '—';

  const fitsPool = (known: number) => known <= eligible && (missing == null || known + missing === eligible);
  const totals = new Set<number>();
  // Intraday and older archives include suspensions in observed. New closes count them separately.
  if ((trading ?? 0) + (suspended ?? 0) <= observed && fitsPool(observed)) totals.add(observed);
  if (mode === 'close' && suspended != null && fitsPool(observed + suspended)) totals.add(observed + suspended);
  const [known] = totals;
  if (totals.size !== 1 || known === undefined) return '—';
  const percentage = (known / eligible) * 100;
  const ordinary = percentage.toFixed(1);
  if (known === eligible || ordinary !== '100.0') return `${ordinary}%`;
  const detailed = percentage.toFixed(2);
  return detailed === '100.00' ? '<100%' : `${detailed}%`;
}

/** v0.2.11 §5.1：只展示响应批次，不用客户端日期或指数样本补造 basis。 */
export function MarketBasis({ m }: { m: MarketOverview }) {
  const b = m.basis ?? null;
  const title = b?.mode === 'close' && b.source === 'mairui' ? '正式日线依据'
    : b?.mode === 'intraday' ? '盘中报价依据' : '市场快照依据';
  const old = m.data_status === 'stale' || !!(b?.observed_date && b.observed_date < m.trade_date);
  const partial = m.data_status === 'partial' || (b?.missing ?? 0) > 0;
  return (
    <section className="panel side-panel" data-testid="market-basis" aria-label={title}>
      <b>{title}{b ? null : '：—'}</b> {partial ? <Tag color="gold">部分批</Tag> : null} {old ? <Tag>旧批</Tag> : null}
      {!b ? (
        <div className="gap-note small" role="note" data-testid="market-basis-gap">无市场快照证据</div>
      ) : <>
        <div>快照编号：{b.snapshot_id ?? '—'} · 观察日期：{b.observed_date ?? '—'}</div>
        <div className="muted">模式：{b.mode === null ? '—' : ownValue(modeLabels, b.mode, '未知')} · 统计口径：{b.scope} · 来源：{b.source ?? '—'}</div>
        <div>资格池家数：{b.eligible ?? '—'} · 已观察家数：{b.observed ?? '—'} · 成交家数：{b.trading ?? '—'} · 停牌家数：{b.suspended ?? '—'} · 缺失家数：{b.missing ?? '—'}</div>
        <div>{ownValue(snapshotLabels, b.mode ?? '', '快照覆盖率')}：{snapshotPercentage(b)}</div>
        {b.mode === 'close' && <div className="muted">有效收盘覆盖率：—（缺少分交易所统计）</div>}
        {b.mode === 'close' && (b.bj_priced != null || b.bj_complete != null) && <div className="muted">北交所有价 {b.bj_priced ?? '—'} 只 · 整根齐备 {b.bj_complete ?? '—'} 只</div>}
      </>}
    </section>
  );
}
