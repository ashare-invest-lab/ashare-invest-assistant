type QuoteValues = { price: unknown; change_pct?: unknown; amount?: unknown };

// 捕获整数部（含符号）与小数部，只裁掉小数部的尾零。
const decimalPattern = /^(-?(?:0|[1-9]\d*))(?:\.(\d+))?$/;

export function isQuoteDecimal(value: string): boolean {
  return decimalPattern.test(value);
}

function canonicalDecimal(value: string): string | null {
  const match = decimalPattern.exec(value);
  if (!match) return null;
  const [, integer, fraction = ''] = match;
  let end = fraction.length;
  while (end > 0 && fraction[end - 1] === '0') end--;
  if (end > 0) return integer + '.' + fraction.slice(0, end);
  return integer === '-0' ? null : integer;
}

function equalDecimal(left: unknown, right: unknown): boolean {
  if (typeof left !== 'string' || typeof right !== 'string') return false;
  if (left === right) return true;
  const canonical = canonicalDecimal(left);
  return canonical !== null && canonical === canonicalDecimal(right);
}

function equalNullableDecimal(left: unknown, right: unknown): boolean {
  if (left == null || right == null) return (left ?? null) === (right ?? null);
  return equalDecimal(left, right);
}

export function quoteDecimalsEqual(left: QuoteValues, right: QuoteValues): boolean {
  return equalDecimal(left.price, right.price)
    && equalNullableDecimal(left.change_pct, right.change_pct)
    && equalNullableDecimal(left.amount, right.amount);
}
