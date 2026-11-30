import { describe, expect, it } from 'vitest';
import { fmtPrice } from './format';

describe('T-F67 fmtPrice', () => {
  it('保留股票既有两位规则', () => {
    expect(fmtPrice('187.5800')).toBe('187.58');
  });

  it('ETF 显示三位并补尾零（T-F67）', () => {
    expect(fmtPrice('3.12', 'etf')).toBe('3.120');
    expect(fmtPrice('3.120', 'etf')).toBe('3.120');
  });

  it('ETF 空值仍显示缺失标记', () => {
    expect(fmtPrice(null, 'etf')).toBe('—');
  });
});
