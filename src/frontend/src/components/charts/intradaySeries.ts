import { LineStyle, type LineData, type UTCTimestamp, type WhitespaceData } from 'lightweight-charts';
import type { Bar } from '../../api/types';
import { bjToChartTime } from '../../lib/format';
import { droppedBars } from '../../lib/market';

type LinePoint = LineData<UTCTimestamp>;
type GridPoint = LinePoint | WhitespaceData<UTCTimestamp>;

// Lightweight Charts omits whitespace points from line rendering, so each run needs its own series.
function lineRuns(points: GridPoint[]): LinePoint[][] {
  const runs: LinePoint[][] = [];
  let run: LinePoint[] | undefined;
  for (const point of points) {
    if (!('value' in point)) {
      run = undefined;
      continue;
    }
    if (!run) {
      run = [];
      runs.push(run);
    }
    run.push(point);
  }
  return runs;
}

export function buildIntradaySeries(bars: Bar[], preClose: string | null, allMinutes: string[]) {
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
    price.push({ time, value: close });
    average.push(bar.avg_price === null ? { time } : { time, value: +bar.avg_price });
    const reference = lastClose;
    lastClose = close;
    lastBar = bar;
    if (bar.volume === null || bar.amount === null) return { time };
    const color = reference === null ? 'rgba(139,148,158,0.55)'
      : close >= reference ? 'rgba(245,56,74,0.55)' : 'rgba(31,179,107,0.55)';
    return { time, value: +bar.volume, color };
  });

  const priceSegments = lineRuns(price).map((points): { lineStyle: LineStyle; points: LinePoint[] } => ({ lineStyle: LineStyle.Solid, points }));
  const tail = priceSegments.at(-1);
  if (tail && lastBar?.is_final === false) {
    const points = tail.points;
    priceSegments.pop();
    if (points.length > 1) priceSegments.push({ lineStyle: LineStyle.Solid, points: points.slice(0, -1) });
    priceSegments.push({ lineStyle: LineStyle.Dashed, points: points.slice(-2) });
  }

  return { times, dropped: droppedBars(bars, allMinutes), previousClose, price, priceSegments, average, averageSegments: lineRuns(average), volume };
}
