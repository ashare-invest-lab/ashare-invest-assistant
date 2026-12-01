import { describe, expect, it } from 'vitest';
import { fmtTime } from './format';
import { quoteClockText } from './quoteDisplay';

describe('时钟显示行为对照（fmtTime + quoteDisplay）', () => {
  it.each([
    ['2026-11-02T15:00+08:00', '2026-11-02 15:00', '15:00'],
    ['2026-11-02T07:00Z', '2026-11-02 15:00', '15:00'],
    ['2026-11-02T10:31:05+08:00', '2026-11-02 10:31:05', '10:31:05'],
    ['2026-11-02T16:00+08:00', '2026-11-02 16:00', '16:00'],
    ['2026-11-02T16:00:00.000500Z', '2026-11-03 00:00', '00:00'],
    ['2026-11-02T16:00Z', '2026-11-03 00:00', '00:00'],
    ['2026-11-03T00:00:00.000500+08:00', '2026-11-03 00:00', '00:00'],
    ['2026-11-03T00:00+08:00', '2026-11-03 00:00', '00:00'],
    ['2026-11-02T16:00:05.123456Z', '2026-11-03 00:00:05', '00:00:05'],
  ])('%s 的完整 title 和可见正文逐字符合预期', (input, expectedTitle, expectedText) => {
    const title = fmtTime(input);
    expect(title).toBe(expectedTitle);
    expect(quoteClockText(title)).toBe(expectedText);
  });

  it.each([
    'abc', '2026-11-02', '—', '99:99', '2026-11-02 24:00',
    '2026-11-02 10:60', '2026-11-02 10:31:60', 'prefix 2026-11-02 10:31',
  ])('非法值 %s 的正文为占位，title 保留 fmtTime 原值', (input) => {
    const title = fmtTime(input);
    expect(title).toBe(input);
    expect(quoteClockText(title)).toBe('—');
  });

  it.each([
    [null, '', '—'],
    [undefined, '', '—'],
    ['', '', '—'],
    [123, '—', '—'],
  ])('空值/非字符串 %s 的 title 与正文符合调用约定', (input, expectedTitle, expectedText) => {
    const title = fmtTime(input);
    expect(title).toBe(expectedTitle);
    expect(quoteClockText(title)).toBe(expectedText);
  });
});
