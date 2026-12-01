import { describe, expect, it } from 'vitest';
import { quoteCloseTag } from './quoteDisplay';

const close = '2026-11-02T15:00:00+08:00';
const earlierAdvice = '2026-11-02T14:45:00+08:00';
const closeTag = '收盘价·11-02';

const afterClose = {
  now: '2026-11-02T15:02:00+08:00',
  session: 'closed',
  tradeDate: '2026-11-02',
  staleThresholdS: 45,
};

describe('FE-2 quoteCloseTag 收盘标签', () => {
  it('行情 t 为北京时间 15:00，服务端 stale 且缺少行级 data_as_of 时显示标签', () => {
    expect(quoteCloseTag('stale', close, undefined, afterClose)).toBe(closeTag);
  });

  it.each([
    ['带秒的 +08:00', close],
    ['等价的 UTC', '2026-11-02T07:00:00Z'],
    ['省略秒的 +08:00', '2026-11-02T15:00+08:00'],
  ])('行情 t 用「%s」表示同一收盘瞬间，服务端 stale 且行级 data_as_of 因建议偏早时显示标签', (_format, t) => {
    expect(quoteCloseTag('stale', t, earlierAdvice, afterClose)).toBe(closeTag);
  });

  it('次日观察时 fresh 行情按时段和阈值已过期，较早建议时点下仍显示行情日标签', () => {
    const nextTradingDay = {
      ...afterClose,
      now: '2026-11-03T15:02:00+08:00',
      tradeDate: '2026-11-03',
    };

    expect(quoteCloseTag('fresh', close, earlierAdvice, nextTradingDay)).toBe(closeTag);
  });

  it.each([
    '2026-11-02T14:59+08:00',
    '2026-11-02T14:59:59+08:00',
    '2026-11-02T15:00:00.000001+08:00',
    '2026-11-02T15:00:01+08:00',
    '2026-11-02',
    'invalid-quote-time',
  ])('行情 t 为 %s 时，即使服务端 stale 也不显示收盘标签', (t) => {
    expect(quoteCloseTag('stale', t, afterClose.now, afterClose)).toBeNull();
  });

  it('行情 t 为北京时间 15:00，fresh 且未超过阈值时不显示收盘标签', () => {
    const withinThreshold = { ...afterClose, now: '2026-11-02T15:00:20+08:00' };

    expect(quoteCloseTag('fresh', close, close, withinThreshold)).toBeNull();
  });
});
