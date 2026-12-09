import { compareNotificationTime } from './notifications';
import { quoteDecimalsEqual } from './quoteDecimal';
import { zonedQuoteTime } from './quoteDisplay';
import type { SuggestionSummary, TerminalQuote } from '../api/types';

type Values = { t: string | null; price: string | null; amount: string | null; change_pct: string | null };
type Evidence = { formal_close_at?: string; closing_snapshot_at?: string };

export function sameQuoteTime(left: string | null | undefined, right: string | null | undefined) {
  return !!left && !!right && zonedQuoteTime(left) !== null && zonedQuoteTime(right) !== null
    && compareNotificationTime(left, right) === 0;
}

function sameQuoteValues(left: Values, right: Values) {
  if (left.price === null && right.price === null) {
    // 双方显式空价时，幅额仍沿用共享库的十进制比较。
    return quoteDecimalsEqual({ ...left, price: '0' }, { ...right, price: '0' });
  }
  return quoteDecimalsEqual(left, right);
}

export function sameQuote(left: Values, right: Values) {
  return sameQuoteTime(left.t, right.t) && sameQuoteValues(left, right);
}

export function hasCloseEvidence(quote: Values & Evidence) {
  return !!quote.price && (quote.formal_close_at === quote.t || quote.closing_snapshot_at === quote.t);
}

export function cachedQuoteWins(cached: Values & Evidence, incoming: (Values & Evidence) | null) {
  if (!cached.t || zonedQuoteTime(cached.t) === null) return false;
  if (!incoming?.t || zonedQuoteTime(incoming.t) === null) return true;
  const delta = compareNotificationTime(cached.t, incoming.t);
  return delta === 0 ? !sameQuoteValues(cached, incoming) || hasCloseEvidence(cached) || !hasCloseEvidence(incoming) : delta > 0;
}

export type QuoteRow = {
  quote: TerminalQuote | null;
  data_as_of: string | null;
  suggestion?: SuggestionSummary | null;
};

// 独立建议截至缺失时，只有旧行最小值严格早于其报价才足以反推出建议时点。
export function suggestionAsOf(row: QuoteRow): string | null | undefined {
  if (!row.suggestion || (!row.quote && row.data_as_of === null)) return null;
  if (row.data_as_of && zonedQuoteTime(row.data_as_of) !== null && (!row.quote
    || compareNotificationTime(row.data_as_of, row.quote.t) < 0)) return row.data_as_of;
  return undefined;
}

export function rowAsOf(row: QuoteRow, quoteTime: string | null, suggested: string | null | undefined) {
  if (suggested === undefined) return row.data_as_of;
  if (!quoteTime) return suggested;
  return suggested && compareNotificationTime(suggested, quoteTime) < 0 ? suggested : quoteTime;
}
