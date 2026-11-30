import { fmtTime } from '../lib/format';
import { render, screen } from '@testing-library/react';
import { DataStatusTag, GapNote } from './common';

it('DataStatusTag 和 GapNote 共用秒级时间展示，不泄露微秒', () => {
  const asOf = '2026-11-13 15:06:59.586199';
  render(<>
    <DataStatusTag status="stale" asOf={asOf} gaps={[]} />
    <GapNote status="stale" asOf={asOf} gaps={[]} />
  </>);
  expect(screen.getByTestId('data-status-tag')).toHaveAccessibleDescription('数据时间 2026-11-13 15:06:59');
  expect(screen.getByTestId('gap-note')).toHaveTextContent('数据已过期（截至 2026-11-13 15:06:59）');
  expect(document.body).not.toHaveTextContent('.586199');
});

it.each([
  ['数字 17', 17],
  ['空字符串', ''],
  ['纯空白字符串', '  '],
  ['非时间字符串 abc', 'abc'],
  ['非法日期串', '2026-13-45T99:99'],
])('截至时间为%s时，徽标与横幅显示兜底文案且不抛错', (_, asOf) => {
  expect(() => render(<>
    <DataStatusTag status="stale" asOf={asOf} gaps={[]} />
    <GapNote status="stale" asOf={asOf} gaps={[]} />
  </>)).not.toThrow();
  expect(screen.getByTestId('data-status-tag')).toHaveAccessibleDescription('数据时间未知');
  expect(screen.getByTestId('gap-note')).toHaveTextContent('数据已过期（截至时间未知）');
});

it.each([
  ['undefined', undefined],
  ['null', null],
])('截至时间为%s时不加时间说明，横幅只写已过期', (_, asOf) => {
  expect(() => render(<>
    <DataStatusTag status="stale" asOf={asOf} gaps={[]} />
    <GapNote status="stale" asOf={asOf} gaps={[]} />
  </>)).not.toThrow();
  expect(screen.queryByTestId('data-status-tag')).toBeNull();
  expect(screen.getByTestId('gap-note')).toHaveTextContent('数据已过期');
  expect(document.body).not.toHaveTextContent('截至');
});

it.each([
  ['数字 17', 17, '—'],
  ['布尔 true', true, '—'],
  ['对象', {}, '—'],
  ['null', null, ''],
])('fmtTime 遇到%s不抛错', (_, value, expected) => {
  expect(() => fmtTime(value)).not.toThrow();
  expect(fmtTime(value)).toBe(expected);
});

it('合法的 +08:00 和 Z 截至时间保持北京时间显示', () => {
  render(<>
    <DataStatusTag status="stale" asOf="2026-11-13T15:06:59+08:00" gaps={[]} />
    <GapNote status="stale" asOf="2026-11-13T07:06:59Z" gaps={[]} />
  </>);
  expect(screen.getByTestId('data-status-tag')).toHaveAccessibleDescription('数据时间 2026-11-13 15:06:59');
  expect(screen.getByTestId('gap-note')).toHaveTextContent('数据已过期（截至 2026-11-13 15:06:59）');
});
