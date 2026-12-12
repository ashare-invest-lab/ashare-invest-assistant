import { ResearchNotice } from '../signals/LifecycleBadge';
import { Table, Tag } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { useDailyReport, useToday } from '../../api/queries';
import { useStrategyInstances } from '../../api/strategyQueries';
import { QuoteStreamFallback } from '../../components/QuoteStreamFallback';
import { securityTypeOf, type CachedTodayFocusRow, type CachedTodayResponse } from '../../api/types';
import { ActionBadge, ConsensusBadge, DataStatusTag, ErrorBox, Loading } from '../../components/common';
import { EvidenceChips } from '../../components/EvidenceChips';
import { CardDisclaimer } from '../../components/RiskDisclosure';
import {
  ACTION_SHORT, ALERT_STATUS, DATA_GAP_SCOPE, EXECUTABILITY, GAP_REASON, PLAN_CONDITION_KIND, PLAN_DRAFT_STATUS, REASON_CODE, RECONCILIATION, REGIME,
  RISK_CONTROL, RISK_LEVEL, SESSION, severityTag,
} from '../../i18n/labels';
import { fmtNum, fmtPrice, fmtTime, pctClass, signed } from '../../lib/format';
import type { QuoteFreshnessOptions } from '../../lib/quoteDisplay';
import { DAILY_CLOSE_PENDING, terminalQuoteDisplay } from '../../features/terminal/terminalQuoteDisplay';
import { WatchlistToggle } from '../../features/watchlist/WatchlistToggle';
import { WatchlistSection } from '../../features/watchlist/WatchlistSection';
import { TViewCell } from './tView';
import { MORE_ROUTE, safeInternalRoute, type TodayListKey as ListKey } from './todayRoutes';
import { NoSignals, ReportGaps, TodayAccount, TodayStatusBar } from './TodayStatus';
import { buildReportGaps, hasSuggestion, preReportState, reportDateToFetch, reportState, type GlobalState } from './todayView';

/**
 * T-F08 今日关注（GET /today，契约 v0.2.7 §7.3 ⚖ 及“/today 补充”）。
 * 只展示契约里给出的字段；列表顺序一律按服务端返回，前端不重排（plan 2.4：按与用户的相关度，不按“股票好坏”）。
 * 每个列表最多 50 条，more=true 时按契约“查看全部”去向表给出列表页入口（data_gaps 没有列表页）。
 */

function Section({ title, k, data, testId, empty = '无', children, extra = 0, after = null }: {
  title: string; k: ListKey; data: CachedTodayResponse; testId: string; empty?: string; children: ReactNode;
  /** T-F34：「数据缺口」区并入日报缺口（extra 为其行数，after 为其内容），二者都为空才显示空态 */
  extra?: number; after?: ReactNode;
}) {
  const list = data[k];
  const to = MORE_ROUTE[k];
  return (
    <section className="today-card" data-testid={testId} aria-label={title}>
      <div className="today-card-head">
        <span className="today-card-title">{title}</span>
        {/* 评审 m2：more=true 时显示“前 50 条”，不显示成总数 */}
        <span className="muted small" data-testid={`${testId}-count`}>{list.more ? `前 ${list.items.length} 条（共 50+ 条）` : `${list.items.length} 条`}</span>
        {list.more && to ? <Link className="small" to={to} data-testid={`${testId}-more`}>查看全部 ›</Link> : null}
      </div>
      {list.items.length ? children : extra ? null : <div className="muted small today-empty">{empty}</div>}
      {after}
    </section>
  );
}

const stockLink = (code: string | null, name: string | null) =>
  code ? <Link to={`/stocks/${encodeURIComponent(code)}`}><span className="mono">{code}</span> {name}</Link> : <span className="muted">账户级</span>;

