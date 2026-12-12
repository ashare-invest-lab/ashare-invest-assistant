import type { Gap } from '../../api/types';
import { DIMENSION } from '../../i18n/labels';
import { labelOf } from '../../lib/explanations';

export const UNIT_PENDING = 'documented_unit_scope_pending_live_verification';
export const AMOUNT = 'f.amount';

// Match archived keys from reports/dimensions.py, independently of which values were available.
export const GAP_FIELD = {
  'f.close_qfq': '前复权收盘价',
  'f.high_qfq': '前复权最高价',
  'f.low_qfq': '前复权最低价',
  'f.rsi14': '14日相对强弱指标（RSI）',
  [AMOUNT]: '成交额',
  'f.main_net_20d': '近20个交易日主力资金净流入额',
  'f.np_yoy_latest': '最新一期归母净利润同比',
  'f.pe_ttm_pit': '市盈率（近12个月）',
  'f.roe_ttm_pit': '净资产收益率（近12个月）',
  'f.ocf_to_np_ttm_pit': '经营现金流净额与归母净利润之比（近12个月）',
  'f.debt_ratio_pit': '资产负债率',
  'f.pb_pit': '市净率',
  'financials.net_profit': '归母净利润（年初至报告期末累计）',
  'f.limit_up_count_20d': '近20个交易日收盘涨停次数',
  'f.is_limit_up_close': '当日收盘是否涨停',
  'f.is_limit_down_close': '当日收盘是否跌停',
  'f.sw_l1': '申万一级行业',
  'f.market_regime_idx': '大盘状态（沪深300指数）',
  'f.market_regime': '大盘状态（指数与市场宽度）',
  'f.ind_rs20': '所属行业近20个交易日相对强度',
  'f.ann_risk_count_10d': '近10个交易日命中风险关键词的公告数',
  source_snapshot: '来源快照',
};
const GAP_ISSUE = {
  announcement_before_open: '尚未到公告风险统计截点',
  announcement_calendar_incomplete: '交易日历不完整，无法确定公告生效日',
  announcement_fresh_receipt_missing: '前一开市日收盘保护窗结束后至当日开盘前，缺少本人同证公告回执',
  announcement_page_truncated: '公告单页已达上限，覆盖可能不完整',
  announcement_window_incomplete: '公告来源尚未覆盖完整十个开市日',
  adjust_no_bars: '没有行情：当日没有可用的最终日线',
  adjust_calendar_incomplete: '日历未齐：窗口里的交易日历不完整',
  adjust_board_missing: '板块映射缺失：证券主数据里没有这个代码的板块',
  adjust_licence_unbound: '证照未绑定：当日行情不属于本次报告可用的证照',
  adjust_reader_refused: '读者拒冻：复权证明未通过核验',
  adjust_proof_missing: '证明缺失：麦蕊权息记录与后复权日线的双证未能互证',
  adjust_held: '按设计保留缺口',
  adjust_not_run: '功能或调度未做：当日未完成复权放行',
  source_unavailable: '未取得可用数据',
  missing_input_or_warmup: '缺少输入数据或历史数据不足',
  unit_identity_or_frozen_producer_unverified: '单位、数据对应关系或计算规则尚未核实',
  financial_pit_receipt_unavailable: '无法核实财务数据在当时是否可用',
  financial_versions_unreadable: '无法读取财报版本',
  no_current_session_value: '缺少当日数据',
  upstream_null_reason: '上游标明该值为空',
  fund_flow_calendar_gap: '资金流窗口交易日历不完整，无法核实次日可用时点',
  fund_flow_window_incomplete: '已到复盘时点的资金流窗口不足 20 个交易日',
  fund_flow_conflict: '同日资金流原件重复或终值冲突',
  fund_flow_insufficient_valid_days: '资金流窗口内完整成交日不足 15 天',
  traded_days_missing_flow: '成交日缺少已到复盘时点的资金流终值',
  data_licence_unavailable: '本人数据许可不可用',
  source_verification_pending: '数据来源待核实',
  upstream_marked_stale: '上游已标记数据过期',
};

export function dimensionGap(key: string, message: string, dimension?: string) {
  const field = labelOf(GAP_FIELD, key) ?? labelOf(DIMENSION, key);
  if (!field) return {};
  const issue = message.replace(/^六维事实缺口：/, '');
  let detail = labelOf(GAP_ISSUE, issue);
  if (key === 'f.np_yoy_latest' && issue === 'source_unavailable') detail = '缺数据，暂不可比较';
  if (dimension === 'capital' && key === AMOUNT && issue === UNIT_PENDING) detail = '归档时成交额单位待核';
  if (issue === UNIT_PENDING && ['f.close_qfq', 'f.high_qfq', 'f.low_qfq'].includes(key)) {
    detail = '价格单位待实测确认';
  }
  return { field, detail, adjustment: issue.startsWith('adjust_') };
}

const PLANNED_UNVERIFIED_PRODUCER = new Set([
  'sector_market:f.ind_rs20',
  'sector_market:f.sw_l1',
]);

// Keys without a live producer yet. Any PR wiring a live producer for one
// of these keys must remove it here (or emit a runtime issue code) in the same PR.
const PLANNED_NO_PRODUCER = new Set([
  'sector_market:f.market_regime',
]);

export function isPlannedFeatureGap(
  dimension: string,
  fieldKey: string,
  reason: string,
  message: string,
): boolean {
  if (reason !== 'no_source' || dimension.includes(':')) return false;
  const issue = message.replace(/^六维事实缺口：/, '');
  const pair = `${dimension}:${fieldKey}`;
  if (issue === 'unit_identity_or_frozen_producer_unverified') {
    return PLANNED_UNVERIFIED_PRODUCER.has(pair);
  }
  if (issue === 'source_unavailable') {
    return PLANNED_NO_PRODUCER.has(pair);
  }
  return false;
}

// Only a confirmed absence from the personal pool makes the BJ gate secondary.
export function isPlannedMarketGap(gap: Gap): boolean {
  if (gap.reason !== 'no_source') return false;
  if (gap.key === 'market.breadth.bj_gate') return gap.message.includes('本人池无北交所标的');
  return gap.key === 'market.regime'
    && gap.message.includes('F25/G-02')
    && gap.message.includes('参数未批准');
}
export const ANNOUNCEMENT_NOTE = '参数未验证｜仅供展示（仅匹配标题 v3 词表，类别/排除/否定窗及 K-1/方向未知保守命中未完成实盘验证，不解除策略门禁）。K-1 已知局限：同一标题同时出现不减持承诺和另一方减持时，可能漏报。';
