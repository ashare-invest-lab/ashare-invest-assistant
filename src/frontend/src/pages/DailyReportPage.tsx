import { labelOf, tagOf } from '../lib/explanations';
import { ExplanationView } from '../components/ExplanationView';
import { DailyDimensions } from '../features/daily/DailyDimensions';
import { IS_MOCK } from '../lib/env';
import { Alert, Button, Segmented, Select, Tag } from 'antd';
import { useEffect, useId, useRef } from 'react';
import { Link, Navigate, useLocation, useNavigate, useParams, useSearchParams } from 'react-router';
import { useDailyReport, useDailyReportPages, useDailyReports } from '../api/queries';
import type { DailyReport, DailyReportStock, Evidence, Gap, TextWithEvidence } from '../api/types';
import { ActionBadge, ConsensusBadge, DataStatusTag, EmptyState, ErrorBox, Loading } from '../components/common';
import { EvidenceChips } from '../components/EvidenceChips';
import { CardDisclaimer } from '../components/RiskDisclosure';
import { DIMENSION, EXECUTABILITY, GAP_REASON, RECONCILIATION, REGIME, RISK_LEVEL } from '../i18n/labels';
import { fmtNum, fmtTime, pctClass, signed } from '../lib/format';
import { PENDING_ROUTE, STOCK_FILTERS, type StockFilter } from './dailyReportRoutes';

const CHANGE = { new: { t: '新增', c: 'blue' }, changed: { t: '有变化', c: 'orange' }, unchanged: { t: '无变化', c: 'default' }, removed: { t: '已移出', c: 'default' } } as const;
const CHANGE_FIELD: Record<DailyReportStock['change_fields'][number], string> = {
  actions: '策略动作', confidence_level: '置信等级', executability: '可执行性', max_risk_level: '最高风险级别',
};
const VS_REGIME = { below: '低于参考区间', within: '在参考区间内', above: '高于参考区间' } as const;

const FILTER_LABEL: Record<StockFilter, string> = { all: '全部', changed: '新增 / 有变化', unchanged: '无变化', removed: '已移出' };
const matchFilter = (s: DailyReportStock, f: StockFilter) =>
  f === 'all' || (f === 'changed' ? s.change_from_previous === 'new' || s.change_from_previous === 'changed' : s.change_from_previous === f);


const clampPct = (v: number) => Math.min(100, Math.max(0, Number.isFinite(v) ? v : 0));
const formatDataTime = (t: string | null | undefined) => t == null ? '—（无来源）' : fmtTime(t);

function Lines({ items, r }: { items: TextWithEvidence[]; r: DailyReport }) {
  if (!items.length) return <span className="muted small">无</span>;
  return <>{items.map((x, i) => <div key={i} className="tw small"><span>· {x.text}</span><EvidenceChips ids={x.evidence_ids} evidence={r.evidence} /></div>)}</>;
}

/** /daily-reports：跳到最新一期 */
export function DailyReportIndex() {
  const list = useDailyReports();
  if (list.isLoading) return <Loading />;
  if (list.isError) return <ErrorBox error={list.error} />;
  const latest = list.data?.items[0];
  return latest ? <Navigate to={`/daily-reports/${latest.date}`} replace /> : <EmptyState title="暂无日报" description="尚未找到已生成的日报；本页仅读取已有快照，不触发生成。" />;
}

const LOAD_MORE = '__more__';

