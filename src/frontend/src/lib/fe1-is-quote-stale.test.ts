import { describe, expect, it } from 'vitest';
import { isQuoteStale } from './quoteDisplay';

const now = '2026-11-02T10:31:00+08:00';
const morning = { now, session: 'morning', tradeDate: '2026-11-02' };

function quoteAt(ageMs: number) {
  return new Date(Date.parse(now) - ageMs).toISOString();
}

describe('FE-1 isQuoteStale 按生效阈值计龄', () => {
  it.each([
    { label: '60 秒阈值恰好到期仍为 fresh', threshold: 60, ageMs: 60_000, stale: false },
    { label: '60 秒阈值超过 1 毫秒为 stale', threshold: 60, ageMs: 60_001, stale: true },
    { label: '10 秒阈值恰好到期仍为 fresh', threshold: 10, ageMs: 10_000, stale: false },
    { label: '10 秒阈值超过 1 毫秒且小于 30 秒为 stale', threshold: 10, ageMs: 10_001, stale: true },
  ])('FE-1 $label', ({ threshold, ageMs, stale }) => {
    expect(isQuoteStale(quoteAt(ageMs), { ...morning, staleThresholdS: threshold })).toBe(stale);
  });

  it.each([10, 30])('FE-1 阈值未提供，%i 秒的有效报价为 stale', (ageS) => {
    expect(isQuoteStale(quoteAt(ageS * 1000), morning)).toBe(true);
  });

  it.each([10, 30])('FE-1 阈值为 null，%i 秒的有效报价为 stale', (ageS) => {
    // 主线公开类型尚未接纳 null，用原样的运行时值验证兼容行为。
    const options = { ...morning, staleThresholdS: null } as unknown as Parameters<typeof isQuoteStale>[1];
    expect(isQuoteStale(quoteAt(ageS * 1000), options)).toBe(true);
  });

  // G-REVIEW-573 裁定 3：有效阈值须为 ≥1 的整数；其余与缺字段/null 同样按 stale，不回退、不夹取、不把字符串转成数字。
  it.each([
    { label: '0', threshold: 0 },
    { label: '-1', threshold: -1 },
    { label: '0.5', threshold: 0.5 },
    { label: '1.5（非整数）', threshold: 1.5 },
    { label: 'NaN', threshold: Number.NaN },
    { label: 'Infinity', threshold: Number.POSITIVE_INFINITY },
    { label: '字符串 "30"', threshold: '30' },
  ])('裁定3：阈值为 $label 时，1 秒的有效报价按缺字段处理为 stale', ({ threshold }) => {
    const options = { ...morning, staleThresholdS: threshold } as unknown as Parameters<typeof isQuoteStale>[1];
    expect(isQuoteStale(quoteAt(1000), options)).toBe(true);
  });

  it('裁定3：阈值 1 是有效下限，恰好 1 秒仍为 fresh', () => {
    expect(isQuoteStale(quoteAt(1000), { ...morning, staleThresholdS: 1 })).toBe(false);
  });

  it('裁定3：阈值 1 超过 1 毫秒为 stale', () => {
    expect(isQuoteStale(quoteAt(1001), { ...morning, staleThresholdS: 1 })).toBe(true);
  });

});
