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

  it('fresh 行未过期、行情时点无效或是盘中行情时不显示收盘标签', () => {
    expect(quoteCloseTag('fresh', close, close, { now: '2026-11-02T15:01:00+08:00' })).toBeNull();
    expect(quoteCloseTag('stale', 'abc', close, { now: close })).toBeNull();
    expect(quoteCloseTag('stale', beforeClose, close, { now: close })).toBeNull();
  });

  it('行情时点、数据时间和观察时点同为收盘时点时显示标签', () => {
    expect(quoteCloseTag('stale', close, close, { now: close })).toBe('收盘价·11-02');
    expect(quoteCloseTag('stale', '2026-11-02T15:00+08:00', '2026-11-02T07:00Z', { now: close })).toBe('收盘价·11-02');
  });

  it('服务端时钟判为过期的 fresh 行在收盘行情已可见时显示标签', () => {
    vi.setSystemTime(new Date(beforeClose));
    const freshness = { now: '2026-11-03T15:01:00+08:00', session: 'closed', tradeDate: '2026-11-03' };
    expect(quoteCloseTag('fresh', close, beforeClose, freshness)).toBeNull();
    expect(quoteCloseTag('fresh', close, close, freshness)).toBe('收盘价·11-02');
  });

  it('仅含日期的 t 或 data_as_of 不显示收盘标签', () => {
    const freshness = { now: '2026-11-03T12:00:00+08:00' };
    expect(quoteCloseTag('stale', '2026-11-02', close, freshness)).toBeNull();
    expect(quoteCloseTag('stale', close, '2026-11-02', freshness)).toBeNull();
    expect(quoteCloseTag('stale', close, '2026-11-03', freshness)).toBeNull();
  });

  it.each([
    { field: 't', t: '2026-11-31T07:00:00Z', dataAsOf: '2026-12-01T07:00:00Z' },
    { field: 'data_as_of', t: '2026-12-01T07:00:00Z', dataAsOf: '2026-11-31T07:00:00Z' },
  ])('$field 为不存在的 2026-11-31 时不显示收盘标签', ({ t, dataAsOf }) => {
    expect(quoteCloseTag('stale', t, dataAsOf, { now: '2026-12-01T15:01:00+08:00' })).toBeNull();
  });

  it.each([
    { status: 'stale', freshness: { now: '2026-11-02T15:01:00+08:00' } },
    { status: 'fresh', freshness: { now: '2026-11-03T15:01:00+08:00', session: 'closed', tradeDate: '2026-11-03' } },
  ])('$status 行仅在行情时点精确收盘且采集不早于收盘时显示标签', ({ status, freshness }) => {
    const collectedAt = '2026-11-02T15:00:01+08:00';
    for (const fraction of ['000', '000000']) {
      expect(quoteCloseTag(status, `2026-11-02T15:00:00.${fraction}+08:00`, collectedAt, freshness), fraction).toBe('收盘价·11-02');
    }
    for (const fraction of ['0001', '000001', '1234', '000x']) {
      expect(quoteCloseTag(status, `2026-11-02T15:00:00.${fraction}+08:00`, collectedAt, freshness), fraction).toBeNull();
    }
    expect(quoteCloseTag(status, close, '2026-11-02T15:00:00.000001+08:00', freshness)).toBe('收盘价·11-02');
    expect(quoteCloseTag(status, close, '2026-11-02T14:59:59.999999+08:00', freshness)).toBeNull();
  });

  it('data_as_of 缺少时区偏移时不显示收盘标签', () => {
    const freshness = { now: '2026-11-04T15:00:00+08:00' };
    expect(quoteCloseTag('stale', close, '2026-11-03T12:00:00', freshness)).toBeNull();
  });
});