/** 日期切换：游标分页的日期下拉 + 上一期 / 下一期（列表按日期倒序） */
function DateSwitcher({ date }: { date: string }) {
  const navigate = useNavigate();
  // 评审 7afbc06 m2：切换日期时保留 ?filter= 等查询参数
  const { search, pathname } = useLocation();
  const go = (d: string) => navigate({ pathname: `/daily-reports/${d}`, search });
  const pages = useDailyReportPages();
  const dates = (pages.data?.pages ?? []).flatMap((p) => p.items.map((x) => x.date));
  const idx = dates.indexOf(date);
  // 评审 7afbc06 m1：当前是已加载的最后一项且还有下一页时，加载完直接跳到新一页的第一项
  // 评审 b23401a N6：等待期间用户换了日期（看地址，不看仍在显示的旧数据）或离开了页面，就不再跳转
  const pathRef = useRef(pathname);
  useEffect(() => { pathRef.current = pathname; }, [pathname]);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const loadOlder = async () => {
    const from = pathname;
    const res = await pages.fetchNextPage();
    if (!alive.current || pathRef.current !== from) return;
    const all = (res.data?.pages ?? []).flatMap((p) => p.items.map((x) => x.date));
    const i = all.indexOf(date);
    const next = i >= 0 ? all[i + 1] : undefined;
    if (next) go(next);
  };
  const older = idx >= 0 ? dates[idx + 1] : undefined;
  const newer = idx > 0 ? dates[idx - 1] : undefined;
  const options = [
    ...(idx < 0 ? [{ value: date, label: date }] : []),
    ...dates.map((d) => ({ value: d, label: d })),
    ...(pages.hasNextPage ? [{ value: LOAD_MORE, label: pages.isFetchingNextPage ? '加载中…' : '加载更早…' }] : []),
  ];
  return (
    <div className="report-dates">
      <Button size="small" disabled={!older && !pages.hasNextPage} aria-label="上一期"
        onClick={() => (older ? go(older) : void loadOlder())}>‹ 上一期</Button>
      <Select
        size="small" value={date} style={{ width: 130 }} aria-label="选择日期" options={options} loading={pages.isLoading}
        onChange={(d) => (d === LOAD_MORE ? void pages.fetchNextPage() : go(d))}
      />
      <Button size="small" disabled={!newer} aria-label="下一期" onClick={() => newer && go(newer)}>下一期 ›</Button>
      {pages.isError ? (
        <Alert
          type="error" role="alert" aria-label="日报日期列表错误" className="small" style={{ padding: '4px 8px' }}
          title={pages.isFetchNextPageError ? '更早日期加载失败，已加载日期保留' : '日期列表加载失败'}
          action={<Button size="small" aria-label="重试" loading={pages.isFetching}
            onClick={() => void (pages.isFetchNextPageError ? pages.fetchNextPage() : pages.refetch())}>重试</Button>}
        />
      ) : null}
    </div>
  );
}

