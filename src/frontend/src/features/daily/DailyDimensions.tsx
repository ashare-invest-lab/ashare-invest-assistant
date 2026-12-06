import { labelOf } from '../../lib/explanations';
import { Tag } from 'antd';
import { ExternalLink } from '../../components/ExternalLink';
import type { DailyReportStock, Evidence, Gap, TextWithEvidence } from '../../api/types';
import { DataStatusTag } from '../../components/common';
import { DIMENSION, GAP_REASON } from '../../i18n/labels';
import { fmtTime } from '../../lib/format';
const STATUS = { declared: '已声明', verified_doc: '文档核实', verified_live: '实测核实', gap: '有缺口', deprecated: '已废弃' };
const AMOUNT = 'f.amount';
const AMOUNT_FACT_PREFIX = AMOUNT + ' = ';
const UNIT_PENDING = 'documented_unit_scope_pending_live_verification';

// Match archived keys from reports/dimensions.py, independently of which values were available.
const GAP_FIELD = {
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
  source_unavailable: '未取得可用数据',
  missing_input_or_warmup: '缺少输入数据或历史数据不足',
  unit_identity_or_frozen_producer_unverified: '单位、数据对应关系或计算规则尚未核实',
  financial_pit_receipt_unavailable: '无法核实财务数据在当时是否可用',
  financial_versions_unreadable: '无法读取财报版本',
  no_current_session_value: '缺少当日数据',
  upstream_null_reason: '上游标明该值为空',
  source_verification_pending: '数据来源待核实',
  upstream_marked_stale: '上游已标记数据过期',
};

function gapText({ key, reason, message }: Gap): string {
  const field = labelOf(GAP_FIELD, key) ?? labelOf(DIMENSION, key);
  const cause = labelOf(GAP_REASON, reason) ?? '未知';
  if (!field) return `${cause}：${message}`;
  const issue = message.replace(/^六维事实缺口：/, '');
  let detail = labelOf(GAP_ISSUE, issue);
  if (key === 'f.np_yoy_latest' && issue === 'source_unavailable') detail = '缺数据，暂不可比较';
  if (issue === UNIT_PENDING && ['f.close_qfq', 'f.high_qfq', 'f.low_qfq'].includes(key)) {
    detail = '价格单位待实测确认';
  }
  return detail ? `${field}：${detail}（${cause}）` : `${field} · ${cause}：${message}`;
}

function isAmountIssue(gap: Gap, issue: string): boolean {
  return gap.key === AMOUNT && (gap.message === issue || gap.message === '六维事实缺口：' + issue);
}

function hasOnlyEvidence(ids: readonly string[], expectedId: string): boolean {
  return ids.length === 1 && ids[0] === expectedId;
}

function amountText(item: Evidence | undefined): string | null {
  if (!item || (item.epistemic_type !== 'fact' && item.epistemic_type !== 'estimate')) return null;
  if (typeof item.value !== 'string' && typeof item.value !== 'number') return null;
  const value = String(item.value);
  return /^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(value) ? value : null;
}

