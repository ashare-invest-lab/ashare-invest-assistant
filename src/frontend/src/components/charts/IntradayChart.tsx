import { useEffect, useMemo, useRef } from 'react';
import { HistogramSeries, LineSeries, LineStyle, createChart, createSeriesMarkers } from 'lightweight-charts';
import type { Bar } from '../../api/types';
import { baseOptions, toSeriesMarker, type ChartMarker } from './chartBase';
import { buildIntradaySeries } from './intradaySeries';
import type { IntradayUnitStatus } from './intradayUnitStatus';

/** 分时（1m，不复权）：价格线 + 均价线（avg_price）+ 昨收线 + 成交量；未来分钟留白到 15:00 */
export function IntradayChart({ bars, preClose, allMinutes, unitStatus, markers, empty }: {
  bars: Bar[]; preClose: string | null; allMinutes: string[]; unitStatus: IntradayUnitStatus; markers: ChartMarker[]; empty: React.ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const series = useMemo(() => buildIntradaySeries(bars, preClose, allMinutes, unitStatus), [bars, preClose, allMinutes, unitStatus]);
  const { dropped } = series;
  useEffect(() => {
    if (dropped > 0 && import.meta.env.DEV) console.warn(`[分时] ${dropped} 根 1m bar 不在交易日分钟网格上，未绘制`);
  }, [dropped]);
  useEffect(() => {
    const { times, previousClose, price, priceSegments, averageSegments, volume } = series;
    if (!ref.current || bars.length === 0 || times.length === 0) return;
    const chart = createChart(ref.current, {
      ...baseOptions,
      timeScale: { ...baseOptions.timeScale, timeVisible: true, secondsVisible: false },
      handleScroll: false,
      handleScale: false,
    });
    const lineOptions = { lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false } as const;
    // The full grid anchors the x-axis and event markers without drawing across missing minutes.
    const anchor = chart.addSeries(LineSeries, { ...lineOptions, color: '#e6edf3', lineVisible: false, lastValueVisible: true, crosshairMarkerVisible: true });
    anchor.setData(price);
    for (const { lineStyle, points } of priceSegments) {
      chart.addSeries(LineSeries, { ...lineOptions, color: '#e6edf3', lineStyle }).setData(points);
    }
    for (const points of averageSegments) {
      chart.addSeries(LineSeries, { ...lineOptions, color: '#e3b341' }).setData(points);
    }
    const vol = chart.addSeries(HistogramSeries, { priceScaleId: 'vol', lastValueVisible: false, priceLineVisible: false, priceFormat: { type: 'volume' } });
    chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.78, bottom: 0 } });
    anchor.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.26 } });
    vol.setData(volume);
    if (previousClose !== null) anchor.createPriceLine({ price: previousClose, color: '#6e7681', lineStyle: LineStyle.Dotted, lineWidth: 1, axisLabelVisible: true, title: '昨收' });
    const have = new Set<number>(times);
    createSeriesMarkers(anchor, markers.filter((m) => have.has(m.time as number)).map(toSeriesMarker).sort((a, b) => Number(a.time) - Number(b.time)));
    chart.timeScale().setVisibleLogicalRange({ from: 0, to: times.length - 1 });
    return () => chart.remove();
  }, [bars.length, series, markers]);
  if (bars.length === 0) return <div className="chart-empty" data-testid="chart-empty">{empty}</div>;
  return <div ref={ref} className="chart-box" data-testid="intraday" data-dropped={dropped || undefined} />;
}
