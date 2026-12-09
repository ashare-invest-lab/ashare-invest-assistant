import type { CachedTerminalRow } from '../../api/types';
import { fmtTime } from '../../lib/format';
import { closedSessionQuoteDate, isQuoteStale, quoteCloseTag, quoteTime, type QuoteFreshnessOptions } from '../../lib/quoteDisplay';

export const AFTER_HOURS_QUOTE = '盘后报价';
export const DAILY_CLOSE_PENDING = '盘后报价／待日线终值';

export function terminalQuoteDisplay(
  { quote, data_status }: Pick<CachedTerminalRow, 'quote' | 'data_status'>,
  freshness: QuoteFreshnessOptions,
) {
  const { now, session, tradeDate } = freshness;
  const t = quote?.t;
  const at = quoteTime(t);
  const observedAt = now instanceof Date ? now.getTime() : quoteTime(now);
  const asOf = at === null ? null : t;
  const time = t ? fmtTime(t) : null;
  const usablePrice = quote?.price != null && quote.price !== '';
  const verifiedObservation = usablePrice && at !== null && quote?.closing_snapshot_at === asOf;
  const formalClose = usablePrice && at !== null && quote?.formal_close_at === asOf;
  const unavailable = data_status === 'unavailable';
  const pendingClose = !unavailable && verifiedObservation && observedAt !== null && at <= observedAt
    && session === 'closed' && tradeDate !== undefined
    && time?.slice(0, 10) === tradeDate && fmtTime(new Date(observedAt).toISOString()).slice(0, 10) === tradeDate;
  const aged = now !== undefined && isQuoteStale(t, freshness);
  const status = !unavailable && !pendingClose && (verifiedObservation || (data_status === 'fresh' && aged))
    ? 'stale' : data_status;
  const stale = status === 'stale' && !pendingClose;
  const closeTag = stale && formalClose && !verifiedObservation ? quoteCloseTag(status, t, undefined, freshness) : null;
  const currentCloseDate = closedSessionQuoteDate(t, freshness);
  const formalLabel = !pendingClose && status === 'fresh' && formalClose && currentCloseDate ? `收盘·${currentCloseDate}` : null;

  return {
    asOf, status, pendingClose, aged, stale, closeTag, formalLabel,
    chartTime: closeTag ? null : time,
    tableTime: usablePrice && (pendingClose || (stale && !closeTag) || (currentCloseDate && !formalClose)) ? time : null,
  };
}
