import { labelOf } from '../../lib/explanations';
import { useState } from 'react';
import { Button, Segmented, Table, Tag } from 'antd';
import { LocalHistory } from './LocalHistory';
import { PublicDailyReference } from './PublicDailyReference';
import type { ColumnsType } from 'antd/es/table';
import { Link } from 'react-router';
import { useMarketOverview, useSectorFlows } from '../../api/marketQueries';
import type { SectorFlow, SectorKind } from '../../api/marketTypes';
import type { MarketOverview } from '../../api/types';
import { DataStatusTag, ErrorBox, GapNote, Loading } from '../../components/common';
import { isPlannedMarketGap } from '../../features/daily/gapFields';
import { GAP_REASON, INDUSTRY_TAXONOMY, PROVIDER, REGIME, SESSION } from '../../i18n/labels';
import { fmtAmount, fmtClock, fmtNum, fmtTime, pctClass, signed } from '../../lib/format';
import { PriceChartPanel } from '../stock/PriceChartPanel';
import { MarketBasis } from './MarketBasis';

/** /market 市场概览（plan §2.3 能力 1 / §2.4）：指数、涨跌家数与涨跌停、regime 与参考仓位区间、两市成交额、板块资金 */
export function MarketPage() {
  const [local, setLocal] = useState<'file' | 'registered' | null>(null);
  if (local) return <div className="page-scroll">
    {local === 'file' ? <LocalHistory back={() => setLocal(null)} />
      : <PublicDailyReference back={() => setLocal(null)} />}
  </div>;
  return <LiveMarket openLocal={setLocal} />;
}

