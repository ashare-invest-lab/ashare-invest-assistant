import type { QueryClient } from '@tanstack/react-query';
import type { DataStatus } from '../api/enums';
import { QUOTE_CLOSE_PRICE } from '../i18n/labels';
import { fmtTime } from './format';

// T-A232 生效阈值待接入（未验证）：当前行情 API 未返回配置值，暂沿用 30 秒。
export const QUOTE_STALE_THRESHOLD_S = 30;

export interface QuoteFreshnessOptions {
  /** 聚合行情用服务端时钟计龄，测试可传固定观察时点。 */
  now?: Date | string;
  session?: string;
  /** 服务端快照的 trade_date，与 now 来自同一快照。 */
  tradeDate?: string;
  staleThresholdS?: number;
}

/** 由 fmtTime 结果取可显示的行情时分（含非零秒）；短的或非法值用破折号占位（G-FE-SLICE-DASH）。 */
export function quoteClockText(formatted: string): string {
  return /^\d{4}-\d{2}-\d{2} (?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/.test(formatted) ? formatted.slice(11) : '—';
}

type QuoteClockSnapshot = { server_time: string; session: string; trade_date: string };
const quoteObservations = new WeakMap<QueryClient, number>();
const shanghaiClock = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

export function quoteTime(value: unknown): number | null {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
}

export function advanceQuoteObservation(client: QueryClient, at: unknown): boolean {
  const observed = quoteTime(at);
  if (observed === null || observed <= (quoteObservations.get(client) ?? -Infinity)) return false;
  quoteObservations.set(client, observed);
  return true;
}

export function quoteFreshnessAt(client: QueryClient, snapshot?: QuoteClockSnapshot): QuoteFreshnessOptions {
  const observedAt = quoteObservations.get(client);
  const observed = observedAt === undefined ? undefined : new Date(observedAt);
  if (!snapshot) return { now: observed };
  const { server_time: now, session, trade_date: tradeDate } = snapshot;
  const snapshotAt = quoteTime(now);
  if (observed && snapshotAt !== null && observed.getTime() > snapshotAt) {
    const observedDate = localParts(observed).date;
    if (observedDate !== localParts(new Date(snapshotAt)).date) {
      // 用 UTC 日期运算回推北京观察日所在周末的周五。
      const calendarDay = new Date(`${observedDate}T00:00:00Z`);
      const weekday = calendarDay.getUTCDay();
      if ((weekday === 0 || weekday === 6) && (session === 'closed' || session === 'non_trading_day')) {
        calendarDay.setUTCDate(calendarDay.getUTCDate() - (weekday === 6 ? 1 : 2));
        if (tradeDate === calendarDay.toISOString().slice(0, 10)) return { now: observed, session, tradeDate };
      }
      return { now: observed };
    }
    return { now: observed, session: session === 'non_trading_day' ? session : undefined, tradeDate };
  }
  return { now, session, tradeDate };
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
  return now.getTime();
}

/** 按 #387 时段表和实时 stale_threshold_s 判断单项行情是否过期。 */
export function isQuoteStale(t: unknown, options: QuoteFreshnessOptions = {}): boolean {
  const quoteAt = quoteTime(t);
  if (quoteAt === null) return false;
  const now = options.now === undefined ? new Date() : new Date(options.now);
  if (!Number.isFinite(now.getTime())) return false;
  const reference = referenceTime(now, options.session, options.tradeDate) ?? now.getTime();
  const threshold = options.staleThresholdS ?? QUOTE_STALE_THRESHOLD_S;
  return Number.isFinite(reference) && reference - quoteAt > Math.max(0, threshold) * 1000;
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
  // Date.parse 截去亚毫秒。行情时点要精确匹配收盘整点，采集时点只需达到这个整数毫秒下界。
  if (requireExactMilliseconds && /[1-9]/.test(fraction.slice(3))) return null;
  // 暂用 UTC 回写原始年月日时分秒，以识别 Date.parse 自动进位的无效字段。
  const wallTime = `${dateAndMinute}:${second}`;
  const wallAt = quoteTime(`${wallTime}Z`);
  if (wallAt === null || new Date(wallAt).toISOString().slice(0, 19) !== wallTime) return null;
  return quoteTime(value);
}

export function quoteCloseTag(dataStatus: unknown, t: unknown, dataAsOf: unknown, freshness: QuoteFreshnessOptions = {}): string | null {
  const observedAt = freshness.now;
  if (dataStatus !== 'stale' && !(dataStatus === 'fresh' && observedAt !== undefined)) return null;
  const quoteAt = parseCloseTime(t, { requireExactMilliseconds: true });
  const collectedAt = parseCloseTime(dataAsOf);
  if (quoteAt === null || collectedAt === null || collectedAt < quoteAt) return null;
  if (observedAt !== undefined && typeof observedAt !== 'string' && !(observedAt instanceof Date)) return null;
  const now = observedAt === undefined ? new Date() : new Date(observedAt);
  if (!Number.isFinite(now.getTime())) return null;
  return quoteCloseTagText(dataStatus, t, { ...freshness, now });
}