const focusColumns = (nonTradingDay: boolean, freshness: QuoteFreshnessOptions): ColumnsType<CachedTodayFocusRow> => [
  { title: '证券', key: 'sec', width: 150, render: (_, r) => stockLink(r.security_code, r.name) },
  { title: '现价', key: 'price', width: 80, align: 'right', render: (_, r) => <span className={`num ${pctClass(r.quote?.change_pct)}`}>{fmtPrice(r.quote?.price, securityTypeOf(r))}</span> },
  { title: '涨跌幅', key: 'chg', width: 80, align: 'right', render: (_, r) => <span className={`num ${pctClass(r.quote?.change_pct)}`}>{r.quote?.change_pct != null ? `${signed(r.quote.change_pct)}%` : '—'}</span> },
  { title: '持仓占比', key: 'w', width: 80, align: 'right', render: (_, r) => (r.holding ? <span className="num">{r.holding.weight_pct == null ? '—' : `${fmtNum(r.holding.weight_pct)}%`}</span> : <span className="muted">未持有</span>) },
  {
    title: '候选信号', key: 'sg', render: (_, r) => (r.suggestion ? (
      <>
      {r.suggestion.actions.map((a) => <ResearchNotice key={a.strategy_key} item={a} />)}
      <Link to={`/suggestions/${r.suggestion.id}`} className="today-sg">
        <ConsensusBadge status={r.suggestion.consensus} />
        {r.suggestion.actions.map((a) => <ActionBadge key={a.strategy_key} action={a.action} strategyName={a.strategy_name} tLeg={a.t_leg} lifecycle={a.lifecycle} />)}
        <Tag color={Object.hasOwn(EXECUTABILITY, r.suggestion.executability_status) ? EXECUTABILITY[r.suggestion.executability_status].color : undefined}>{Object.hasOwn(EXECUTABILITY, r.suggestion.executability_status) ? EXECUTABILITY[r.suggestion.executability_status].text : '未知状态'}</Tag>
      </Link>
      </>
    ) : <span className="muted">无</span>),
  },
  // T-F36：做 T 视图（只对持仓行；只展示指标，不给动作或数量建议）
  { title: '分时（做T视图）', key: 'tv', width: 300, render: (_, r) => (r.holding ? <TViewCell code={r.security_code} t={r.t_view} nonTradingDay={nonTradingDay} /> : <span className="muted">—</span>) },
  { title: '不可执行原因', key: 'rs', width: 96, align: 'right', render: (_, r) => (r.active_reason_count ? <span className="num">{r.active_reason_count}</span> : <span className="muted">0</span>) },
  { title: '风险', key: 'risk', width: 70, render: (_, r) => (r.max_risk_level ? <Tag color={Object.hasOwn(RISK_LEVEL, r.max_risk_level) ? RISK_LEVEL[r.max_risk_level].color : undefined}>{Object.hasOwn(RISK_LEVEL, r.max_risk_level) ? RISK_LEVEL[r.max_risk_level].text : '未知级别'}</Tag> : <span className="muted">—</span>) },
  {
    title: '数据', key: 'ds', width: 120, render: (_, r) => {
      const { pendingClose, tableTime, formalLabel, status } = terminalQuoteDisplay(r, freshness);
      if (pendingClose) {
        return <>
          <div>{DAILY_CLOSE_PENDING}</div>
          <time className="muted small" dateTime={r.quote?.t}>{tableTime}</time>
        </>;
      }
      return <>
        <DataStatusTag status={status} asOf={r.data_as_of} />
        {formalLabel && <div className="muted small">{formalLabel}</div>}
      </>;
    },
  },
  // T-F33：自选入口（以 GET /watchlist 为准，不用行上的 in_watchlist，写入后无需等 /today 轮询）
  { title: '自选', key: 'wl', width: 150, render: (_, r) => <WatchlistToggle code={r.security_code} testId={`watchlist-focus-${r.security_code}`} /> },
];

