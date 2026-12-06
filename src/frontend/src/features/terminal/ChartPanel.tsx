import { labelOf } from '../../lib/explanations';
import { additionalSignalInstances } from '../../lib/signalEvents';
import { useMemo } from 'react';
import type { Time } from 'lightweight-charts';
import { useCandidateSignals, useSecuritySignals, useTerminalMin1Bars } from '../../api/queries';
import { useBarsWindow } from '../../api/marketQueries';
import { chartStops, markerSignals } from './chartStops';
import { securityTypeOf, type Gap, type Suggestion, type TerminalRow } from '../../api/types';
import { DataStatusTag } from '../../components/common';
import { QuoteStreamFallback } from '../../components/QuoteStreamFallback';
import { KlineChart } from '../../components/charts/KlineChart';
import { KlineWindowInfo } from '../../components/charts/KlineWindowInfo';
import { IntradayChart } from '../../components/charts/IntradayChart';
import type { ChartMarker } from '../../components/charts/chartBase';
import { SIGNAL_KIND } from '../../i18n/labels';
import { bjToChartTime, fmtAmount, fmtClock, fmtPrice, pctClass, signed } from '../../lib/format';
import { parseInstant } from '../../lib/instant';
import { dayMinutes } from '../../lib/market';
import { quoteClockText } from '../../lib/quoteDisplay';
import { AFTER_HOURS_QUOTE, DAILY_CLOSE_PENDING, terminalQuoteDisplay } from './terminalQuoteDisplay';

const beijingDate = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
});

function min1EmptyText(gap?: Gap): string {
  switch (gap?.reason) {
    case 'not_yet_published': return '未开盘';
    case 'suspended': return '停牌';
    case 'data_licence_unavailable': return '无授权';
    case 'upstream_error': return '采集异常';
    case 'no_source': return gap.message.includes('非交易日') ? '非交易日' : '未采集';
    default: return '未采集';
  }
}

