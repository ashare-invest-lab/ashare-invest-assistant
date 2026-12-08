import type { QueryClient } from '@tanstack/react-query';
import type { DataStatus } from '../api/enums';
import { QUOTE_CLOSE_PRICE } from '../i18n/labels';
import { compareNotificationTime } from './notifications';
import { fmtTime } from './format';

export { quoteClockText } from './format';
export { parseCloseTime as zonedQuoteTime };

export interface QuoteFreshnessOptions {
  /** 聚合行情用服务端时钟计龄，测试可传固定观察时点。 */
  now?: Date | string;
  session?: string;
  /** 服务端快照的 trade_date，与 now 来自同一快照。 */
  tradeDate?: string;
  staleThresholdS?: number | null;
}

type QuoteClockSnapshot = { server_time: string; session: string; trade_date: string; stale_threshold_s?: number | null };
const quoteObservations = new WeakMap<QueryClient, string>();
const shanghaiClock = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

export function quoteTime(value: unknown): number | null {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
}

export function clearQuoteObservation(client: QueryClient) {
  quoteObservations.delete(client);
}

export function advanceQuoteObservation(client: QueryClient, at: unknown): boolean {
  const observed = quoteTime(at);
  const previous = quoteObservations.get(client);
  if (typeof at !== 'string' || observed === null || (previous && compareNotificationTime(at, previous) <= 0)) return false;
  quoteObservations.set(client, at);
  return true;
}

export function quoteFreshnessAt(client: QueryClient, snapshot?: QuoteClockSnapshot): QuoteFreshnessOptions {
  const observedAt = quoteObservations.get(client);
  const observed = observedAt === undefined ? undefined : new Date(observedAt);
  // Date 只能表示整毫秒；有非零尾数的观察钟须保留原串。
  const nowObserved = observed && observedAt && compareNotificationTime(observedAt, observed.toISOString()) > 0 ? observedAt : observed;
  if (!snapshot) return { now: nowObserved };
  const { server_time: now, session, trade_date: tradeDate, stale_threshold_s: staleThresholdS } = snapshot;
  const snapshotAt = quoteTime(now);
  if (observed && snapshotAt !== null && observedAt && compareNotificationTime(observedAt, now) > 0) {
    const observedDate = localParts(observed).date;
    if (observedDate !== localParts(new Date(snapshotAt)).date) {
      // 用 UTC 日期运算回推北京观察日所在周末的周五。
      const calendarDay = new Date(`${observedDate}T00:00:00Z`);
      const weekday = calendarDay.getUTCDay();
      if ((weekday === 0 || weekday === 6) && (session === 'closed' || session === 'non_trading_day')) {
        calendarDay.setUTCDate(calendarDay.getUTCDate() - (weekday === 6 ? 1 : 2));
        if (tradeDate === calendarDay.toISOString().slice(0, 10)) return { now: nowObserved, session, tradeDate, staleThresholdS };
      }
      return { now: nowObserved, staleThresholdS };
    }
    return { now: nowObserved, session: session === 'non_trading_day' ? session : undefined, tradeDate, staleThresholdS };
  }
  return { now, session, tradeDate, staleThresholdS };
}

function localParts(now: Date): { date: string; minutes: number } {
  const parts = shanghaiClock.formatToParts(now);
  const value = (type: string) => parts.find((part) => part.type === type)?.value ?? '';
  return { date: `${value('year')}-${value('month')}-${value('day')}`, minutes: Number(value('hour')) * 60 + Number(value('minute')) };
}

function isDateString(value: string | undefined): value is string {
  return typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value);
}

function atClose(day: string | undefined): number | null {
  if (!isDateString(day)) return null;
  const parsed = Date.parse(`${day}T15:00:00+08:00`);
  return Number.isFinite(parsed) && new Date(parsed).toISOString().slice(0, 10) === day ? parsed : null;
}

function referenceTime(now: Date, session?: string, tradeDate?: string): number | null {
  const local = localParts(now);
  const day = isDateString(tradeDate) ? tradeDate : local.date;
  const minutes = local.minutes;
  if (session === 'lunch_break' || (!session && minutes >= 11 * 60 + 30 && minutes < 13 * 60)) return Date.parse(`${day}T11:30:00+08:00`);
  if (session === 'closed' || (!session && minutes >= 15 * 60)) return Date.parse(`${day}T15:00:00+08:00`);
  // 非交易日的 trade_date 是后端给出的最近开市日，直接作为收盘参考。
  if (session === 'non_trading_day') return atClose(tradeDate);
  if (session === 'call_auction' || session === 'pre_open' || (!session && minutes < 9 * 60 + 30)) {
    // 盘前仅在快照明确给出早于观察日的交易日时使用其收盘时点。
    return day < local.date ? atClose(day) : null;
  }
  return null;
}

export function isValidStaleThreshold(v: unknown): v is number {
  return typeof v === 'number' && Number.isInteger(v) && v >= 1;
}

