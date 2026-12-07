import { isTrustedEventTime } from './streamEventTime';
import { apiGet } from '../api/client';
import { nk, readUnreadNotifications } from '../api/notificationQueries';
import { isNotificationInput, latestNotifications, projectNotification, notificationVersion, rememberNotificationVersions } from '../lib/notifications';
/**
 * 把 §8 SSE 事件落到 TanStack Query 缓存（T-F14）。原则：
 * - 能直接就地更新的（quote 的行情、suggestion 的摘要）先就地改，避免整页重拉；
 * - 其余一律按查询键前缀失效，由各页面按需重拉（失效不会请求没有挂载的查询）；
 * - 未知事件类型忽略（契约后续加事件时前端不报错）；data 不是合法 JSON 的事件丢弃。
 */
import type { InfiniteData, QueryClient, QueryKey } from '@tanstack/react-query';
import type { CachedTerminalQuote, CachedTerminalResponse, CachedTerminalRow, CachedTodayResponse, Decimal, Notification, Paged, QuoteItem } from '../api/types';
import { isStreamEventType, type StreamEventMap, type StreamEventType } from '../api/streamTypes';
import type { SseMessage } from '../lib/sseParser';
import { carryStreamEvidence } from '../lib/individualQuote';
import { isQuoteDecimal, quoteDecimalsEqual } from '../lib/quoteDecimal';
import { advanceQuoteObservation, isValidStaleThreshold, quoteFreshnessAt, quoteTime, withQuoteFreshness, type QuoteFreshnessOptions } from '../lib/quoteDisplay';
import { refreshDueTerminalSessions } from '../lib/terminalSessionCheck';

export interface ParsedStreamEvent<K extends StreamEventType = StreamEventType> { id: string | null; type: K; data: StreamEventMap[K] }

export function parseStreamMessage(m: SseMessage): ParsedStreamEvent | null {
  if (!isStreamEventType(m.event)) return null;
  try {
    const raw: unknown = JSON.parse(m.data);
    if (m.event === 'reset') {
      if (!raw || typeof raw !== 'object') return null; const reset = raw as Record<string, unknown>;
      if (!['expired', 'unknown'].includes(String(reset.reason)) || !(reset.latest_event_id === null || typeof reset.latest_event_id === 'string' && /^\d+$/.test(reset.latest_event_id))) return null;
    }
    if (m.event === 'notification' && !isNotificationInput(raw)) return null;
    const data = m.event === 'notification' && isNotificationInput(raw) ? projectNotification(raw) : raw;
    return { id: m.id, type: m.event, data: data as StreamEventMap[StreamEventType] };
  } catch {
    return null;
  }
}

const inv = (qc: QueryClient, ...keys: QueryKey[]) => {
  for (const queryKey of keys) void qc.invalidateQueries({ queryKey });
};

/** 首页与终端都是聚合视图：多数业务事件都会让它们变化（ETag 未变时服务端回 304，代价很小） */
const AGGREGATES: QueryKey[] = [['terminal'], ['today']];

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const own = (value: Record<string, unknown>, key: string) => Object.hasOwn(value, key);

function hasCachedLicenceGap(item: QuoteItem): boolean {
  return Array.isArray(item.gaps) && item.gaps.some((gap) =>
    isRecord(gap) && own(gap, 'reason') && gap.reason === 'data_licence_unavailable');
}

type CloseEvidence = Pick<CachedTerminalQuote, 'closing_snapshot_at' | 'formal_close_at'>;
type CachedQuoteItem = QuoteItem & CloseEvidence;
type QuotePatch = Omit<StreamEventMap['quote']['items'][number], 'security_code'>;
type QuoteUpdate = { code: string; patch: QuotePatch };

function isNullableQuoteDecimal(value: unknown): value is Decimal | null {
  return value === null || (typeof value === 'string' && isQuoteDecimal(value));
}

function quotePatch(value: unknown, nowMs: number): QuoteUpdate | null {
  if (!isRecord(value) || !['security_code', 'name', 'price', 'change_pct', 'amount', 't'].every((key) => own(value, key))) return null;
  const { security_code, name, price, change_pct, amount, t } = value;
  if (typeof security_code !== 'string' || !security_code.trim() || typeof name !== 'string' || !name.trim()) return null;
  if (!isNullableQuoteDecimal(price) || !isNullableQuoteDecimal(change_pct) || !isNullableQuoteDecimal(amount) || !isTrustedEventTime(t, nowMs)) return null;
  return { code: security_code, patch: { name, price, change_pct, amount, t } };
}

