import { labelOf } from '../../lib/explanations';
import { useMemo, useState } from 'react';
import { Segmented } from 'antd';
import type { BarFreq } from '../../api/enums';
import { useBarsOf, useBarsWindow } from '../../api/marketQueries';
import { DataStatusTag, ErrorBox, GapNote, Loading } from '../../components/common';
import { IntradayChart } from '../../components/charts/IntradayChart';
import { IntradayChartCaption } from '../../components/charts/IntradayChartCaption';
import { getIntradayUnitStatus } from '../../components/charts/intradayUnitStatus';
import { min1EmptyText } from '../../components/charts/min1EmptyText';
import { KlineChart } from '../../components/charts/KlineChart';
import { KlineWindowInfo } from '../../components/charts/KlineWindowInfo';
import type { ChartMarker } from '../../components/charts/chartBase';
import { GAP_REASON } from '../../i18n/labels';
import { intradayMinutes } from '../../lib/market';

const NO_MARKERS: ChartMarker[] = [];
/** 分时一次取全天；日 K / 周 K 是窗口大小（T-F21：向左拖到边缘再按 before 取更早一页） */
const LIMIT: Record<BarFreq, number> = { '1m': 240, d: 250, w: 120 };
const VIEW_TEXT: Record<BarFreq, string> = { '1m': '分时', d: '日K', w: '周K' };
type KlFreq = Exclude<BarFreq, '1m'>;
/** 空态文案按周期区分（评审 T-F22a m11） */
const EMPTY_TEXT: Record<KlFreq, string> = { d: '无日 K 数据', w: '无周 K 数据' };

/** 深色分时 / 日 K / 周 K（契约 §7.3 /securities/{code}/bars）；个股与指数共用 */
export function PriceChartPanel({ code, initial = 'd', height = 400, testId }: { code: string; initial?: BarFreq; height?: number; testId?: string }) {
  const [freq, setFreq] = useState<BarFreq>(initial);
  // K 线 hook 记住最近一个日/周周期：切到分时时 K 线的 key 不变（缓存仍在，只是不请求）
  const [klFreq, setKlFreq] = useState<KlFreq>(initial === 'w' ? 'w' : 'd');
  if (freq !== '1m' && freq !== klFreq) setKlFreq(freq);
  const minute = useBarsOf(code, '1m', LIMIT['1m'], { enabled: freq === '1m' });
  // T-F21 窗口加载；评审 m17：切换日/周时保留上一个周期的图，新数据到达再替换
  const kl = useBarsWindow(code, klFreq, (labelOf(LIMIT, klFreq) ?? LIMIT.d), { keepPrevious: true, enabled: freq !== '1m' });

  const curReady = freq === '1m' ? !!minute.data : !!kl.data && !kl.isPlaceholderData;
  const curRes = freq === '1m' ? minute.data : kl.first;
  const curError = freq === '1m' ? (minute.isError && !minute.data ? minute.error : null) : kl.isError && !kl.isFetchNextPageError ? kl.error : null;
  // 新周期数据到达前，图仍按上一个周期绘制（不闪“加载中”）
  const [shownFreq, setShownFreq] = useState<BarFreq>(freq);
  if (curReady && shownFreq !== freq) setShownFreq(freq);
  const minuteBars = shownFreq === '1m' ? minute.data : undefined;
  const shownRes = shownFreq === '1m' ? minuteBars : kl.first;
  // A-12/F-14：data_as_of 可为 null（无数据时点），取不到就不认交易日，不能直接 slice
  const minutes = useMemo(() => intradayMinutes(minuteBars?.items, minuteBars?.data_as_of?.slice(0, 10)), [minuteBars]);
  const unitStatus = useMemo(() => getIntradayUnitStatus(minuteBars), [minuteBars]);
  // 评审 M2：空图时说明原因（gaps 的原因码 + message）
  const gapReasons = shownRes?.gaps.map((g) => (labelOf(GAP_REASON, g.reason) ?? '未知')).join('、');
  const empty = shownFreq === '1m' ? (
    <span>
      <span>{min1EmptyText(shownRes?.gaps[0])}</span>
      {gapReasons ? <><br /><small>{gapReasons}</small></> : null}
    </span>
  ) : (
    <span>{(labelOf(EMPTY_TEXT, shownFreq) ?? '未知')}{gapReasons ? `：${gapReasons}` : ''}</span>
  );
  const showWindow = shownFreq !== '1m' && freq !== '1m' && curReady;
  return (
    <section className="panel price-chart" data-testid={testId ?? 'price-chart'}>
      <div className="panel-head">
        <Segmented
          size="small"
          value={freq}
          onChange={(v) => setFreq(v as BarFreq)}
          options={(['1m', 'd', 'w'] as BarFreq[]).map((f) => ({ value: f, label: (labelOf(VIEW_TEXT, f) ?? '未知') }))}
          aria-label="图表周期"
        />
        <span className="legend">
          {freq === '1m' ? (
            <>不复权 · 白线 价格<i style={{ background: '#e3b341' }} />均价 · 虚线 昨收</>
          ) : (
            <><span data-testid="chart-adjust-label">{shownRes?.adjust === 'none' ? '不复权（前复权数据不可用，已回落）' : '前复权'}</span><i style={{ background: '#e3b341' }} />MA5<i style={{ background: '#58a6ff' }} />MA20<i style={{ background: '#bc8cff' }} />MA60</>
          )}
        </span>
        <span className="spacer" />
        {showWindow ? <KlineWindowInfo q={kl} unit={freq === 'w' ? '周' : '日'} /> : null}
        {/* 契约 v0.2.6 Bar：周线取该周最后交易日（评审 m11） */}
        {freq === 'w' ? <span className="muted small">周线日期取该周最后交易日</span> : null}
        {curRes && curReady ? <DataStatusTag status={curRes.data_status} asOf={curRes.data_as_of} gaps={curRes.gaps} /> : null}
      </div>
      {curRes && curReady ? <GapNote status={curRes.data_status} gaps={curRes.gaps} asOf={curRes.data_as_of} testId="chart-gap-note" /> : null}
      {!curError && minuteBars && minuteBars.data_status !== 'pending'
        ? <IntradayChartCaption bars={minuteBars.items} unitStatus={unitStatus} /> : null}
      <div className="chart-wrap" style={{ height, margin: 6 }} aria-busy={(!curReady && !!shownRes) || undefined}>
        {curError ? (
          <ErrorBox error={curError} />
        ) : !shownRes ? (
          <Loading />
        ) : shownRes.data_status === 'pending' ? (
          <div className="chart-empty">数据准备中，请稍后刷新</div>
        ) : shownFreq === '1m' ? (
          <IntradayChart bars={shownRes.items} preClose={shownRes.pre_close} allMinutes={minutes} unitStatus={unitStatus} markers={NO_MARKERS} empty={empty} />
        ) : (
          <KlineChart bars={kl.bars} markers={NO_MARKERS} empty={empty} viewKey={`${code}:${shownFreq}${shownRes?.adjust === 'none' ? ':none' : ''}`} onReachStart={kl.loadOlderAuto} />
        )}
      </div>
    </section>
  );
}