function LiveMarket({ openLocal }: { openLocal: (view: 'file' | 'registered') => void }) {
  const q = useMarketOverview();
  const [picked, setPicked] = useState<string | null>(null);
  const history = <><Button onClick={() => openLocal('file')}>本机历史行情</Button>
    <Button onClick={() => openLocal('registered')}>已登记日线</Button></>;
  if (q.isPending) return <div className="page-scroll" data-testid="market-page"><Loading />{history}</div>;
  if (q.isError) return <div className="page-scroll" data-testid="market-page"><ErrorBox error={q.error} />{history}</div>;
  const m = q.data;
  const pickedIndex = m.indices.find((i) => i.security_code === picked);
  if (picked !== null && !pickedIndex && !q.isPlaceholderData) setPicked(null);
  const selected = pickedIndex ?? m.indices[0];
  const visibleIndexCodes = new Set(selected ? m.indices.map((i) => i.security_code) : []);
  const primaryGaps: typeof m.gaps = [];
  const foldedGaps: typeof m.gaps = [];
  for (const g of m.gaps) {
    const idxCode = g.key.startsWith('market.indices.') ? g.key.slice('market.indices.'.length) : '';
    const foldedIndex = Boolean(idxCode) && g.reason !== 'data_licence_unavailable' && visibleIndexCodes.has(idxCode);
    if (isPlannedMarketGap(g) || foldedIndex) foldedGaps.push(g);
    else primaryGaps.push(g);
  }
  const marketGapAfter = foldedGaps.length > 0 ? (
    <details className="report-gap-planned" data-testid="market-gap-tier-planned">
      <summary className="focusable">待接入参数或分卡已展示说明（{foldedGaps.length} 项）</summary>
      <div>
        {foldedGaps.map((g, i) => (
          <span key={`${g.key}-${i}`} data-reason={g.reason}>
            {i ? '；' : ''}{labelOf(GAP_REASON, g.reason) ?? '未知'}（{g.message}）
          </span>
        ))}
      </div>
    </details>
  ) : undefined;
  return (
    <div className="page-scroll market-page" data-testid="market-page">
      <div className="mk-head">
        <span className="page-title">市场概览</span>
        <span className="mono">{m.trade_date}</span>
        <Tag variant="outlined">{(labelOf(SESSION, m.session) ?? '未知')}</Tag>
        <DataStatusTag status={m.data_status} asOf={m.data_as_of} gaps={m.gaps} />
        {/* F-07 + F-13 合并口径：data_as_of 为 null（契约 T-A53/A-12）时给出明确的「数据不可用（无数据时点）」，
            既不像 F-13 那样整条隐藏丢信息，也不编造时间；缺口原因另由下方 GapNote 披露 */}
        {m.data_as_of
          ? <span className="muted small mono">更新于 {fmtTime(m.data_as_of)}</span>
          : <span className="muted small mono">数据不可用（无数据时点）</span>}
        {history}
        {m.session === 'non_trading_day' && !q.isPlaceholderData && (
          <Link to={`/daily-reports/${m.trade_date}#report-context`}>查看 {m.trade_date} 盘后日报</Link>
        )}
      </div>
      <GapNote
        status={m.data_status}
        gaps={primaryGaps}
        asOf={m.data_as_of}
        testId="market-gap-note"
        emptySummary={foldedGaps.length > 0 ? '市场主链行情正常，待接入参数或分卡说明已折叠' : undefined}
        after={marketGapAfter}
      />
      <MarketBasis m={m} />
      {selected ? (
        <div className="index-strip" role="list" aria-label="主要指数">
          {m.indices.map((i) => {
            const active = i.security_code === selected.security_code;
            const clock = fmtClock(i.t);
            const cardGaps = m.gaps.filter((gap) => gap.key === `market.indices.${i.security_code}`);
            const isUnitGap = (gap: typeof cardGaps[number]) =>
              gap.reason === 'no_source' && gap.message === '指数成交额单位核实中。';
            const sourceGaps = cardGaps
              .filter((gap) => !isUnitGap(gap))
              .map((gap) => {
                const reason = labelOf(GAP_REASON, gap.reason) ?? '未知';
                return gap.message ? `${reason}（${gap.message}）` : reason;
              });
            return (
              <div
                role="listitem"
                key={i.security_code}
                className={`index-card${active ? ' active' : ''}`}
              >
                <button
                  type="button"
                  style={{
                    background: 'none', color: 'inherit', font: 'inherit', border: 0, padding: 0,
                    cursor: 'pointer', display: 'flex', alignItems: 'flex-start',
                    flexDirection: 'column', gap: 2, width: '100%',
                  }}
                  onClick={() => setPicked(i.security_code)}
                  aria-pressed={active}
                >
                  <span className="ic-name">{i.name}</span>
                  <span className="muted small mono">{i.security_code}</span>
                  <span className={`ic-price mono ${pctClass(i.change_pct)}`}>{fmtNum(i.price)}</span>
                  <span className={`mono ${pctClass(i.change_pct)}`}>{i.change_pct === null ? '—' : `${signed(i.change_pct)}%`}</span>
                  <span className="muted small mono">成交 {fmtAmount(i.amount)}</span>
                  {clock.text === '—'
                    ? <span className="muted small">无行情时点</span>
                    : <span className="muted small mono" title={clock.title}>行情时点 {clock.text}</span>}
                </button>
                {cardGaps.some(isUnitGap) && (
                  <details className="muted small ic-unit-fold">
                    <summary>单位核实中</summary>
                    <span>原包成交额已存，待完成交易所公开量纲比对后放行</span>
                  </details>
                )}
                {sourceGaps.length > 0 && (
                  <span className="muted small ic-gap">行情来源缺口：{sourceGaps.join('；')}</span>
                )}
              </div>
            );
          })}
        </div>
      ) : <div className="panel muted small hz-empty" data-testid="index-strip-empty">当前没有指数名单</div>}
      <div className={selected ? 'mk-grid' : 'mk-summary-layout'}>
        {selected && (
          <div>
            <div className="chart-caption"><b>{selected.name}</b> <span className="mono muted">{selected.security_code}</span></div>
            <PriceChartPanel key={selected.security_code} code={selected.security_code} initial="d" adjust="none" height={330} testId="index-chart" />
          </div>
        )}
        <div className="mk-side">
          <BreadthPanel m={m} />
          <IntradayObservationPanel m={m} />
          <RegimePanel m={m} />
        </div>
      </div>
      <SectorPanel />
    </div>
  );
}