/** SSE 可以重放旧帧。项级 t 倒退时保留缓存中的较新行情。 */
function isAtLeastAsNew(incoming: string | undefined, current: string | null | undefined): boolean {
  if (!current) return true;
  const nextAt = quoteTime(incoming);
  const currentAt = quoteTime(current);
  if (nextAt !== null && currentAt !== null) return nextAt >= currentAt;
  return typeof incoming === 'string' && incoming >= current;
}

function canKeepQuote(quote: QuoteItem | CachedTerminalQuote, patch: QuotePatch): boolean {
  // 空价必须清理收盘证据。旧缓存缺键时也要写入显式 null。
  return patch.price !== null && quote.t === patch.t
    && (patch.change_pct !== null || quote.change_pct === null)
    && (patch.amount !== null || quote.amount === null)
    && quoteDecimalsEqual(quote, patch);
}

function clearInvalidCloseEvidence(next: CloseEvidence, previous: CachedQuoteItem | CachedTerminalQuote | null, patch: QuotePatch) {
  // 单独清空幅或额不撤销同价、同 t 的证据。有效数值修订或 t 原串变更仍使旧证据失效。
  if (previous && patch.price !== null && previous.t === patch.t && quoteDecimalsEqual(previous, {
    price: patch.price,
    change_pct: patch.change_pct ?? previous.change_pct,
    amount: patch.amount ?? previous.amount,
  })) return false;
  delete next.closing_snapshot_at;
  delete next.formal_close_at;
  return true;
}

function updateQuoteRows<T extends Pick<CachedTerminalRow, 'security_code' | 'quote' | 'data_status' | 'data_as_of'>>(
  rows: T[], freshness: QuoteFreshnessOptions, patches?: ReadonlyMap<string, QuotePatch>, dataAsOf?: string,
): T[] {
  let changed = false;
  const nextRows = rows.map((row) => {
    const patch = patches?.get(row.security_code);
    if (patches && (!patch || !isAtLeastAsNew(patch.t, row.quote?.t))) return row;
    let next = row;
    if (patch) {
      const { price, change_pct, amount, t } = patch;
      const quote = row.quote;
      const clearEmptyPriceEvidence = price === null && quote != null
        && (Object.hasOwn(quote, 'closing_snapshot_at') || Object.hasOwn(quote, 'formal_close_at'));
      if (quote?.t !== t || quote.price !== price || quote.change_pct !== change_pct || quote.amount !== amount
          || clearEmptyPriceEvidence || (dataAsOf !== undefined && row.data_as_of !== dataAsOf)) {
        const sameQuote = quote != null && canKeepQuote(quote, patch);
        const nextQuote = sameQuote ? quote : { ...quote, price, change_pct, amount, t };
        if (!sameQuote) clearInvalidCloseEvidence(nextQuote, quote, patch);
        next = {
          ...row,
          quote: nextQuote,
          ...(dataAsOf === undefined ? {} : { data_as_of: dataAsOf }),
        };
      }
    }
    if (freshness.now !== undefined) next = withQuoteFreshness(next, next.quote?.t, freshness);
    changed ||= next !== row;
    return next;
  });
  return changed ? nextRows : rows;
}

function updateAggregateQuotes(qc: QueryClient, patches?: ReadonlyMap<string, QuotePatch>, dataAsOf?: string) {
  qc.setQueriesData<CachedTerminalResponse>({ queryKey: ['terminal'] }, (old) => {
    if (!old) return undefined;
    const rows = updateQuoteRows(old.rows, quoteFreshnessAt(qc, old), patches, dataAsOf);
    return rows === old.rows ? undefined : { ...old, rows };
  });
  qc.setQueryData<CachedTodayResponse>(['today'], (old) => {
    if (!old) return undefined;
    const items = updateQuoteRows(old.focus.items, quoteFreshnessAt(qc, old), patches, dataAsOf);
    return items === old.focus.items ? undefined : { ...old, focus: { ...old.focus, items } };
  });
}

function latestAggregateSnapshot(qc: QueryClient): CachedTerminalResponse | CachedTodayResponse | undefined {
  let latest: CachedTerminalResponse | CachedTodayResponse | undefined;
  let latestAt = -Infinity;
  const snapshots = qc.getQueriesData<CachedTerminalResponse | CachedTodayResponse>({ predicate: ({ queryKey }) => AGGREGATES.some(([key]) => key === queryKey[0]) });
  for (const [, snapshot] of snapshots) {
    const at = quoteTime(snapshot?.server_time);
    if (at !== null && at > latestAt) {
      latest = snapshot;
      latestAt = at;
    }
  }
  return latest;
}

