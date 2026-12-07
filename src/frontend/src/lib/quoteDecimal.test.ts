import { isQuoteDecimal, quoteDecimalsEqual } from './quoteDecimal';

const equalPrice = (left: unknown, right: unknown) => quoteDecimalsEqual({ price: left }, { price: right });

describe('M1206-RT-02 r5 十进制比较', () => {
  it('只去小数尾零，保留非零负号与整数尾零', () => {
    for (const group of [
      ['1', '1.0', '1.0000', '1.00000'], ['0', '0.000'], ['-0.10', '-0.1'],
      ['-1', '-1.0'], ['100', '100.000'],
    ]) {
      for (const left of group) {
        for (const right of group) expect(equalPrice(left, right)).toBe(true);
      }
    }
    expect(equalPrice('10.0', '1')).toBe(false);
  });

  it('负零等值，价、幅、额均接受零的不同写法', () => {
    const zeroForms = ['0', '0.000', '-0', '-0.0', '-0.00'];
    for (const left of zeroForms) {
      expect(isQuoteDecimal(left)).toBe(true);
      const quote = { price: left, change_pct: left, amount: left };
      for (const right of zeroForms) {
        for (const field of ['price', 'change_pct', 'amount']) {
          expect(quoteDecimalsEqual(quote, { ...quote, [field]: right }), `${field}: ${left} 与 ${right}`).toBe(true);
        }
      }
    }
  });

  it('价必需，幅与额各自允许 null 和缺字段等值', () => {
    for (const absent of [null, undefined]) {
      expect(equalPrice(absent, absent)).toBe(false);
      expect(equalPrice(absent, '0')).toBe(false);
    }
    for (const field of ['change_pct', 'amount']) {
      const omitted = { price: '1' };
      const empty = { ...omitted, [field]: null };
      const zero = { ...omitted, [field]: '0' };
      expect(quoteDecimalsEqual(empty, omitted)).toBe(true);
      expect(quoteDecimalsEqual(omitted, empty)).toBe(true);
      expect(quoteDecimalsEqual(empty, zero)).toBe(false);
      expect(quoteDecimalsEqual(zero, omitted)).toBe(false);
    }
  });

  it('畸形串只匹配自身，非字符串非空值拒配', () => {
    for (const [invalid, valid] of [
      ['', '0'], [' ', '0'], ['+0', '0'], ['+0.0', '0'], ['00', '0'], ['.', '0'],
      ['1\n', '1'], ['+1.0', '1'], ['1e0', '1'], ['1E0', '1'], ['01', '1'], ['01.0', '1'], ['1.', '1'], ['.5', '0.5'],
    ]) {
      expect(isQuoteDecimal(invalid)).toBe(false);
      expect(equalPrice(invalid, invalid)).toBe(true);
      expect(equalPrice(invalid, valid)).toBe(false);
      expect(equalPrice(valid, invalid)).toBe(false);
    }
    expect(equalPrice('+0', '+0.0')).toBe(false);
    expect(equalPrice('1e0', '0')).toBe(false);
    expect(equalPrice('01', '01.0')).toBe(false);
    for (const value of [1, false, {}, ['1']]) {
      expect(equalPrice(value, value)).toBe(false);
      expect(equalPrice(value, '1')).toBe(false);
    }
  });

  it.each([
    ['长小数末位', '1.00000000000000000001', '1.00000000000000000002'],
    ['相反符号', '-1.0', '1'],
    ['超安全整数的相邻值', '9007199254740995', '9007199254740996'],
  ])('%s不同，三项任一差异都不等', (_label, left, right) => {
    const quote = { price: left, change_pct: left, amount: left };
    for (const field of ['price', 'change_pct', 'amount']) {
      expect(quoteDecimalsEqual(quote, { ...quote, [field]: right })).toBe(false);
    }
  });
});