function countText(value: number | null | undefined): string {
  return value == null ? '—' : String(value);
}

function IntradayObservationPanel({ m }: { m: MarketOverview }) {
  const observation = m.intraday_observation;
  if (!observation) return null;
  const basis = m.basis;
  if (basis?.mode === 'intraday' && basis.scope === observation.scope && basis.eligible === observation.eligible) return null;
  const breadth = observation.breadth;
  const title = '当日全市场批量报价';
  return (
    <section className="panel side-panel" data-testid="market-intraday-observation" aria-label={title}>
      <div className="panel-head"><span className="panel-title">{title}</span></div>
      <div className="muted small">
        {observation.scope} · 行情时点 <time dateTime={observation.data_as_of}>{fmtTime(observation.data_as_of)}</time>
      </div>
      <div>
        已观察 {observation.observed} / {observation.eligible} 家 · 成交 {observation.trading} · 停牌 {countText(observation.suspended)}
      </div>
      <div>上涨 {countText(breadth?.up)} · 平盘 {countText(breadth?.flat)} · 下跌 {countText(breadth?.down)}</div>
      <div>涨停 {countText(breadth?.limit_up)} · 跌停 {countText(breadth?.limit_down)}</div>
    </section>
  );
}

function breadthSampleCount(breadth: MarketOverview['breadth']): number | null {
  if (!breadth) return null;
  let total = 0;
  for (const count of [breadth.up, breadth.flat, breadth.down]) {
    if (count == null || !Number.isSafeInteger(count) || count < 0) return null;
    total += count;
  }
  return Number.isSafeInteger(total) && total > 0 ? total : null;
}

function BreadthPanel({ m }: { m: MarketOverview }) {
  const b = m.breadth;
  const title = m.basis?.mode === 'close' && m.basis.source === 'mairui' ? '正式日线涨跌分布'
    : m.basis?.mode === 'intraday' ? '盘中涨跌分布' : '涨跌分布';
  const hasUpRatio = b?.up_ratio != null;
  const sampleCount = breadthSampleCount(b);
  const hasRatios = hasUpRatio
    && b.down_ratio !== null && b.down_ratio !== undefined
    && b.flat_ratio !== null && b.flat_ratio !== undefined;
  return (
    <section className="panel side-panel" data-testid="breadth-panel" aria-label={title}>
      <div className="panel-head"><span className="panel-title">{title}</span></div>
      {!b ? <div className="muted small hz-empty">涨跌家数暂不可用</div> : null}
      <div className="breadth">
        {b && hasRatios ? <div className="breadth-bar" aria-label={`上涨 ${countText(b.up)} 家，平盘 ${countText(b.flat)} 家，下跌 ${countText(b.down)} 家`}>
          <span className="seg up-bg" style={{ width: `${Number(b.up_ratio) * 100}%` }} />
          <span className="seg flat-bg" style={{ width: `${Number(b.flat_ratio) * 100}%` }} />
          <span className="seg down-bg" style={{ width: `${Number(b.down_ratio) * 100}%` }} />
        </div> : null}
        <div className="breadth-nums">
          <span className="up">上涨 <b className="mono">{countText(b?.up)}</b></span>
          <span className="muted">平盘 <b className="mono">{countText(b?.flat)}</b></span>
          <span className="down">下跌 <b className="mono">{countText(b?.down)}</b></span>
        </div>
        <div className="stat-grid two">
          <div><label>涨停</label><b className="mono up">{countText(b?.limit_up)}</b></div>
          <div><label>跌停</label><b className="mono down">{countText(b?.limit_down)}</b></div>
          <div><label>两市成交额</label><b className="mono">{fmtAmount(m.turnover_total)}</b></div>
          <div>
            <label>上涨占比</label>
            <b className="mono">{hasUpRatio ? `${fmtNum(Number(b.up_ratio) * 100, 1)}%` : '—'}</b>
            {hasUpRatio && <div className="muted small">{sampleCount === null ? '计算家数未知' : `按 ${sampleCount} 家计算`}</div>}
          </div>
        </div>
      </div>
    </section>
  );
}

