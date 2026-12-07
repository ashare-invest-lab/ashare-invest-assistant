import { isTrustedEventTime } from '../app/streamEventTime';
import { isQuoteDecimal } from '../lib/quoteDecimal';
import { CODE_RE } from '../lib/securityCode';
import { ENUMS } from './enums';
import type { Gap, QuoteItem, TerminalResponse, TodayResponse } from './types';

type JsonObject = Record<string, unknown>;

function isObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function hasInternalQuoteFields(value: JsonObject): boolean {
  // 仅由前端计龄写入，HTTP 正文中的同名字段会干扰服务端状态的投影。
  return Object.hasOwn(value, 'quoteStaleByAge');
}

function isDecimal(value: unknown): value is string {
  return typeof value === 'string' && value.trim() === value && isQuoteDecimal(value);
}

function isNullableDecimal(value: unknown): boolean {
  return value === null || isDecimal(value);
}

function isHttpTime(value: unknown, nowMs: number): value is string {
  // HTTP 小数秒最多六位。日历、偏移及未来上界沿用 SSE 的校验。
  return typeof value === 'string' && value.trim() === value && !/\.\d{7}/.test(value)
    && isTrustedEventTime(value, nowMs);
}

function isOptionalTime(value: unknown, nowMs: number): boolean {
  return value === undefined || value === null || isHttpTime(value, nowMs);
}

function hasValidCloseTimes(item: JsonObject, nowMs: number): boolean {
  return isOptionalTime(item.closing_snapshot_at, nowMs) && isOptionalTime(item.formal_close_at, nowMs);
}

function subMillisecondDigits(value: string): string {
  const fraction = /\.(\d+)(?:Z|[+-])/.exec(value)?.[1] ?? '';
  return fraction.slice(3).replace(/0+$/, '');
}

/** 比较已校验的行情时点。缓存也可能来自允许更多小数位的 SSE。 */
export function compareQuoteInstants(left: string, right: string): number {
  const milliseconds = Date.parse(left) - Date.parse(right);
  if (milliseconds !== 0) return milliseconds;
  const a = subMillisecondDigits(left);
  const b = subMillisecondDigits(right);
  return a === b ? 0 : a < b ? -1 : 1;
}

function hasQuoteIdentity(item: JsonObject): boolean {
  return typeof item.security_code === 'string' && CODE_RE.test(item.security_code)
    && typeof item.name === 'string' && item.name.trim() !== ''
    && ENUMS.data_status.some(status => status === item.data_status);
}

function isGap(value: unknown): value is Gap {
  return isObject(value) && typeof value.key === 'string' && value.key.trim() !== ''
    && typeof value.message === 'string' && ENUMS.gap_reason.some(reason => reason === value.reason);
}

function isIndividualQuote(value: unknown, nowMs: number): value is QuoteItem {
  if (!isObject(value) || hasInternalQuoteFields(value) || !hasQuoteIdentity(value) || !hasValidCloseTimes(value, nowMs)) return false;
  const { price, change_pct, amount, volume, t, data_as_of, gaps, data_status } = value;
  if (![price, change_pct, amount, volume].every(isNullableDecimal)) return false;
  if (!Array.isArray(gaps) || !gaps.every(isGap)) return false;
  if (t === null && data_as_of === null) {
    return data_status === 'unavailable' && [price, change_pct, amount, volume].every(field => field === null)
      && gaps.some(gap => gap.key === 'quotes' && (
        gap.reason === 'no_source' || gap.reason === 'not_yet_published'
        || gap.reason === 'data_licence_unavailable' || gap.reason === 'suspended'
      ));
  }
  return isHttpTime(t, nowMs) && isHttpTime(data_as_of, nowMs)
    && !gaps.some(gap => gap.reason === 'data_licence_unavailable');
}

export function selectHttpQuote(body: unknown, code: string | undefined, nowMs: number) {
  if (!isObject(body) || !Array.isArray(body.items)) return null;
  const items: unknown[] = body.items;
  if (items.length === 0) return { data: { items: [] }, cacheable: true };
  const trusted = items.filter(item => isIndividualQuote(item, nowMs));
  const matches = trusted.filter(item => item.security_code === code);
  if (matches.length !== 1) return null;
  return { data: { items: matches }, cacheable: matches.length === items.length };
}

function isAggregateQuote(value: unknown, nowMs: number): boolean {
  return isObject(value) && !hasInternalQuoteFields(value) && isDecimal(value.price) && isNullableDecimal(value.change_pct)
    && isNullableDecimal(value.amount) && isHttpTime(value.t, nowMs) && hasValidCloseTimes(value, nowMs);
}

export function validateQuoteSnapshot<T extends TerminalResponse | TodayResponse>(
  body: unknown, path: '/terminal' | '/today', nowMs: number,
) {
  if (!isObject(body)) return null;
  // 投影以顶层 rows 区分 terminal 和 today，拒绝携带冲突结构的 today 响应。
  if (path === '/today' && 'rows' in body) return null;
  const asOf = body.data_as_of;
  if (asOf !== null && !isHttpTime(asOf, nowMs)) return null;
  const rows = path === '/terminal' ? body.rows : isObject(body.focus) ? body.focus.items : undefined;
  if (!Array.isArray(rows)) return null;

  let earliest: string | null = null;
  for (const row of rows as unknown[]) {
    if (!isObject(row) || hasInternalQuoteFields(row) || !hasQuoteIdentity(row)) return null;
    const rowAsOf = row.data_as_of;
    if (row.quote !== null && (rowAsOf === null || !isAggregateQuote(row.quote, nowMs))) return null;
    if (rowAsOf === null) continue;
    if (!isHttpTime(rowAsOf, nowMs)) return null;
    if (earliest === null || compareQuoteInstants(rowAsOf, earliest) < 0) earliest = rowAsOf;
  }
  const matches = asOf === null || earliest === null ? asOf === earliest : compareQuoteInstants(asOf, earliest) === 0;
  return matches ? { data: body as unknown as T, cacheable: true } : null;
}
