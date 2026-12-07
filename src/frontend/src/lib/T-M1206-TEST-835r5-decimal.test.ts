import { performance } from 'node:perf_hooks';
import { quoteDecimalsEqual } from './quoteDecimal';

describe('r5 精确的报价十进制等值', () => {
  const equal = (left: unknown, right: unknown) =>
    quoteDecimalsEqual({ price: left }, { price: right });

  it.each([
    ['10.0', '10'],
    ['10.10', '10.1'],
    ['-10.10', '-10.1'],
    ['-0', '0'], ['-0.0', '0'], ['-0.00', '-0.0'],
    ['-0.0100', '-0.01'],
    ['0.000', '0'],
    ['999.00000', '999'],
  ])('正常十进制 %s 与 %s 双向等值', (left, right) => {
    expect(equal(left, right)).toBe(true);
    expect(equal(right, left)).toBe(true);
  });

  it.each([
    ['-1.0', '1'],
    ['+1.0', '1'], ['1e0', '1'], ['1E0', '1'], ['01.0', '1'], ['00', '0'],
    ['.', '0'], ['1.', '1'], ['.5', '0.5'], ['', '0'], [' ', '0'],
    ['１.０', '1'], [' 1', '1'], ['1 ', '1'], ['1\n', '1'], ['1,000', '1000'],
    ['0.123456789012345678901234567891', '0.123456789012345678901234567892'],
    ['9007199254740992', '9007199254740993'],
    [null, null], [undefined, undefined], [0, 0], [1, '1'],
  ])('拒绝将 %j 与 %j 误配', (left, right) => {
    expect(equal(left, right)).toBe(false);
    expect(equal(right, left)).toBe(false);
  });

  it('保留同一异常字符串的字面重放，可空字段逐项区分空和值', () => {
    for (const value of ['1e0', '-0', '', '01']) expect(equal(value, value)).toBe(true);
    expect(quoteDecimalsEqual({ price: '10', amount: null }, { price: '10.0', change_pct: null })).toBe(true);
    expect(quoteDecimalsEqual({ price: '10', amount: null }, { price: '10.0', amount: '0' })).toBe(false);
    expect(quoteDecimalsEqual({ price: '10', change_pct: null }, { price: '10.0', change_pct: '' })).toBe(false);
    expect(quoteDecimalsEqual({ price: '10', amount: 0 }, { price: '10.0', amount: 0 })).toBe(false);
    expect(quoteDecimalsEqual({ price: '10', change_pct: '-1.0', amount: '100.00' },
      { price: '10.0', change_pct: '-1', amount: '100' })).toBe(true);
  });

  it('二十万位等值和尾端反例在两秒内比较完成', () => {
    const digits = '1'.repeat(200_000);
    const started = performance.now();
    expect(equal('10.1' + '0'.repeat(200_000), '10.1')).toBe(true);
    expect(equal('0.' + digits + '1', '0.' + digits + '2')).toBe(false);
    expect(equal('0.' + digits + 'x', '0.' + digits)).toBe(false);
    expect(performance.now() - started).toBeLessThan(2_000);
  });
});