function individualQuoteFreshness(qc: QueryClient): QuoteFreshnessOptions | undefined {
  // G-REVIEW-573 裁定 1：无有效聚合阈值时以 /quotes 服务端 data_status 为准。
  const snapshot = latestAggregateSnapshot(qc);
  if (!snapshot || !isValidStaleThreshold(snapshot.stale_threshold_s)) return undefined;
  return quoteFreshnessAt(qc, snapshot);
}

export function applyStreamEvent(qc: QueryClient, e: ParsedStreamEvent, nowMs = Date.now()) {
  switch (e.type) {
    case 'heartbeat': {
      const heartbeat = e.data as unknown;
      if (!isRecord(heartbeat) || !own(heartbeat, 'at') || !isTrustedEventTime(heartbeat.at, nowMs)) return;
      if (!advanceQuoteObservation(qc, heartbeat.at)) return;
      updateAggregateQuotes(qc);
      refreshDueTerminalSessions(qc, heartbeat.at);
      const freshness = individualQuoteFreshness(qc);
      if (!freshness) return;
      qc.setQueriesData<QuoteItem | null>({ queryKey: ['quotes'] }, (old) => {
        if (!old || hasCachedLicenceGap(old)) return undefined;
        const next = withQuoteFreshness(old, old.t, freshness);
        if (next !== old) carryStreamEvidence(qc, old.security_code, false);
        return next === old ? undefined : next;
      });
      return;
    }
    case 'quote': {
      const d = e.data as unknown;
      if (!isRecord(d) || !own(d, 'items') || !Array.isArray(d.items) || !own(d, 'data_as_of') || !isTrustedEventTime(d.data_as_of, nowMs)) return;
      let earliest = Infinity;
      const byCode = new Map<string, QuotePatch>();
      for (const item of d.items) {
        const update = quotePatch(item, nowMs);
        if (!update) continue;
        earliest = Math.min(earliest, quoteTime(update.patch.t)!);
        const previous = byCode.get(update.code);
        if (!previous || isAtLeastAsNew(update.patch.t, previous.t)) byCode.set(update.code, update.patch);
      }
      if (!byCode.size) return;
      // 截至与可信项的最早时点矛盾时，仍更新报价，保留各行原截至。
      const dataAsOf = quoteTime(d.data_as_of) === earliest ? d.data_as_of : undefined;
      updateAggregateQuotes(qc, byCode, dataAsOf);
      const freshness = individualQuoteFreshness(qc);
      for (const [code, patch] of byCode) {
        const key = ['quotes', code] as const;
        if (!qc.getQueryData(key)) continue;
        qc.setQueryData<CachedQuoteItem>(key, (old) => {
          if (!old || !isAtLeastAsNew(patch.t, old.t)) return undefined;
          const sameQuote = canKeepQuote(old, patch);
          const next = { ...old, ...(sameQuote ? { name: patch.name } : patch), data_as_of: patch.t };
          const evidenceInvalidated = !sameQuote && clearInvalidCloseEvidence(next, old, patch);
          const removed = evidenceInvalidated && (Object.hasOwn(old, 'closing_snapshot_at') || Object.hasOwn(old, 'formal_close_at'));
          if (evidenceInvalidated) {
            const { gaps } = next;
            if (Array.isArray(gaps) && gaps.some((gap) => gap?.key === 'quotes.close_pending')) {
              next.gaps = gaps.filter((gap) => gap?.key !== 'quotes.close_pending');
            }
          }
          carryStreamEvidence(qc, code, removed);
          return freshness && !hasCachedLicenceGap(old) ? withQuoteFreshness(next, patch.t, freshness) : next;
        });
      }
      return;
    }
    case 'suggestion': {
      const d = e.data as StreamEventMap['suggestion'];
      qc.setQueriesData<CachedTerminalResponse>({ queryKey: ['terminal'] }, (old) => {
        if (!old) return old;
        if (!old.rows.some((r) => r.security_code === d.security_code)) return old;
        return { ...old, rows: old.rows.map((r) => (r.security_code === d.security_code ? { ...r, suggestion: d.summary } : r)) };
      });
      // 被取代的旧卡状态变了（status / superseded_by_id）
      inv(qc, ['suggestions'], ['today'], ...(d.supersedes_id ? [['suggestion', d.supersedes_id]] : []));
      return;
    }
    case 'signal':
      inv(qc, ['signals']);
      return;
    case 'candidate_signal': {
      const d = e.data as StreamEventMap['candidate_signal'];
      inv(qc, ['candidate-signals'], ['candidate-signal', d.id], ...AGGREGATES);
      return;
    }
    case 'reason_released':
      inv(qc, ['non-executable-reasons'], ['candidate-signals'], ['candidate-signal', (e.data as StreamEventMap['reason_released']).signal_id], ...AGGREGATES);
      return;
    case 'plan_draft_ready':
      inv(qc, ['plan-drafts'], ['candidate-signals'], ['today']);
      return;
    case 'plan_triggered':
      inv(qc, ['plans'], ['today']);
      return;
    case 'notification': {
      const n = projectNotification(e.data as Notification);
      if (n.version <= notificationVersion(qc, n.id)) return;
      updateNotificationPages(qc, [n]);
      // 不按merged_count或事件数自增未读：只重读服务端行计数。
      inv(qc, ['notifications']);
      return;
    }
    case 'report':
      inv(qc, ['daily-reports'], ['daily-report', (e.data as StreamEventMap['report']).date], ['today']);
      return;
    case 'data_status':
      inv(qc, ...AGGREGATES);
      return;
    case 'data_licence':
      // Me.data_licence_status 驱动全站证书横幅；['me'] 前缀同时覆盖 /me/data-licence
      inv(qc, ['me']);
      return;
    default:
      return;
  }
}

