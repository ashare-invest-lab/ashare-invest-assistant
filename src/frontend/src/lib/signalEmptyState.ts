import type { AllPages } from '../api/strategyQueries';
import type { StrategyInstance } from '../api/strategyTypes';
import type { DailyReport } from '../api/types';

export const INSTANCE_LIST_INCOMPLETE = '策略实例列表较大尚未完整读取，无法确认是否无活跃实例';
export const INSTANCE_READ_ERROR = '策略实例状态读取失败，无法确认是否已启用策略';
export const NO_SIGNAL_YET = '当日规则未命中，或尚未到盘后策略求值时点';
export const INPUT_GAP = '同日盘后日报记录到求值输入或分析门禁尚缺';

export function summarizeInstances({ items, truncated }: AllPages<StrategyInstance>) {
  let activeCount = 0;
  let pausedOrProposedCount = 0;
  for (const { status } of items) {
    if (status === 'active') activeCount++;
    else if (status === 'paused' || status === 'proposed') pausedOrProposedCount++;
  }
  return { activeCount, pausedOrProposedCount, truncated, confirmedZeroActive: activeCount === 0 && !truncated };
}

export type InstanceSummary = ReturnType<typeof summarizeInstances>;

const GLOBAL_INPUT_GAPS = new Set([
  'pipeline.analysis',
  'pipeline.daily_bars_not_ready',
  'pipeline.owned_market_cache_adapter_missing',
  'pipeline.owned_source_or_card_missing',
  'pipeline.calendar_not_covered',
]);

const SECURITY_INPUT_GAPS = [
  'pipeline.daily_bars_missing',
  'pipeline.daily_bars_after_asof',
  'pipeline.daily_bars_not_final',
  'pipeline.owned_snapshot_licence_unbound',
  'pipeline.owned_source_security_missing',
  'pipeline.security_board_missing',
  'pipeline.engine_policy_seed_missing',
  'pipeline.evaluated_input_gaps',
];

export function hasSameDayEvalInputGap(report: DailyReport | undefined, tradeDate: string | undefined, securityCode?: string): boolean {
  if (!tradeDate || report?.date !== tradeDate || !Array.isArray(report.gaps)) return false;
  return report.gaps.some((gap) => {
    const key = gap?.key;
    if (typeof key !== 'string') return false;
    if (GLOBAL_INPUT_GAPS.has(key) || key.startsWith('pipeline.runtime_source_gate')) return true;
    return SECURITY_INPUT_GAPS.some((prefix) => securityCode === undefined
      ? key.startsWith(prefix + ':')
      : key === prefix + ':' + securityCode);
  });
}
