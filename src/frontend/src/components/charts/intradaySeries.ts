import { LineStyle, type LineData, type UTCTimestamp, type WhitespaceData } from 'lightweight-charts';
import type { Bar } from '../../api/types';
import { bjToChartTime } from '../../lib/format';
import { droppedBars } from '../../lib/market';
import { isIntradayUnitPending, type IntradayUnitStatus } from './intradayUnitStatus';

type LinePoint = LineData<UTCTimestamp>;
type GridPoint = LinePoint | WhitespaceData<UTCTimestamp>;

// Lightweight Charts bridges whitespace; split the line at missing minutes and across trading days.
function lineRuns(points: GridPoint[], allMinutes: string[]): LinePoint[][] {
  const runs: LinePoint[][] = [];
  let run: LinePoint[] | undefined;
  let runDate: string | undefined;
  for (const [index, point] of points.entries()) {
    if (!('value' in point)) {
      run = undefined;
      continue;
    }
    const date = allMinutes[index].slice(0, 10);
    if (!run || date !== runDate) {
      run = [];
      runs.push(run);
      runDate = date;
    }
    run.push(point);
  }
  return runs;
}

export function buildIntradaySeries(bars: Bar[], preClose: string | null, allMinutes: string[], unitStatus: IntradayUnitStatus) {
  const times = allMinutes.map((t) => bjToChartTime(t) as UTCTimestamp);
  const byTime = new Map(bars.map((bar) => [bjToChartTime(bar.t), bar]));
  const previousClose = preClose === null ? null : +preClose;
  let lastClose = previousClose;
  let lastBar: Bar | undefined;
  const price: GridPoint[] = [];
  const average: GridPoint[] = [];
  const volume = times.map((time) => {
    const bar = byTime.get(time);
    if (!bar) {
      price.push({ time });
      average.push({ time });
      return { time };
    }

    const close = +bar.close;
    const unitPending = isIntradayUnitPending(unitStatus, bar.t);
    price.push({ time, value: close });
    average.push(unitPending || bar.avg_price === null ? { time } : { time, value: +bar.avg_price });
    const reference = lastClose;
    lastClose = close;
    lastBar = bar;
    if (unitPending || bar.volume === null) return { time };
    const value = +bar.volume;
    if (bar.amount === null && value !== 0) return { time };
    const color = reference === null ? 'rgba(139,148,158,0.55)'
      : close >= reference ? 'rgba(245,56,74,0.55)' : 'rgba(31,179,107,0.55)';
    return { time, value, color };
  });

  const priceSegments = lineRuns(price, allMinutes).map((points): { lineStyle: LineStyle; points: LinePoint[] } => ({ lineStyle: LineStyle.Solid, points }));
  const tail = priceSegments.at(-1);
  if (tail && lastBar?.is_final === false) {
    const points = tail.points;
    priceSegments.pop();
    if (points.length > 1) priceSegments.push({ lineStyle: LineStyle.Solid, points: points.slice(0, -1) });
    priceSegments.push({ lineStyle: LineStyle.Dashed, points: points.slice(-2) });
  }

  return { times, dropped: droppedBars(bars, allMinutes), previousClose, price, priceSegments, average, averageSegments: lineRuns(average, allMinutes), volume };
}
