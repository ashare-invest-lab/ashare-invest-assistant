import { LineStyle } from 'lightweight-charts';
import type { Bar } from '../../api/types';
import { bjToChartTime } from '../../lib/format';
import { dayMinutes } from '../../lib/market';
import { buildIntradaySeries } from './intradaySeries';

const date = '2041-05-07';
const grid = dayMinutes(date);

function bar(clock: string, overrides: Partial<Bar> = {}): Bar {
  return {
    t: `${date}T${clock}:00+08:00`, open: '10.00', high: '10.02', low: '10.00', close: '10.02',
    pre_close: null, volume: '100', amount: '1002', avg_price: '10.02', is_final: true, ...overrides,
  };
}

it('F2 仅绘制分钟网格，午休压缩且未来留白至 15:00', () => {
  const bars = [bar('09:30'), bar('09:31'), bar('11:30'), bar('12:00'), bar('13:00'), bar('13:01')];
  const series = buildIntradaySeries(bars, '9.90', grid);
  expect(grid).toHaveLength(240);
  expect(grid.some((t) => t.includes('T12:'))).toBe(false);
  expect(grid.slice(119, 121).map((t) => t.slice(11, 16))).toEqual(['11:30', '13:01']);
  expect(series.dropped).toBe(3);
  expect(series.price.filter((point) => 'value' in point).map((point) => point.time))
    .toEqual([bars[1], bars[2], bars[5]].map(({ t }) => bjToChartTime(t)));
  expect(series.times).toHaveLength(240);
  expect(series.price[239]).toEqual({ time: bjToChartTime(`${date}T15:00:00+08:00`) });
});

it('F3 缺失分钟断开价格线，量和后续空均价留白', () => {
  const series = buildIntradaySeries([
    bar('09:31'), bar('09:33', { avg_price: null }), bar('09:34', { avg_price: null }),
  ], null, grid);
  const [first, gap, next, after] = series.times;
  expect(series.price[1]).toEqual({ time: gap });
  expect(series.volume[1]).toEqual({ time: gap });
  expect(series.average.slice(1, 4)).toEqual([{ time: gap }, { time: next }, { time: after }]);
  expect(series.priceSegments.map(({ points }) => points.map(({ time }) => time))).toEqual([[first], [next, after]]);
  expect(series.averageSegments.map((points) => points.map(({ time }) => time))).toEqual([[first]]);
});

it('F4 昨收为空时首柱中性色，后续按上一根收盘价着色', () => {
  const series = buildIntradaySeries([
    bar('09:31', { open: '99.00', pre_close: '1.00' }),
    bar('09:32', { open: '9.00', close: '10.01' }),
  ], null, grid);
  expect(series.previousClose).toBeNull();
  expect(series.volume[0]).toMatchObject({ value: 100, color: 'rgba(139,148,158,0.55)' });
  expect(series.volume[1]).toMatchObject({ value: 100, color: 'rgba(31,179,107,0.55)' });
});

it('F5 空量或空额留空，真实零量保留', () => {
  const series = buildIntradaySeries([
    bar('09:31', { volume: null, avg_price: null }),
    bar('09:32', { amount: null, avg_price: null }),
    bar('09:33', { volume: '0', amount: '0', avg_price: null }),
  ], null, grid);
  expect(series.volume.slice(0, 2)).toEqual(series.times.slice(0, 2).map((time) => ({ time })));
  expect(series.volume[2]).toMatchObject({ value: 0 });
  expect(series.price.slice(0, 3).every((point) => 'value' in point)).toBe(true);
});

it('F9 仅末根未完成线段为虚线，跨缺口不连接', () => {
  const first = bar('09:31');
  const second = bar('09:32');
  const unfinished = bar('09:33', { is_final: false });
  const segments = (bars: Bar[]) => buildIntradaySeries(bars, null, grid).priceSegments
    .map(({ lineStyle, points }) => ({ lineStyle, times: points.map(({ time }) => time) }));
  const [a, b, c] = [first, second, unfinished].map(({ t }) => bjToChartTime(t));

  expect(segments([first, second, unfinished])).toEqual([
    { lineStyle: LineStyle.Solid, times: [a, b] },
    { lineStyle: LineStyle.Dashed, times: [b, c] },
  ]);
  expect(segments([first, unfinished])).toEqual([
    { lineStyle: LineStyle.Solid, times: [a] },
    { lineStyle: LineStyle.Dashed, times: [c] },
  ]);
  expect(segments([unfinished])).toEqual([{ lineStyle: LineStyle.Dashed, times: [c] }]);
});