/** 只采用接口原有来源URL，不拼接新路由、不请求外部资源。 */
function sourceHref(endpoint: string | null): string | null {
  if (!endpoint) return null;
  try {
    const url = new URL(endpoint);
    return (url.protocol === 'https:' || url.protocol === 'http:') && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}
export function DailyDimensions({ stock, evidence }: { stock: DailyReportStock; evidence: Evidence[] }) {
  const dimensions = stock.dimensions;
  const anchor = (id: string) => `daily-${stock.security_code}-${id}`;
  const ids = [...new Set((dimensions ?? []).flatMap((d) => [...d.facts.flatMap((f) => f.evidence_ids), ...d.feature_refs.flatMap((f) => f.evidence_ids)]))];
  const capital = dimensions?.find((d) => d.dimension === 'capital');
  const amountId = stock.security_code + ':dimension:' + AMOUNT;
  const amountRefs = capital?.feature_refs.filter((f) => f.feature_key === AMOUNT) ?? [];
  const amountMatches = amountRefs.length === 1 && hasOnlyEvidence(amountRefs[0].evidence_ids, amountId)
    ? evidence.filter((item) => item.id === amountId) : [];
  const amountEvidence = amountMatches.length === 1 && amountMatches[0].key === AMOUNT ? amountMatches[0] : undefined;
  const rawAmount = amountText(amountEvidence);
  const amountFacts = capital?.facts.filter((fact) => fact.text.startsWith(AMOUNT_FACT_PREFIX)) ?? [];
  // Both archive references must identify only the same reading.
  const amountFact = amountFacts.length === 1 && rawAmount !== null
    && hasOnlyEvidence(amountFacts[0].evidence_ids, amountId)
    && amountFacts[0].text === AMOUNT_FACT_PREFIX + rawAmount ? amountFacts[0] : undefined;
  const unitPending = capital?.gaps.some((gap) => isAmountIssue(gap, UNIT_PENDING));
  const missingAmount = amountEvidence?.value === null
    || capital?.gaps.some((gap) => isAmountIssue(gap, 'missing_input_or_warmup'));
  const factText = (fact: TextWithEvidence, inCapital: boolean) => {
    if (!inCapital) return fact.text;
    if (fact === amountFact && rawAmount !== null) {
      const verified = amountEvidence?.provider === 'mairui' && amountEvidence.epistemic_type === 'fact'
        && amountEvidence.unit === 'CNY' && !unitPending;
      return '成交额 ' + rawAmount + (unitPending ? '（单位待核）' : verified ? ' 元' : '')
        + (amountEvidence?.epistemic_type === 'estimate' ? ' · 估算' : '');
    }
    return fact.text.startsWith(AMOUNT_FACT_PREFIX) ? fact.text + '（成交额证据归属待核）' : fact.text;
  };
  return <div onClick={(e) => e.stopPropagation()}>
    <details className="stc-sec" data-testid={`dimensions-${stock.security_code}`}>
      <summary>六维事实与缺口（不是策略结论）</summary>
      {dimensions == null ? <p className="muted" data-testid="dimensions-legacy">{stock.change_from_previous === 'removed' ? '已移出行没有本期六维分析' : '旧版日报未提供六维分析'}；不补造事实或快照。</p> : <>
        <p className="muted small">分析快照：{stock.analysis_snapshot_id ?? '—（未提供）'}；字段等级与取数完整性独立，不代表通过策略门禁。</p>
        {dimensions.length !== 6 ? <p role="alert">服务端未提供完整六维，缺少的事实不补造。</p> : null}
        {dimensions.map((d) => <section key={d.dimension} className="stc-sec" data-testid={`dimension-${stock.security_code}-${d.dimension}`}>
          <b>{(labelOf(DIMENSION, d.dimension) ?? '未知')}</b> <DataStatusTag status={d.data_status} /><span className="small muted"> 数据时点：{d.data_as_of === null ? '—（无来源）' : fmtTime(d.data_as_of)}</span>
          {(d.data_status === 'unavailable' || d.data_as_of === null || !d.facts.length || d.gaps.length > 0) ? <Tag color="warning" data-testid={`dimension-missing-${stock.security_code}-${d.dimension}`}>{!d.facts.length || d.data_as_of === null ? '未知/缺数据（非中性）' : '存在缺口（不代表中性）'}</Tag> : null}
          {d.facts.length ? d.facts.map((fact, i) => <p key={i}>{factText(fact, d === capital)} {fact.evidence_ids.map((id, j) => <a key={`${id}-${j}`} href={`#${anchor(id)}`} aria-label={`查看六维证据 ${id}`}>[{id}]</a>)}</p>) : <p className="muted">暂无已知事实；缺数据不填0，不判定为中性。</p>}
          {d === capital && !amountFact && missingAmount ? <p>成交额 —（缺数据）</p> : null}
          {d.feature_refs.map((f, i) => <div key={`${f.feature_key}-${i}`} className="small"><code>{f.feature_key}</code> · {d === capital && f.feature_key === AMOUNT ? '字段登记：' : ''}{f.status === null ? '未登记' : (labelOf(STATUS, f.status) ?? '未知')} {f.evidence_ids.map((id, j) => <a key={`${id}-${j}`} href={`#${anchor(id)}`}>证据 {id}</a>)}</div>)}
          {d.gaps.map((g, i) => {
            const key = `${g.key}-${i}`;
            if (d === capital && isAmountIssue(g, UNIT_PENDING)) {
              return amountFact ? null : <p key={key} className="small">缺口 · 成交额单位待核</p>;
            }
            return <p key={key} className="small">缺口 · {gapText(g)}</p>;
          })}
        </section>)}
        <h4>六维证据（本份日报）</h4>
        {ids.map((id) => { const item = evidence.find((e) => e.id === id); return <div key={id} id={anchor(id)} tabIndex={-1} data-testid={`dimension-evidence-${id}`} className="stc-sec small">
          {item ? <>{item.id} · {item.key} = <b>{item.value === null ? '—（缺数据）' : String(item.value)}</b>{item.unit ? (item === amountEvidence ? ' · 系统记录单位 ' : ' ') + item.unit : ''} · 来源 {item.provider} · 数据时间 {fmtTime(item.data_as_of)} · 取得时间 {fmtTime(item.fetched_at)}
            {sourceHref(item.endpoint) ? <> · <ExternalLink href={sourceHref(item.endpoint)} title="按接口提供的来源打开原文（不抓取正文）">查看来源原文 {item.id}</ExternalLink></> : <p>来源定位：{item.endpoint?.startsWith('reports:') ? <code>{item.endpoint}</code> : '未提供可打开的来源链接'}；保留本报告证据定位，不补造原文。</p>}</> : <span role="alert">证据 {id} 缺失；不补造来源。</span>}
        </div>; })}
      </>}
    </details>
  </div>;
}