export function TodayPage() {
  const q = useToday();
  // T-F34：只有 daily_report.status 为 ready 时才请求 /daily-reports/{date}（其余状态不请求，避免 404）
  const reportDate = q.data ? reportDateToFetch(q.data) : undefined;
  const rq = useDailyReport(reportDate);
  const t = q.data;
  // T-F34 全局状态（契约 §2.1）：先看不依赖日报的 S1–S5；日报 ready 时由日报 gaps 判 S6–S8/S9；日报未取回前不判定
  const report = t && reportDate && rq.data ? rq.data : null;
  const reportFaults = report?.gaps.filter((g) => g.reason !== 'suspended') ?? [];
  const reportSuspensions = report?.gaps.filter((g) => g.reason === 'suspended') ?? [];
  const pre = t ? preReportState(t) : null;
  // §7 ③：S9 只能来自日报判定（ready 且读取成功）；未 ready 且前置状态都不命中（如 15:00 前）时不判定，不显示状态条与 R2
  const state: GlobalState | null = t ? (pre ?? (report ? reportState({ gaps: reportFaults }) : null)) : null;
  const needInstances = Boolean(t && state === 'S9' && !hasSuggestion(t));
  const iq = useStrategyInstances(needInstances);
  if (q.isLoading) return <Loading />;
  // 评审 M1：只有一次都没拿到数据时才整页报错；轮询失败时保留已有数据，只在顶部显示错误条
  if (!t) return <div className="page-scroll"><ErrorBox error={q.error ?? new Error('加载失败')} /></div>;
  const range = t.market.regime_position_range;
  const rec = Object.hasOwn(RECONCILIATION, t.reconciliation.status) ? RECONCILIATION[t.reconciliation.status] : { text: '未知状态', color: undefined };
  const dr = t.daily_report;
  const names = new Map([...(report?.stocks ?? []).map((x) => [x.security_code, x.name] as const), ...t.focus.items.map((r) => [r.security_code, r.name] as const)]);
  const reportGaps = report ? buildReportGaps(reportFaults, state ?? 'S9', (c) => names.get(c) ?? null, new Set(t.data_gaps.items.map((g) => g.key))) : null;
  const reportGapCount = reportGaps ? reportGaps.securities.length + reportGaps.general.length : 0;
  return (
    <div className="page-scroll today" data-testid="today-page">
      <div className="detail-head">
        <span className="q-name">今日关注</span>
        <QuoteStreamFallback path="/today" />
        <span className="small">交易日 <span className="mono">{t.trade_date}</span></span>
        <Tag data-testid="today-session">{Object.hasOwn(SESSION, t.session) ? SESSION[t.session] : '未知时段'}</Tag>
        <span className="small" data-testid="today-regime">
          大盘环境：{t.market.regime && Object.hasOwn(REGIME, t.market.regime) ? REGIME[t.market.regime] : '未知'}
          {range ? <span className="muted">（参考仓位区间 {fmtNum(range.min_pct, 0)}–{fmtNum(range.max_pct, 0)}%，模板参数，不是指令）</span> : null}
          {' '}
          <Tag color="warning" data-testid="today-regime-unverified">参数未验证｜仅供展示</Tag>
          <Tag color="warning">宽度阈值 0.50 / 0.40（参数未验证）</Tag>
          <Tag data-testid="today-regime-coverage">工程覆盖保护门槛（95%，参数未验证）</Tag>
        </span>
        <DataStatusTag status={t.market.data_status} />
        <span className="muted small">更新于 {fmtTime(t.server_time)}</span>
        <Link to="/notifications" className="small" data-testid="today-unread">未读通知 <span className="num">{t.unread_notifications}</span></Link>
      </div>
      {q.isError ? (
        <div data-testid="today-refresh-error">
          <ErrorBox error={q.error} prefix={`刷新失败，显示的是 ${fmtTime(t.server_time)} 的数据`} />
        </div>
      ) : null}
      <CardDisclaimer />
      <TodayStatusBar state={state} today={t} />

      <div className="today-status">
        <section className="today-card" data-testid="today-daily-report" aria-label="盘后日报">
          <div className="today-card-head"><span className="today-card-title">盘后日报</span></div>
          {dr.status === 'ready' ? (
            <Link to={`/daily-reports/${dr.date}`}>{dr.date} 日报已生成，查看 ›</Link>
          ) : dr.status === 'generating' ? (
            <span><Tag color="processing">生成中</Tag>{dr.date} 日报正在生成</span>
          ) : (
            // 评审 m3：非交易日没有日报；交易日收盘后生成
            <span className="muted" data-testid="today-report-not-yet">
              {t.session === 'non_trading_day' ? `${dr.date} 非交易日，无日报` : `${dr.date} 日报尚未生成（收盘后生成）`}
            </span>
          )}
        </section>
        <section className="today-card" data-testid="today-reconciliation" aria-label="对账">
          {/* 评审 m4：/today 的对账状态只针对默认账户 */}
          <div className="today-card-head"><span className="today-card-title">对账</span><span className="muted small">默认账户</span></div>
          <span>
            <Tag color={rec.color}>{rec.text}</Tag>
            {t.reconciliation.status === 'not_imported' ? (
              <Link to="/portfolio/import">导入交割单 ›</Link>
            ) : (
              <>
                差异 <span className="num">{t.reconciliation.diff_count}</span> 项，其中重要 <span className="num">{t.reconciliation.important_count}</span> 项
                {t.reconciliation.as_of ? <span className="muted small">（截至 {fmtTime(t.reconciliation.as_of)}）</span> : null}
                {' '}<Link to="/portfolio?tab=reconciliation">查看默认账户对账 ›</Link>
              </>
            )}
          </span>
        </section>
        {report ? <TodayAccount report={report} today={t} /> : null}
      </div>

      <Section title="重点关注" k="focus" data={t} testId="today-focus">
        <Table<CachedTodayFocusRow>
          size="small" pagination={false} rowKey="security_code" dataSource={t.focus.items}
          columns={focusColumns(t.session === 'non_trading_day', {
            now: t.server_time, session: t.session, tradeDate: t.trade_date, staleThresholdS: t.stale_threshold_s,
          })}
          aria-label="重点关注列表"
        />
      </Section>
      {needInstances ? <NoSignals instances={iq} /> : null}

      <WatchlistSection />

      <div className="today-grid">
        <Section title="待确认的计划草案" k="pending_plan_drafts" data={t} testId="today-drafts">
          <ul className="today-list">
            {t.pending_plan_drafts.items.map((d) => (
              <li key={d.id}>
                <Link to={`/plan-drafts/${d.id}`}>{d.name} <span className="mono muted">{d.security_code}</span></Link>
                <ActionBadge action={d.action} />
                <Tag color={Object.hasOwn(PLAN_DRAFT_STATUS, d.status) ? PLAN_DRAFT_STATUS[d.status].color : undefined}>{Object.hasOwn(PLAN_DRAFT_STATUS, d.status) ? PLAN_DRAFT_STATUS[d.status].text : '未知状态'}</Tag>
                <span className="muted small">{d.valid_until ? `有效至 ${fmtTime(d.valid_until)}` : '未设有效期'}</span>
              </li>
            ))}
          </ul>
        </Section>

        <Section title="风险提示" k="risk_flags" data={t} testId="today-risks">
          <ul className="today-list">
            {/* 评审 m5：有 risk_event_id 时用它作 key，否则 control + security_code */}
            {t.risk_flags.items.map((f) => (
              <li key={f.risk_event_id ?? `${f.control}-${f.security_code ?? 'acct'}`}>
                <Tag color={Object.hasOwn(RISK_LEVEL, f.level) ? RISK_LEVEL[f.level].color : undefined}>{Object.hasOwn(RISK_LEVEL, f.level) ? RISK_LEVEL[f.level].text : '未知级别'}</Tag>
                <span className="small">{Object.hasOwn(RISK_CONTROL, f.control) ? RISK_CONTROL[f.control] : '未知风控'}</span>
                {stockLink(f.security_code, f.name)}
                <span>{f.message}</span>
                {f.gated_actions.length ? <span className="muted small">受限动作：{f.gated_actions.map((a) => Object.hasOwn(ACTION_SHORT, a) ? ACTION_SHORT[a] : '未知动作').join('、')}</span> : null}
                {f.quantity_cap !== null ? <span className="muted small">数量上限 <span className="num">{fmtNum(f.quantity_cap, 0)}</span></span> : null}
                {f.risk_event_id ? (
                  <Link className="small" to={`/risk-controls?tab=events&event=${encodeURIComponent(f.risk_event_id)}`} data-testid={`risk-event-${f.risk_event_id}`}>风控事件 ›</Link>
                ) : null}
              </li>
            ))}
          </ul>
        </Section>

        <Section title="今日解除的不可执行原因" k="released_reasons" data={t} testId="today-released">
          <ul className="today-list">
            {t.released_reasons.items.map((r) => (
              <li key={r.reason_id}>
                <Tag>{Object.hasOwn(REASON_CODE, r.code) ? REASON_CODE[r.code] : r.code}</Tag>
                <Link to={`/candidate-signals/${r.signal_id}`}>{r.name} <span className="mono muted">{r.security_code}</span></Link>
                <span className="muted small">解除于 {fmtTime(r.released_at)}</span>
              </li>
            ))}
          </ul>
        </Section>

        <Section title="今日失效" k="invalidations_today" data={t} testId="today-invalidations">
          <ul className="today-list">
            {t.invalidations_today.items.map((x) => (
              <li key={`${x.suggestion_id}-${x.strategy_key}-${x.at}`}>
                <Link to={`/suggestions/${x.suggestion_id}`}>{x.name} <span className="mono muted">{x.security_code}</span></Link>
                <span className="mono small muted">{x.strategy_key}</span>
                <span>{x.text}</span>
                <span className="muted small">{fmtTime(x.at)}</span>
              </li>
            ))}
          </ul>
        </Section>
      </div>

      <div className="today-grid">
        <Section title="提醒" k="alerts" data={t} testId="today-alerts">
          <ul className="today-list">
            {t.alerts.items.map((a) => (
              <li key={a.id} data-testid={`alert-${a.id}`}>
                <Tag color={severityTag(a.severity).color}>{severityTag(a.severity).text}</Tag>
                {a.status === 'new' ? <span className="today-unread-dot" data-testid="alert-unread" aria-label={ALERT_STATUS.new} title={ALERT_STATUS.new} /> : null}
                <span>{a.title}</span>
                {stockLink(a.security_code, a.name)}
                <span className="muted small">触发于 {fmtTime(a.triggered_at)}</span>
                {a.data_as_of ? <span className="muted small">数据截至 {fmtTime(a.data_as_of)}</span> : null}
                {a.affected_plans.map((p) => (
                  <Link key={`${p.plan_id}-${p.plan_version_no}`} className="small" to={`/plans/${encodeURIComponent(p.plan_id)}`}>计划 v{p.plan_version_no} ›</Link>
                ))}
                <EvidenceChips ids={a.evidence_ids} evidence={t.evidence} />
              </li>
            ))}
          </ul>
        </Section>

        <Section title="计划触发" k="plan_triggers" data={t} testId="today-plan-triggers">
          <div className="muted small today-note">只提示计划条件已满足，不下单</div>
          <ul className="today-list">
            {t.plan_triggers.items.map((p) => (
              <li key={`${p.plan_id}-${p.condition_id}`} data-testid={`plan-trigger-${p.condition_id}`}>
                <Tag color={Object.hasOwn(PLAN_CONDITION_KIND, p.condition_kind) ? (p.condition_kind === 'invalidation' ? 'red' : 'blue') : undefined} data-kind={p.condition_kind}>{Object.hasOwn(PLAN_CONDITION_KIND, p.condition_kind) ? PLAN_CONDITION_KIND[p.condition_kind] : '未知条件'}</Tag>
                {stockLink(p.security_code, p.name)}
                <span>{p.condition_text}</span>
                <Link className="small" to={`/plans/${encodeURIComponent(p.plan_id)}`}>计划 v{p.plan_version_no} ›</Link>
                <span className="muted small">{fmtTime(p.triggered_at)}</span>
                <EvidenceChips ids={p.evidence_ids} evidence={t.evidence} />
              </li>
            ))}
          </ul>
        </Section>

        <Section title="数据缺口" k="data_gaps" data={t} testId="today-data-gaps" empty={reportSuspensions.length ? '暂无缺数故障' : '数据完整'} extra={reportGapCount}
          after={<>
            {reportGaps ? <ReportGaps view={reportGaps} /> : null}
            {reportSuspensions.length ? (
              <ul className="today-list" aria-label="日报停牌说明">
                {reportSuspensions.map((g, i) => <li key={`${g.key}-${i}`}><Tag>{GAP_REASON.suspended}</Tag><span>{g.message}</span></li>)}
              </ul>
            ) : null}
            {reportDate && rq.isError ? <div className="muted small" data-testid="today-report-gaps-error">日报详情暂时读取失败，分析缺口稍后显示。</div> : null}
          </>}>
          <ul className="today-list">
            {t.data_gaps.items.map((g) => {
              const route = safeInternalRoute(g.route);
              return (
                <li key={g.key} data-testid={`data-gap-${g.key}`}>
                  <Tag color={Object.hasOwn(GAP_REASON, g.reason) ? (g.reason === 'data_licence_unavailable' ? 'red' : 'orange') : undefined}>{Object.hasOwn(GAP_REASON, g.reason) ? GAP_REASON[g.reason] : '未知原因'}</Tag>
                  <span className="muted small">{Object.hasOwn(DATA_GAP_SCOPE, g.scope) ? DATA_GAP_SCOPE[g.scope] : '未知范围'}{g.dataset ? ` · ${g.dataset}` : ''}</span>
                  <span>{g.message}</span>
                  {g.securities.length ? (
                    <span className="small">
                      {g.securities.map((x) => <Link key={x.security_code} to={`/stocks/${encodeURIComponent(x.security_code)}`} className="today-gap-sec">{x.name}</Link>)}
                      <span className="muted">共 {g.security_count} 只</span>
                    </span>
                  ) : null}
                  {g.since ? <span className="muted small">自 {fmtTime(g.since)}</span> : null}
                  {route ? <Link className="small" to={route} data-testid="data-gap-route">去处理 ›</Link> : null}
                </li>
              );
            })}
          </ul>
        </Section>
      </div>
    </div>
  );
}
