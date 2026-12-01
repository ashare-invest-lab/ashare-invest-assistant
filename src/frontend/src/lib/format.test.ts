import { afterAll, describe, expect, it } from 'vitest';
import { fmtClock, fmtPrice, fmtTime, quoteClockText } from './format';

const ORIGINAL_TZ = process.env.TZ;
const inputs = [
  '2026-11-10T02:31:00Z',
  '2026-11-10T10:31:00+08:00',
  '2026-11-10T10:31:05+08:00',
  '2026-11-09T19:31:00-07:00',
  '2026-11-10T02:31:00.000Z',
  'not-a-time',
  '2026-11-10',
];
const expected = [
  '2026-11-10 10:31',
  '2026-11-10 10:31',
  '2026-11-10 10:31:05',
  '2026-11-10 10:31',
  '2026-11-10 10:31',
  'not-a-time',
  '2026-11-10',
];

afterAll(() => {
  if (ORIGINAL_TZ === undefined) delete process.env.TZ;
  else process.env.TZ = ORIGINAL_TZ;
});

describe('fmtTime 北京时间显示', () => {
  it('t-f37 fmtTime Z 结尾换算北京时间', () => {
    process.env.TZ = 'America/Denver';
    expect(fmtTime('2026-11-10T02:31:00Z')).toBe('2026-11-10 10:31');
  });

  it('t-f37 fmtTime +08:00 输出不变', () => {
    expect(fmtTime('2026-11-10T10:31:00+08:00')).toBe('2026-11-10 10:31');
    expect(fmtTime('2026-11-10T10:31:05+08:00')).toBe('2026-11-10 10:31:05');
  });

  it('t-f37 fmtTime 其他偏移换算', () => {
    expect(fmtTime('2026-11-09T19:31:00-07:00')).toBe('2026-11-10 10:31');
    expect(fmtTime('2026-11-10T02:31:00.000Z')).toBe('2026-11-10 10:31');
  });

  it.each(['2026-11-02T15:00+08:00', '2026-11-02T07:00Z'])('不带秒的 %s 保留整点分钟', (input) => {
    const formatted = fmtTime(input);
    expect(formatted).toBe('2026-11-02 15:00');
    expect(quoteClockText(formatted)).toBe('15:00');
  });

  it('quoteClockText 对合法与非法行情时点格式化时分', () => {
    expect(quoteClockText('2026-11-02 10:31')).toBe('10:31');
    expect(quoteClockText('2026-11-02 10:31:05')).toBe('10:31:05');
    for (const formatted of ['', '—', 'abc', '2026-11-02', 'abcdefghijk10:31', '2026-11-02 24:00', '2026-11-02 10:60', '2026-11-02 10:31:60', '2026-11-02 10:31\n']) {
      expect(quoteClockText(formatted), JSON.stringify(formatted)).toBe('—');
    }
  });

  it('不带秒的本地时间及其他偏移保留整点分钟', () => {
    expect(fmtTime('2026-11-02T15:00')).toBe('2026-11-02 15:00');
    expect(fmtTime('2026-11-02T15:00+09:00')).toBe('2026-11-02 14:00');
  });

  it('t-f37 fmtTime 非法输入原样返回', () => {
    expect(() => fmtTime('not-a-time')).not.toThrow();
    expect(fmtTime('not-a-time')).toBe('not-a-time');
    expect(fmtTime('2026-11-10')).toBe('2026-11-10');
  });

  it('t-f37 fmtTime 与机器时区无关', () => {
    for (const tz of ['America/Denver', 'UTC', 'Asia/Shanghai']) {
      process.env.TZ = tz;
      expect(inputs.map(fmtTime)).toEqual(expected);
    }
  });
});

describe('fmtClock 完整时间和可见时钟', () => {
  it.each([
    ['2026-11-02T15:00:05+08:00', '2026-11-02 15:00:05', '15:00:05'],
    ['2026-11-02T15:00:00+08:00', '2026-11-02 15:00', '15:00'],
    ['2026-11-02T15:00+08:00', '2026-11-02 15:00', '15:00'],
    ['2026-11-02T07:00Z', '2026-11-02 15:00', '15:00'],
    ['not-a-time', 'not-a-time', '—'],
    [null, '', '—'],
    [123, '—', '—'],
  ])('保留 %s 的完整时间与可见文本', (input, title, text) => {
    expect(fmtClock(input)).toEqual({ title, text });
  });
});

describe('T-F47 秒级时间与价格位数', () => {
  it('整点时间剥去零秒及小数秒，保留非零秒', () => {
    expect(fmtTime('2026-11-02T15:00:00+08:00')).toBe('2026-11-02 15:00');
    expect(fmtTime('2026-11-02T15:00:05+08:00')).toBe('2026-11-02 15:00:05');
    expect(fmtTime('2026-11-02T15:00:00.5+08:00')).toBe('2026-11-02 15:00');
  });

  it('fmtTime 截去微秒', () => {
    expect(fmtTime('2026-11-13T15:06:59.586199+08:00')).toBe('2026-11-13 15:06:59');
    expect(fmtTime('2026-11-13 15:06:59.586199')).toBe('2026-11-13 15:06:59');
  });
  it('fmtPrice 2 到 3 位小数', () => {
    expect(fmtPrice('187.5800')).toBe('187.58');
    expect(fmtPrice('3.1230')).toBe('3.123');
    expect(fmtPrice(null)).toBe('—');
  });

  it('fmtPrice ETF 固定 3 位并补尾零，股票保持默认规则', () => {
    expect(fmtPrice('3.94', 'etf')).toBe('3.940');
    expect(fmtPrice('3.9480', 'etf')).toBe('3.948');
    expect(fmtPrice('187.5800', 'stock')).toBe('187.58');
    expect(fmtPrice('3.1230', 'stock')).toBe('3.123');
  });

  it.each([undefined, null, '', 'unknown', '__proto__', 'constructor'] as const)('fmtPrice 类型 %s 回退默认规则', (securityType) => {
    expect(fmtPrice('3.94', securityType)).toBe(fmtPrice('3.94'));
  });

  it('fmtPrice 空值和 NaN 仍显示占位', () => {
    expect(fmtPrice('', 'etf')).toBe('—');
    expect(fmtPrice(Number.NaN, 'etf')).toBe('—');
  });
});