/** 断线重连成功后：可能错过了超出服务端 10 分钟保留期的事件，未读数与聚合视图各补拉一次 */
export async function resyncAfterReconnect(qc: QueryClient, full = false) {
  inv(qc, ['notifications'], ...AGGREGATES);
  const [rows, count] = await Promise.all([
    qc.fetchQuery({ queryKey: full ? nk.reset : nk.catchup, queryFn: ({ signal }) => readUnreadNotifications(signal, full), staleTime: 0, retry: false }),
    // 独立于活动计数查询：实时事件会取消/替代其refetch，不应误把正常取消当补读失败。
    qc.fetchQuery({ queryKey: nk.catchupCount, queryFn: ({ signal }) => apiGet<{ count: number }>('/notifications/unread-count', undefined, signal), staleTime: 0, retry: false }),
  ]);
  qc.setQueryData(['notifications', 'unread-count'], count);
  updateNotificationPages(qc, rows);
}

/** 同id只覆盖较新版本；新行匹配当前筛选才加入第一页，不改任何服务端游标。 */
export function updateNotificationPages(qc: QueryClient, rows: Notification[]) {
  const byId = new Map(rememberNotificationVersions(qc, rows).map((n) => [n.id, n]));
  for (const [key] of qc.getQueriesData<InfiniteData<Paged<Notification>>>({ queryKey: ['notifications', 'pages'] })) {
    const filter = key[2] && typeof key[2] === 'object' ? key[2] as Record<string, unknown> : {};
    const matches = (n: Notification) => (!filter.unread || n.read_at === null) && (!filter.kind || n.kind === filter.kind);
    qc.setQueryData<InfiniteData<Paged<Notification>>>(key, (old) => {
      if (!old?.pages.length) return old;
      const known = new Set(old.pages.flatMap((page) => page.items.map((n) => n.id)));
      const additions = [...byId.values()].filter((n) => !known.has(n.id) && matches(n));
      return { ...old, pages: old.pages.map((page, i) => ({ ...page, items: latestNotifications([
        ...(i === 0 ? additions : []), ...page.items.map((raw) => {
          const n = projectNotification(raw); const incoming = byId.get(n.id);
          return incoming && incoming.version > n.version ? incoming : n;
        }),
      ]).filter(matches) })) };
    });
  }
}
/** 仅在本次已登录连接生命周期内记事件id；不持久化，不以事件数计算未读。 */
/** T-A31冻结的1024事件id先进先出容量；逐通知version仍是最终防重。 */
export const STREAM_EVENT_DEDUP_LIMIT = 1024;
export function createStreamConsumer(qc: QueryClient, onReset?: (reset: StreamEventMap['reset']) => void) {
  const seen = new Set<string>();
  return (message: SseMessage) => {
    const e = parseStreamMessage(message); if (!e) return;
    // 无 id 的 heartbeat 会继承上一业务帧的 id，须在业务事件去重之前处理。
    if (e.type === 'heartbeat') { applyStreamEvent(qc, e); return; }
    if (e.type === 'reset') { seen.clear(); onReset?.(e.data as StreamEventMap['reset']); return; }
    if (e.id && seen.has(e.id)) return;
    if (e.id) { seen.add(e.id); if (seen.size > STREAM_EVENT_DEDUP_LIMIT) { const first = seen.values().next().value; if (first) seen.delete(first); } }
    applyStreamEvent(qc, e);
  };
}