export function ChartPanel({ row, suggestion, tradeDate: serverTradeDate = null, serverTime, session, staleThresholdS }: {
  row: TerminalRow | undefined;
  suggestion: Suggestion | undefined;
  tradeDate?: string | null;
  serverTime?: string;
  session?: string;
  staleThresholdS?: number | null;
}) {
  const code = row?.security_code;
  // T-F21：日 K 按窗口加载（先 120 根，向左拖到边缘再按 before 取更早一页）
  const daily = useBarsWindow(code, 'd', 120);
  const minute = useTerminalMin1Bars(code, session, serverTradeDate);
  const minuteBars = minute.data;
  const cs = useCandidateSignals(code);

  const klineMarkers = useMemo<ChartMarker[]>(
    () => markerSignals(cs.data?.items ?? []).flatMap(c => {
      const at = parseInstant(c.created_at);
      return at ? [{ time: beijingDate.format(at.milliseconds) as Time, action: c.proposed_action, label: c.strategy_name.slice(0, 2) }] : [];
    }),
    [cs.data],
  );
  // 默认窗口在开盘前可返回上一交易日。时间轴和盘中标记均跟随分钟线交易日。
  const tradeDate = minuteBars?.items[0]?.t.slice(0, 10) ?? serverTradeDate;
  const events = useSecuritySignals(code, tradeDate);
  const minutes = useMemo(() => (tradeDate ? dayMinutes(tradeDate) : []), [tradeDate]);
  const intradayMarkers = useMemo<ChartMarker[]>(
    () =>
      (events.data?.items ?? [])
        .filter((e) => e.security_code === code && !!tradeDate && e.at.startsWith(tradeDate))
        .map((e) => ({ time: (Math.ceil(bjToChartTime(e.at) / 60) * 60) as Time, action: null, label: [(labelOf(SIGNAL_KIND, e.kind) ?? '未知'), additionalSignalInstances(e)].filter(Boolean).join(' · ') })),
    [events.data, code, tradeDate],
  );
  const stops = chartStops(suggestion);

  if (!row) return <div className="loading-box">请选择左侧的一只证券</div>;
  const q = row.quote;
  const pre = minuteBars?.pre_close ?? null;
  const minuteGap = minuteBars?.gaps[0];
  const asOf = minuteBars?.data_as_of ? fmtClock(minuteBars.data_as_of) : null;
  const changePct = minuteBars?.items.length && pre === null ? null : q?.change_pct;
  const { asOf: quoteAsOf, status, pendingClose, closeTag, formalLabel, chartTime } = terminalQuoteDisplay(row, {
    now: serverTime, session, tradeDate: serverTradeDate ?? undefined, staleThresholdS,
  });
  return (
    <>
      <div className="quote-head" data-testid="quote-head">
        <span className="q-name">{row.name}</span>
        <span className="mono muted">{row.security_code}</span>
        <QuoteStreamFallback path="/terminal" />
        {q ? (
          <>
            <span className={`q-price mono ${pctClass(q.change_pct)}`}>{fmtPrice(q.price, securityTypeOf(row))}</span>
            {closeTag ? <span data-testid="quote-stale-tag" className="muted small">{closeTag}</span> : null}
            <span className={`mono ${pctClass(changePct)}`}>
              {changePct != null ? `(${signed(changePct)}%)` : '—'}
            </span>
            <span className="muted small mono">成交额 {fmtAmount(q.amount)}</span>
            {chartTime ? <span className="muted small mono" title={chartTime}>{quoteClockText(chartTime)}</span> : null}
            {pendingClose || formalLabel ? <span className="muted small">{pendingClose ? DAILY_CLOSE_PENDING : formalLabel}</span> : null}
          </>
        ) : <span className="muted">无实时行情</span>}
        {pendingClose ? <span className="muted small">{AFTER_HOURS_QUOTE}</span> : <DataStatusTag status={status} asOf={quoteAsOf} />}
      </div>
      <div className="chart-title">
        日 K（{daily.first?.adjust === 'none' ? '不复权，前复权数据不可用已回落' : '前复权'}）<span className="muted small">　▲/▼ = 候选信号标记（策略简称 + 动作）</span>
        <span className="muted small" data-testid="stop-legend">
          　{stops ? `虚线 = ${stops.legend} 的止损/止盈` : suggestion?.consensus.status === 'divergent' ? '各策略分歧：止损/止盈见右侧各策略，图上不画' : ''}
        </span>
        {daily.first ? <KlineWindowInfo q={daily} unit="日" /> : null}
        <span className="legend"><i style={{ background: '#e3b341' }} />MA5<i style={{ background: '#58a6ff' }} />MA20<i style={{ background: '#bc8cff' }} />MA60</span>
      </div>
      <div className="chart-wrap kline">
        {daily.first ? (
          <KlineChart bars={daily.bars} markers={klineMarkers} stopLoss={stops?.stopLoss} takeProfit={stops?.takeProfit} viewKey={`${code}${daily.first.adjust === 'none' ? ':none' : ''}`} onReachStart={daily.loadOlderAuto} />
        ) : <div className="chart-empty">{daily.isError ? '日 K 加载失败' : '加载中…'}</div>}
      </div>
      <div className="chart-title">
        分时（不复权 · 黄线 = 均价{pre !== null ? ' · 点线 = 昨收' : ''}）<span className="muted small">　● = 盘中规则事件</span>
        {minuteBars && (minuteBars.data_status === 'stale' || minuteBars.data_status === 'partial') ? (
          <span data-testid="min1-status" data-status={minuteBars.data_status}>　<DataStatusTag status={minuteBars.data_status} gaps={minuteBars.gaps} /></span>
        ) : null}
        {asOf ? <span className="muted small mono" data-testid="min1-as-of" title={`${asOf.title}（北京时间）`}>　{asOf.text}</span> : null}
      </div>
      <div className="chart-wrap intraday">
        {minute.isError ? (
          <div className="chart-empty" data-testid="min1-error">分时加载失败</div>
        ) : !minuteBars ? (
          <div className="chart-empty" data-testid="min1-loading">分时加载中…</div>
        ) : minuteBars.items.length === 0 ? (
          <div className="chart-empty" data-testid="min1-empty">
            <div>
              <div>{min1EmptyText(minuteGap)}</div>
              {minuteGap?.message ? <div className="muted small">{minuteGap.message}</div> : null}
            </div>
          </div>
        ) : (
          <IntradayChart bars={minuteBars.items} preClose={minuteBars.pre_close} allMinutes={minutes} markers={intradayMarkers} />
        )}
      </div>
      <div style={{ height: 6, flex: 'none' }} />
    </>
  );
}