/** 按 #387 时段表和实时 stale_threshold_s 判断单项行情是否过期。 */
export function isQuoteStale(t: unknown, options: QuoteFreshnessOptions = {}): boolean {
  if (typeof t !== 'string' || quoteTime(t) === null) return false;
  const now = options.now === undefined ? new Date() : new Date(options.now);
  if (!Number.isFinite(now.getTime())) return false;
  const threshold = options.staleThresholdS;
  if (!isValidStaleThreshold(threshold)) return true;
  const reference = referenceTime(now, options.session, options.tradeDate);
  if (reference !== null && !Number.isFinite(reference)) return false;
  const clock = reference !== null ? new Date(reference).toISOString()
    : typeof options.now === 'string' ? options.now : now.toISOString();
  return compareNotificationTime(clock, t, threshold * 1000) > 0;
}

/** 缓存内记录前端计龄产生的过期标记，服务端状态和缺口随原对象保留。 */
export function withQuoteFreshness<T extends { data_status: DataStatus; quoteStaleByAge?: true }>(
  item: T, t: unknown, freshness: QuoteFreshnessOptions,
): T {
  const status = item.data_status === 'stale' && item.quoteStaleByAge ? 'fresh' : item.data_status;
  const staleByAge = status === 'fresh' && isQuoteStale(t, freshness);
  const data_status = staleByAge ? 'stale' : status;
  if (data_status === item.data_status && staleByAge === (item.quoteStaleByAge === true)) return item;
  const updated = { ...item, data_status };
  if (staleByAge) updated.quoteStaleByAge = true;
  else delete updated.quoteStaleByAge;
  return updated;
}

/** 只有已过期且行情时点为北京时间 15:00 的行可显示收盘回落标签。 */
export function quoteCloseTagText(dataStatus: unknown, t: unknown, freshness: QuoteFreshnessOptions = {}): string | null {
  if (dataStatus !== 'stale' && !(dataStatus === 'fresh' && freshness.now !== undefined && isQuoteStale(t, freshness))) return null;
  if (typeof t !== 'string') return null;
  const quoteAt = quoteTime(t);
  if (quoteAt === null) return null;
  if (freshness.now !== undefined && quoteAt > new Date(freshness.now).getTime()) return null;
  const formatted = fmtTime(t);
  return quoteAt === atClose(formatted.slice(0, 10)) ? `${QUOTE_CLOSE_PRICE}·${formatted.slice(5, 10)}` : null;
}

function parseCloseTime(value: unknown, { requireExactMilliseconds = false } = {}): number | null {
  if (typeof value !== 'string') return null;
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})(?::(\d{2})(?:\.(\d+))?)?(?:Z|[+-]\d{2}:\d{2})$/.exec(value);
  if (!match) return null;

  const [, dateAndMinute, second = '00', fraction = ''] = match;
  // Date.parse 截去亚毫秒，行情时点要精确匹配收盘整点。
  if (requireExactMilliseconds && /[1-9]/.test(fraction.slice(3))) return null;
  // 暂用 UTC 回写原始年月日时分秒，以识别 Date.parse 自动进位的无效字段。
  const wallTime = `${dateAndMinute}:${second}`;
  const wallAt = quoteTime(`${wallTime}Z`);
  if (wallAt === null || new Date(wallAt).toISOString().slice(0, 19) !== wallTime) return null;
  return quoteTime(value);
}

/** /terminal 的 closed 快照中，仅识别北京观察当日交易日的 15:00 整。 */
export function closedSessionQuoteDate(t: unknown, { now, session, tradeDate }: QuoteFreshnessOptions): string | null {
  if (session !== 'closed' || now === undefined || !isDateString(tradeDate)) return null;
  const quoteAt = parseCloseTime(t, { requireExactMilliseconds: true });
  if (quoteAt === null || quoteAt !== atClose(tradeDate)) return null;
  const observedAt = new Date(now);
  if (!Number.isFinite(observedAt.getTime()) || observedAt.getTime() < quoteAt) return null;
  return localParts(observedAt).date === tradeDate ? tradeDate : null;
}

export function quoteCloseTag(dataStatus: unknown, t: unknown, _dataAsOf: unknown, freshness: QuoteFreshnessOptions = {}): string | null {
  // 行级 data_as_of 是合并内容时点，不是采集证据（G-ARCH FE-2）。
  void _dataAsOf;
  const observedAt = freshness.now;
  if (dataStatus !== 'stale' && !(dataStatus === 'fresh' && observedAt !== undefined)) return null;
  const quoteAt = parseCloseTime(t, { requireExactMilliseconds: true });
  if (quoteAt === null) return null;
  if (observedAt !== undefined && typeof observedAt !== 'string' && !(observedAt instanceof Date)) return null;
  const now = observedAt === undefined ? new Date() : new Date(observedAt);
  if (!Number.isFinite(now.getTime())) return null;
  return quoteCloseTagText(dataStatus, t, { ...freshness, now });
}
