import { quoteCloseTag } from './quoteDisplay';

const close = '2026-11-02T15:00:00+08:00';
const beforeClose = '2026-11-02T14:59:59+08:00';

describe('quoteCloseTag', () => {
  it.each([undefined, null, '', 17, 'abc', beforeClose])('data_as_of=%j 时不显示收盘标签', (dataAsOf) => {
    expect(quoteCloseTag('stale', close, dataAsOf, { now: close })).toBeNull();
  });

  it('行情晚于指定的观察时点时不显示收盘标签', () => {
    expect(quoteCloseTag('stale', close, close, { now: beforeClose })).toBeNull();
  });

  it('未指定观察时点时用当前时钟校验未来行情', () => {
    vi.setSystemTime(new Date(beforeClose));
    expect(quoteCloseTag('stale', close, close)).toBeNull();
  });

  it('观察时点无法解析时不显示收盘标签', () => {
    expect(quoteCloseTag('stale', close, close, { now: 'abc' })).toBeNull();
  });

  it('状态不是 stale、行情时点无效或是盘中行情时不显示收盘标签', () => {
    expect(quoteCloseTag('fresh', close, close, { now: '2026-11-02T15:01:00+08:00' })).toBeNull();
    expect(quoteCloseTag('stale', 'abc', close, { now: close })).toBeNull();
    expect(quoteCloseTag('stale', beforeClose, close, { now: close })).toBeNull();
  });

  it('行情时点、数据时间和观察时点同为收盘时点时显示标签', () => {
    expect(quoteCloseTag('stale', close, close, { now: close })).toBe('收盘价·11-02');
  });

  it('仅含日期的 data_as_of 沿用 quoteTime 的解析结果', () => {
    const freshness = { now: '2026-11-03T12:00:00+08:00' };
    expect(quoteCloseTag('stale', close, '2026-11-03', freshness)).toBe('收盘价·11-02');
    expect(quoteCloseTag('stale', close, '2026-11-02', freshness)).toBeNull();
  });
});