function StockCard({ s, r }: { s: DailyReportStock; r: DailyReport }) {
  const navigate = useNavigate();
  const to = s.suggestion_id ? `/suggestions/${s.suggestion_id}` : null;
  const open = () => to && navigate(to);
  const titleId = useId();
  const hasClose = s.close != null;
  const stockGaps = [
    ...r.gaps.filter((g) => g.key.includes(s.security_code)),
    ...(s.dimensions ?? []).flatMap((dimension) => dimension.gaps),
  ];
  const lacksResearch = stockGaps.some((g) => g.reason !== 'suspended');
  const researchUnverified = !lacksResearch && hasClose && (s.data_status === 'partial' || s.data_status === 'unavailable');
  const strategyDisabled = s.suggestion == null && s.change_from_previous !== 'removed';
  return (
    // 评审 b23401a N4/N5：卡片本身不再是 role="link"（避免证据标签这类可聚焦元素嵌套在链接里）；
    // 键盘和读屏用标题上的真实链接，链接名带“查看候选信号卡”的去向说明；鼠标点卡片空白处仍可进入
    <section
      className={`panel stock-card ${s.change_from_previous === 'removed' ? 'dim' : ''} ${to ? 'clickable' : 'static'}`}
      data-testid={`stc-${s.security_code}`}
      aria-labelledby={titleId}
      {...(to ? { onClick: open } : {})}
    >
      <div className="stc-head">
        {to ? (
          <Link id={titleId} to={to} className="stc-title" onClick={(e) => e.stopPropagation()} data-testid={`stc-link-${s.security_code}`}>
            <b>{s.name}</b> <span className="mono muted small">{s.security_code}</span><span className="sr-only">：查看候选信号卡</span>
          </Link>
        ) : (
          <span id={titleId} className="stc-title"><b>{s.name}</b> <span className="mono muted small">{s.security_code}</span></span>
        )}
        {s.change_from_previous === null ? <Tag>无比较基准 · 见数据缺口</Tag> : <Tag color={(labelOf(CHANGE, s.change_from_previous) ?? { t: '未知', c: undefined }).c}>{(labelOf(CHANGE, s.change_from_previous) ?? { t: '未知', c: undefined }).t}</Tag>}
        {s.change_fields?.length ? <span className="muted small">变化：{s.change_fields.map((field) => (labelOf(CHANGE_FIELD, field) ?? '未知')).join('、')}</span> : null}
        <span className="spacer" />
        {/* v0.2.3 #3：收盘价、涨跌幅、数据状态、最高风险级别 */}
        <span className={`mono small ${pctClass(s.change_pct)}`} data-testid="stc-close">
          收盘价 {s.close ?? '—（缺数据）'} · 涨跌幅 {s.change_pct == null ? '—（缺数据）' : `${signed(s.change_pct)}%`}
        </span>
        <DataStatusTag status={s.data_status} />
        {s.max_risk_level ? <Tag color={tagOf(RISK_LEVEL, s.max_risk_level).color}>风险 {tagOf(RISK_LEVEL, s.max_risk_level).text}</Tag> : null}
        {s.suggestion ? <ConsensusBadge status={s.suggestion.consensus} /> : null}
      </div>
      {hasClose || lacksResearch || strategyDisabled ? (
        <div className="badges report-stock-states">
          {hasClose ? <Tag className="report-state-close">收盘价可用</Tag> : null}
          {lacksResearch ? <Tag className="report-state-research">研究数据不足</Tag> : null}
          {researchUnverified ? <Tag>研究状态未验证</Tag> : null}
          {strategyDisabled ? <Tag>策略未启用</Tag> : null}
        </div>
      ) : null}
      {s.suggestion?.actions.length ? (
        <div className="badges">{s.suggestion.actions.map((x) => <ActionBadge key={x.strategy_key} action={x.action} strategyName={x.strategy_name} tLeg={x.t_leg} lifecycle={x.lifecycle} />)}</div>
      ) : <div className="small muted">{s.change_from_previous === 'removed' ? '已移出持仓与自选，本期不再生成策略结论' : '暂无启用的策略实例'}</div>}
      {s.suggestion ? (
        <div className="small muted">
          {tagOf(EXECUTABILITY, s.suggestion.executability_status).text}
          {s.suggestion.top_score != null ? ` · 最高满足度 ${s.suggestion.top_score}` : ''}
          {s.suggestion.divergent_dimensions.length ? ` · 分歧维度：${s.suggestion.divergent_dimensions.map((d) => (labelOf(DIMENSION, d) ?? '未知')).join('、')}` : ''}
        </div>
      ) : null}
      <div className="report-stock-notes">
        <div className="stc-sec"><h3>要点</h3><Lines items={s.highlights} r={r} /></div>
        <div className="stc-sec stc-inv"><h3>失效条件</h3><Lines items={s.invalidation} r={r} /></div>
        <div className="stc-sec"><h3>次日关注</h3><Lines items={s.next_watch} r={r} /></div>
      </div>
      <DailyDimensions stock={s} evidence={r.evidence} />
      {s.explanation ? <details onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()} data-testid={`stock-explanation-${s.security_code}`}><summary>本股解释</summary><ExplanationView explanation={s.explanation} evidence={r.evidence.filter((e) => e.id.startsWith(`${s.security_code}:`))} testId={`report-stock-explanation-${s.security_code}`} title="本股解释" /></details> : null}
      <div className="small" onClick={(e) => e.stopPropagation()}><Link to={`/risk-controls?security_code=${encodeURIComponent(s.security_code)}`}>查看当前风控设置与事件</Link>{to ? <> · <Link to={to + "#sg-tracking"}>查看候选信号模拟结果</Link></> : null}</div>
    </section>
  );
}

