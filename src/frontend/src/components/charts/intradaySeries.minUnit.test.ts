import { bjToChartTime } from '../../lib/format';
import { dayMinutes } from '../../lib/market';
import type { Bar } from '../../api/types';
import { buildIntradaySeries } from './intradaySeries';

// A/B 常量与 tests/backend/unit/b05_routes/test_min_unit_e2e.py 一致。
const date = '2026-11-12';
const grid = dayMinutes(date);
const at = `${date}T09:31:00+08:00`;

function apiBar(overrides: Partial<Bar>): Bar {
  return {
    t: at, open: '10.0000', high: '10.0000', low: '10.0000', close: '10.0000',
    pre_close: null, volume: '100.0000', amount: '1000.0000', avg_price: '10.0000',
    is_final: false, ...overrides,
  };
}

function valueAt(
  points: ReturnType<typeof buildIntradaySeries>['average'],
  time: number,
): number | null {
  const point = points.find((p) => Number(p.time) === time);
  return point && 'value' in point && typeof point.value === 'number' ? point.value : null;
}

function deviationPct(close: number, avg: number): number {
  return ((close - avg) / avg) * 100;
}

it('A 100 股×10 元、额 1000 → 页面均价 10、偏离 0%', () => {
  const bar = apiBar({});
  const series = buildIntradaySeries([bar], null, grid);
  const time = bjToChartTime(bar.t);
  const avg = valueAt(series.average, time);
  expect(valueAt(series.volume, time)).toBe(100);
  expect(avg).toBe(10);
  expect(deviationPct(10, avg as number)).toBe(0);
});

it('B 10 手、额 12000、末价 12 → 页面均价 12、偏离 0%', () => {
  const bar = apiBar({ close: '12.0000', volume: '1000.0000', amount: '12000.0000', avg_price: '12.0000' });
  const series = buildIntradaySeries([bar], null, grid);
  const time = bjToChartTime(bar.t);
  const avg = valueAt(series.average, time);
  expect(valueAt(series.volume, time)).toBe(1000);
  expect(avg).toBe(12);
  expect(deviationPct(12, avg as number)).toBe(0);
});

it('页面只透传 API 的 avg_price：上游给 1200 时页面不会自行除回 12（定位用）', () => {
  const bar = apiBar({ close: '12.0000', volume: '10.0000', amount: '12000.0000', avg_price: '1200.0000' });
  const series = buildIntradaySeries([bar], null, grid);
  const avg = valueAt(series.average, bjToChartTime(bar.t));
  expect(avg).toBe(1200);
  expect(deviationPct(12, avg as number)).toBeCloseTo(-99, 4);
});