function RegimePanel({ m }: { m: MarketOverview }) {
  const r = m.regime_position_range;
  const lo = r ? Number(r.min_pct) : null;
  const hi = r ? Number(r.max_pct) : null;
  const regimeGap = m.gaps.find((g) => g.key === 'market.regime');
  return (
    <section className="panel side-panel" data-testid="regime-panel">
      <div className="panel-head"><span className="panel-title">大盘状态</span></div>
      <div className="regime" style={{ paddingTop: 8 }}>
        <div>
          市场状态 <b>{m.regime ? (labelOf(REGIME, m.regime) ?? '未知') : '—'}</b>
          <span className="muted small">　{r ? `参考仓位区间 ${fmtNum(lo, 0)}–${fmtNum(hi, 0)}%` : '参考仓位区间暂不可用'}</span>
        </div>
        <div className="small" data-testid="market-regime-notices" style={{ marginTop: 6 }}>
          <Tag color="warning">参数未验证｜仅供展示</Tag>
          <Tag color="warning">宽度阈值 0.50 / 0.40（参数未验证）</Tag>
          <Tag>工程覆盖保护门槛（95%，参数未验证）</Tag>
        </div>
        {regimeGap ? (
          <div className="muted small" data-testid="market-regime-gap" style={{ marginTop: 4 }}>
            缺口：{regimeGap.message}
          </div>
        ) : null}
        {r ? (
          <div className="regime-bar" title="参考仓位区间（规则信号，非操作指令）">
            <div className="band" style={{ left: `${lo}%`, width: `${hi! - lo!}%` }} />
          </div>
        ) : null}
        <div className="muted small" style={{ marginTop: 6 }}>由大盘规则计算的状态与参考区间，仅供对照自身仓位；不构成操作指令。</div>
      </div>
    </section>
  );
}