function AccountPanel({ r }: { r: DailyReport }) {
  const a = r.account;
  const range = r.market.regime_position_range;
  const lo = range ? clampPct(Number(range.min_pct)) : 0;
  const hi = range ? clampPct(Number(range.max_pct)) : 0;
  const rec = tagOf(RECONCILIATION, r.reconciliation.status);
  const recTo = r.account_id ? `/portfolio?tab=reconciliation&account_id=${encodeURIComponent(r.account_id)}` : null;
  return (
    <section className="panel acct" data-testid="report-account">
      <div className="panel-head">
        <span className="panel-title">账户概览</span>
        <Tag color={rec.color} data-testid="report-rec">
          {rec.text}{r.reconciliation.diff_count ? ` · ${r.reconciliation.diff_count} 处差异` : ''}{r.reconciliation.important_count ? `（重要 ${r.reconciliation.important_count}）` : ''}
        </Tag>
        {r.reconciliation.as_of ? <span className="muted small">对账于 {fmtTime(r.reconciliation.as_of)}</span> : null}
        {recTo && r.reconciliation.status === 'diff' ? <Link className="small" to={recTo}>查看对账 ›</Link> : null}
      </div>
      {a ? (
        <>
          <div className="stat-grid">
            <div><label>总资产</label><b className="mono">{fmtNum(a.total_assets)}</b></div>
            <div><label>现金余额</label><b className="mono">{fmtNum(a.cash)}</b></div>
            <div><label>总仓位</label><b className="mono">{a.position_pct === null ? '—（缺少资产分母）' : `${fmtNum(a.position_pct, 1)}%`}</b></div>
            <div><label>当日盈亏</label><b className={`mono ${pctClass(a.pnl_day)}`}>{a.pnl_day === null ? '—（缺少计算基准）' : signed(a.pnl_day)}</b></div>
          </div>
          <div className="regime">
            <div className="small">
              大盘环境 <Tag color={labelOf(REGIME, r.market.regime) ? 'blue' : undefined}>{r.market.regime ? (labelOf(REGIME, r.market.regime) ?? '未知') : '未知'}</Tag>
              {range ? `参考仓位区间 ${lo}–${hi}%（模板参数，不是指令）` : '参考仓位区间：缺失'}{a.position_vs_regime ? ` · 当前${(labelOf(VS_REGIME, a.position_vs_regime) ?? '未知')}` : ''}
            </div>
            {range && a.position_pct !== null ? (
              <div className="regime-bar" role="img" aria-label={`当前仓位 ${a.position_pct === null ? '—（缺少资产分母）' : `${fmtNum(a.position_pct, 1)}%`}，参考区间 ${lo}–${hi}%`}>
                <div className="band" style={{ left: `${lo}%`, width: `${Math.max(0, hi - lo)}%` }} />
                <div className="mark" style={{ left: `${clampPct(Number(a.position_pct))}%` }} />
              </div>
            ) : null}
          </div>
        </>
      ) : (
        <div className="muted small" data-testid="report-no-account">
          {r.reconciliation.status === 'not_imported' ? '尚未导入交割单，账户概览为空。' : '本期日报未关联账户。'}
          <Link to="/portfolio/import">去导入交割单 ›</Link>
        </div>
      )}
    </section>
  );
}

export function DailyReportPage() {
  const { date } = useParams();
  const q = useDailyReport(date);
  const report = q.isError ? undefined : q.data;
  return (
    <div className="page-scroll report" data-testid={report ? 'daily-report' : undefined}>
      <div className="detail-head">
        <h1 className="q-name">盘后日报</h1>
        {date ? <DateSwitcher date={date} /> : null}
        {report ? <>
          <Tag>不可变快照</Tag>
          <DataStatusTag status={report.data_status} asOf={report.data_as_of} gaps={report.gaps} />
        </> : null}
      </div>
      {q.isLoading ? <Loading /> : report ? <DailyReportBody r={report} /> : <>
        <ErrorBox error={q.error ?? new Error('未找到日报')} />
        <div className="small" style={{ marginTop: 6 }}><Link to="/daily-reports">查看最新一期日报 ›</Link></div>
      </>}
    </div>
  );
}

function reportGapGroup(key: string): string | undefined {
  if (key === 'cash' || key === 'account' || key === 'account.pnl_day' || /^account\.[0-9A-Za-z]+\.[A-Z]{2}\.price$/.test(key)) {
    return 'account';
  }
  if (key === 'market' || key.startsWith('market.')) return 'market';
  if (key === 'pipeline' || key.startsWith('pipeline.')) return 'pipeline';
  if (key === 'stocks.change_from_previous') return 'stocks';

  // 证券代码包含交易所后缀，例如 <code>.SH；维度从后缀之后匹配。
  const stock = /^stocks\.[0-9A-Za-z]+\.[A-Z]{2}(?:\.bars|\.(technical|capital|fundamental|sentiment|sector_market|news)\..+)?$/.exec(key);
  if (stock) return stock[1] ?? 'stocks';
}

function ReportGapDetails({ gaps, gapCount }: { gaps: Gap[]; gapCount: number }) {
  const groups = new Map<string, { name: string; unverified: boolean; items: Gap[] }>();
  for (const gap of gaps) {
    const group = reportGapGroup(gap.key);
    const id = group === undefined ? `key:${gap.key}` : `group:${group}`;
    const existing = groups.get(id);
    if (existing) existing.items.push(gap);
    else groups.set(id, { name: group ?? gap.key, unverified: group === undefined, items: [gap] });
  }
  return (
    <details className="report-gap-details" data-testid="report-gap-details">
      <summary>查看全部 {gaps.length} 项{gapCount === gaps.length ? '缺口与来源说明' : '数据与来源说明'}</summary>
      {[...groups].map(([id, { name, unverified, items }]) => (
        <section className="report-gap-group" key={id} aria-label={unverified ? `${name} 未验证` : name}>
          <div className="report-gap-group-head">
            <h3>{name}</h3>
            {unverified ? <span className="muted small">未验证</span> : null}
          </div>
          <ul className="report-gap-list">
            {items.map((g, i) => (
              <li key={`${g.key}-${i}`}>
                <details open>
                  <summary><Tag>{labelOf(GAP_REASON, g.reason) ?? '未知'}</Tag><span className="mono small">{g.key}</span></summary>
                  <p>{g.message}</p>
                </details>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </details>
  );
}

function ReportEvidenceTimes({ evidence }: { evidence: Evidence[] }) {
  return (
    <section className="report-section" aria-labelledby="report-evidence-times-title">
      <h2 id="report-evidence-times-title">证据时点</h2>
      <details className="panel report-table-panel">
        <summary>查看 {evidence.length} 项证据时点</summary>
        <table className="report-table" aria-labelledby="report-evidence-times-title">
          <thead><tr><th scope="col">证据</th><th scope="col">数据时点</th><th scope="col">抓取时点</th></tr></thead>
          <tbody>
            {evidence.map((item) => (
              <tr key={item.id}>
                <th scope="row" className="mono">{item.id}</th>
                <td className="mono">{formatDataTime(item.data_as_of)}</td>
                <td className="mono">{formatDataTime(item.fetched_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </section>
  );
}

function SnapshotQuotes({ date, stocks }: Pick<DailyReport, 'date' | 'stocks'>) {
  return (
    <section id="report-snapshot-quotes" className="report-section" tabIndex={-1} aria-labelledby="report-snapshot-quotes-title">
      <h2 id="report-snapshot-quotes-title">{date} 本快照当日收盘</h2>
      {stocks.length ? (
        <div className="panel report-table-panel">
          <table className="report-table" aria-labelledby="report-snapshot-quotes-title">
            <thead><tr><th scope="col">证券</th><th scope="col">收盘价</th><th scope="col">涨跌幅</th></tr></thead>
            <tbody>
              {stocks.map((stock) => (
                <tr key={stock.security_code}>
                  <th scope="row">{stock.name} <span className="mono muted small">{stock.security_code}</span></th>
                  <td className="mono">{stock.close ?? '—（缺数据）'}</td>
                  <td className={`mono ${pctClass(stock.change_pct)}`}>{stock.change_pct == null ? '—（缺数据）' : `${signed(stock.change_pct)}%`}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="muted small">本快照没有证券行情。</p>}
    </section>
  );
}

function DailyReportBody({ r }: { r: DailyReport }) {
  const [sp, setSp] = useSearchParams();
  const gapCount = r.gaps.filter((g) => g.reason !== 'suspended').length;
  const gapHeading = gapCount ? '数据缺口' : '停牌说明';
  const raw = sp.get('filter');
  const filter: StockFilter = (STOCK_FILTERS as readonly string[]).includes(raw ?? '') ? (raw as StockFilter) : 'all';
  const count = (f: StockFilter) => r.stocks.filter((s) => matchFilter(s, f)).length;
  const shown = r.stocks.filter((s) => matchFilter(s, filter));
  const setFilter = (f: StockFilter) => {
    const next = new URLSearchParams(sp);
    if (f === 'all') next.delete('filter'); else next.set('filter', f);
    setSp(next, { replace: true });
  };
  return (
    <>
      <div className="report-meta small" role="group" aria-label="日报快照信息">
        <p>日报日期 {r.date}</p>
        <p>生成于 {fmtTime(r.generated_at)}</p>
        <p>数据截至 {formatDataTime(r.data_as_of)}</p>
        <p>说明来源 {r.explanation.source === 'template' ? '模板' : 'LLM'}</p>
      </div>
      <nav className="report-nav small" aria-label="日报章节">
        <a href="#report-overview">本期总览</a>
        {r.gaps.length ? <a href="#report-data-gaps">{gapCount ? `数据缺口（${gapCount}）` : gapHeading}</a> : null}
        <a href="#report-context">账户与市场</a>
        <a href="#report-stocks">逐股卡片</a>
        <a href="#report-snapshot-quotes">去当日行情 {r.date}</a>
      </nav>
      {IS_MOCK ? <Alert type="info" title="示例数据 · 日报六维事实与缺口均为合成示例" /> : <Alert type="info" title="真实日报接口 · 仅读取已生成的本人不可变快照；缺数据不补算、不当中性。" />}
      <section id="report-overview" className="report-section" aria-labelledby="report-overview-title">
        <h2 id="report-overview-title">本期总览</h2>
        <div className="report-summary"><ExplanationView explanation={r.explanation} evidence={r.evidence} testId="report-explanation" title="日报整体解释" /></div>
        <CardDisclaimer />
      </section>
      {r.evidence.length ? <ReportEvidenceTimes evidence={r.evidence} /> : null}
      {r.gaps.length ? (
        <section id="report-data-gaps" className="report-section" aria-labelledby="report-data-gaps-title">
          <h2 id="report-data-gaps-title">{gapHeading}</h2>
          <Alert
            className="gap-alert" type={gapCount ? 'warning' : 'info'} showIcon data-testid="report-gaps"
            title={gapCount ? `数据缺口 ${gapCount} 项（缺失不臆测；相关维度标为“未知”）` : '已确认停牌'}
            description={<ReportGapDetails gaps={r.gaps} gapCount={gapCount} />}
          />
        </section>
      ) : null}

      <section id="report-context" className="report-section" aria-labelledby="report-context-title">
        <h2 id="report-context-title">账户与市场</h2>
        <div className="report-top">
        <AccountPanel r={r} />
        <section className="panel expo">
          <div className="panel-head"><span className="panel-title">市场</span></div>
          <div className="muted small">市场数据时点 {formatDataTime(r.market.data_as_of)}</div>
          {r.market.breadth ? (
            <div className="small mono">上涨 <b className="up">{r.market.breadth.up}</b> · 下跌 <b className="down">{r.market.breadth.down}</b> · 涨停 {r.market.breadth.limit_up} · 跌停 {r.market.breadth.limit_down}</div>
          ) : <div className="muted small" data-testid="report-no-breadth">市场宽度：缺失</div>}
          <Lines items={r.market.summary} r={r} />
        </section>
        <section className="panel acct-risk" data-testid="report-pending">
          <div className="panel-head"><span className="panel-title">待处理</span></div>
          <div className="small">
            计划草案 <b className="mono">{r.pending.plan_drafts}</b> 份
            {r.pending.plan_drafts ? <> <Link to={PENDING_ROUTE.plan_drafts}>查看 ›</Link></> : null}
          </div>
          <div className="small">
            未解除的不可执行原因 <b className="mono">{r.pending.active_reasons}</b> 项
            {r.pending.active_reasons ? <> <Link to={PENDING_ROUTE.active_reasons}>查看 ›</Link></> : null}
          </div>
        </section>
        </div>
      </section>

      <SnapshotQuotes date={r.date} stocks={r.stocks} />
      <section id="report-stocks" className="report-section" aria-labelledby="report-stocks-title">
      <div className="panel-head section-gap">
        <h2 id="report-stocks-title">逐股卡片（持仓 + 自选，共 {r.stocks.length} 只）</h2>
        <Segmented
          size="small" value={filter} onChange={(v) => setFilter(v as StockFilter)} aria-label="按变化筛选"
          options={STOCK_FILTERS.map((f) => ({ value: f, label: `${(labelOf(FILTER_LABEL, f) ?? '未知')} ${count(f)}` }))}
        />
        <span className="muted small">各策略结论并列；点击卡片进入候选信号卡</span>
      </div>
      {shown.length ? (
        <div className="stock-grid">{shown.map((s) => <StockCard key={s.security_code} s={s} r={r} />)}</div>
      ) : <div data-testid="report-empty"><EmptyState title={r.stocks.length ? '没有符合筛选条件的证券' : '本期没有持仓或自选证券'} description="可调整日期或筛选条件查看已有内容；空列表不代表数据齐全。" /></div>}
      </section>
    </>
  );
}