/** 契约 v0.2.7 §7.3 /market/sector-flows：行业/概念涨跌与板块资金（盘后数据，不轮询） */
function SectorPanel() {
  const [kind, setKind] = useState<SectorKind>('industry');
  const q = useSectorFlows(kind);
  const receipt = q.data?.kind === kind ? q.data : undefined;
  const kindLabel = kind === 'industry' ? '行业' : '概念';
  const emptyText = kind === 'concept' ? '暂无概念资金' : '暂无板块资金';
  const items = receipt?.items ?? [];
  const usesNetInflow = items.some((x) => x.net_inflow !== undefined) && items.every((x) => x.main_net === null);
  const flowField: 'net_inflow' | 'main_net' = usesNetInflow ? 'net_inflow' : 'main_net';
  const hasReceiptTime = items.some((x) => Boolean(x.received_at));
  const maxAbs = Math.max(1, ...items.map((x) => Math.abs(Number(x[flowField] ?? 0))));
  const cols: ColumnsType<SectorFlow> = [
    { title: '#', key: 'rank', width: 40, render: (_v, _r, i) => <span className="mono muted">{i + 1}</span> },
    {
      title: kindLabel, dataIndex: 'name', width: 170,
      render: (name: string, r) => (kind === 'concept'
        ? <>{name} <span className="muted small mono">{r.sector_code}</span></>
        : name),
    },
    { title: '涨跌幅', dataIndex: 'change_pct', width: 90, align: 'right', render: (v: string | null) => <span className={`mono ${pctClass(v)}`}>{v === null ? '—' : `${signed(v)}%`}</span> },
    {
      title: usesNetInflow ? '净流入' : '主力净流入', dataIndex: flowField, render: (v: string | null | undefined) => {
        if (v === null || v === undefined) return <span className="muted">—</span>;
        const n = Number(v);
        return (
          <span className="flow-cell">
            <span className={`mono ${pctClass(n)}`}>{(n > 0 ? '+' : '') + fmtAmount(n)}</span>
            <span className="flow-track"><span className={`flow-fill ${n >= 0 ? 'up-bg' : 'down-bg'}`} style={{ width: `${(Math.abs(n) / maxAbs) * 100}%` }} /></span>
          </span>
        );
      },
    },
    { title: '成交额', dataIndex: 'amount', width: 100, align: 'right', render: (v: string | null) => <span className="mono">{v === null ? '—' : fmtAmount(v)}</span> },
    { title: '涨 / 跌家数', key: 'ud', width: 110, align: 'right', render: (_v, r) => <span className="mono"><span className="up">{r.up_count ?? '—'}</span> / <span className="down">{r.down_count ?? '—'}</span></span> },
    {
      title: '领涨股', dataIndex: 'leader', width: 200, render: (l: SectorFlow['leader']) => (l ? (
        <Link to={`/stocks/${l.security_code}`} onClick={(e) => e.stopPropagation()}>
          {l.name} <span className={`mono small ${pctClass(l.change_pct)}`}>{l.change_pct === null ? '' : `${signed(l.change_pct)}%`}</span>
        </Link>
      ) : <span className="muted">—</span>),
    },
    ...(hasReceiptTime ? [{
      title: '实收 / 修订', key: 'received_at', width: 160,
      render: (_v: unknown, r: SectorFlow) => (r.received_at
        ? <span className="mono small">{r.is_revision ? '修订' : '实收'} {fmtTime(r.received_at)}</span>
        : <span className="muted">—</span>),
    }] : []),
  ];
  const sourceNote = receipt?.sources.length
    ? ` · 本人许可（${receipt.sources.map((s) => `${labelOf(PROVIDER, s.provider) ?? s.provider}${s.endpoint ? ` ${s.endpoint}` : ''}`).join('、')}）`
    : '';
  const queryNote = receipt?.query_as_of ? ` · 查询截至 ${fmtTime(receipt.query_as_of)}` : '';
  return (
    <section className="panel sector-panel" data-testid="sector-panel">
      <div className="panel-head">
        <span className="panel-title">板块资金</span>
        <Segmented size="small" value={kind} onChange={(v) => setKind(v as SectorKind)} options={[{ value: 'industry', label: '行业' }, { value: 'concept', label: '概念' }]} />
        <span className="muted small" data-testid="sector-meta">
          {usesNetInflow ? '按流入资金排序' : '按主力净流入排序'} · 盘后数据{receipt ? `（${receipt.trade_date ?? '交易日期暂不可用'}${receipt.taxonomy ? ` · ${(labelOf(INDUSTRY_TAXONOMY, receipt.taxonomy) ?? '未知')}` : ''}）` : ''}{sourceNote}{queryNote}
        </span>
        <span className="spacer" />
        {receipt ? <DataStatusTag status={receipt.data_status} asOf={receipt.data_as_of} gaps={receipt.gaps} /> : null}
      </div>
      {q.isError ? <ErrorBox error={q.error} /> : !receipt ? <Loading text={`正在加载${kindLabel}…`} /> : (
        <>
          <GapNote status={receipt.data_status} gaps={receipt.gaps} asOf={receipt.data_as_of} testId="sector-gap-note" />
          <Table className="dense-table static" size="small" rowKey="sector_code" pagination={false} columns={cols} dataSource={receipt.items}
            locale={{ emptyText: receipt.gaps.length ? `${emptyText}：${receipt.gaps.map((g) => (labelOf(GAP_REASON, g.reason) ?? '未知')).join('、')}` : emptyText }} />
        </>
      )}
    </section>
  );
}
