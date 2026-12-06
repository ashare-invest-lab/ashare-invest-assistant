import { apiGet, clearEtagCache } from '../api/client';
import { ENUMS } from '../api/enums';
import { nk, readUnreadNotifications } from '../api/notificationQueries';
import { isNotificationInput, latestNotifications, projectNotification, notificationVersion, rememberNotificationVersions } from '../lib/notifications';
/**
 * 把 §8 SSE 事件落到 TanStack Query 缓存（T-F14）。原则：
 * - 能直接就地更新的（quote 的行情、suggestion 的摘要）先就地改，避免整页重拉；
 * - 其余一律按查询键前缀失效，由各页面按需重拉（失效不会请求没有挂载的查询）；
 * - 未知事件类型忽略（契约后续加事件时前端不报错）；data 不是合法 JSON 的事件丢弃。
 */
import type { InfiniteData, QueryClient, QueryKey } from '@tanstack/react-query';
import type { Notification, Paged, QuoteItem, TerminalResponse, TerminalRow, TodayResponse } from '../api/types';
import { isStreamEventType, type StreamEventMap, type StreamEventType } from '../api/streamTypes';
import type { SseMessage } from '../lib/sseParser';
import { advanceQuoteObservation, isValidStaleThreshold, quoteFreshnessAt, quoteTime, withQuoteFreshness, zonedQuoteTime, type QuoteFreshnessOptions } from '../lib/quoteDisplay';
import { compareInstants, instantKey, parseInstant } from '../lib/instant';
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
    if (m.event === 'data_status' && (!isRecord(raw) || typeof raw.dataset !== 'string' || !raw.dataset
      || !ENUMS.data_status.some(status => status === raw.data_status)
      || (raw.data_as_of !== null && zonedQuoteTime(raw.data_as_of) === null))) return null;
    if (m.event === 'notification' && !isNotificationInput(raw)) return null;
    const data = m.event === 'notification' && isNotificationInput(raw) ? projectNotification(raw) : raw;
    return { id: m.id, type: m.event, data: data as StreamEventMap[StreamEventType] };
  } catch {
    return null;
  }
}

/** 首页与终端都是聚合视图：多数业务事件都会让它们变化（ETag 未变时服务端回 304，代价很小） */
const AGGREGATES: QueryKey[] = [['terminal'], ['today']];
const pendingAggregateResets = new WeakMap<QueryClient, Promise<void>>();

function restartAggregateReads(qc: QueryClient, reset = false) {
  const full = reset || pendingAggregateResets.has(qc);
  if (full) {
    clearEtagCache(['/terminal', '/today']);
  }
  const reads = AGGREGATES.map(queryKey => {
    // 普通失效会复用尚未得到首份数据的请求。
    void qc.cancelQueries({ queryKey });
    return qc.invalidateQueries({ queryKey });
  });
  if (full) {
    const run = Promise.all(reads).then(() => {
      if (pendingAggregateResets.get(qc) === run) pendingAggregateResets.delete(qc);
    });
    pendingAggregateResets.set(qc, run);
  }
}

const inv = (qc: QueryClient, ...keys: QueryKey[]) => {
  // reset 尚未收齐两页时，业务通知触发的聚合读也要接续该次全量恢复。
  const pending = pendingAggregateResets.has(qc);
  let restart = false;
  for (const queryKey of keys) {
    if (pending && AGGREGATES.some(([name]) => queryKey[0] === name)) restart = true;
    else void qc.invalidateQueries({ queryKey });
  }
  if (restart) restartAggregateReads(qc);
};

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const own = (value: Record<string, unknown>, key: string) => Object.hasOwn(value, key);

type QuotePatch = Omit<StreamEventMap['quote']['items'][number], 'security_code'>;
type QuoteUpdate = { code: string; patch: QuotePatch };

function quotePatch(value: unknown): QuoteUpdate | null {
  if (!isRecord(value) || !own(value, 'security_code') || typeof value.security_code !== 'string' || value.security_code === '') return null;
  if (!(['name', 'price', 'change_pct', 'amount', 't'] as const).every((key) => own(value, key) && typeof value[key] === 'string')) return null;
  const { name, price, change_pct, amount, t } = value as Record<keyof QuotePatch, string>;
  if (zonedQuoteTime(t) === null) return null;
  return { code: value.security_code, patch: { name, price, change_pct, amount, t } };
}

/** SSE 可以重放旧帧。项级 t 倒退时保留缓存中的较新行情。 */
function isAtLeastAsNew(incoming: string, current: string | null | undefined): boolean {
  // quotePatch 已校验传入的 t；合法报价可修复缺失或畸形的缓存时点。
  if (!current || incoming === current || zonedQuoteTime(current) === null) return true;
  const nextInstant = parseInstant(incoming);
  const currentInstant = parseInstant(current);
  if (nextInstant && currentInstant) return compareInstants(nextInstant, currentInstant) >= 0;
  const nextAt = quoteTime(incoming);
  const currentAt = quoteTime(current);
  return nextAt !== null && currentAt !== null && nextAt >= currentAt;
}

function sameQuoteTime(current: string | null | undefined, incoming: string): boolean {
  if (current === incoming) return true;
  const time = instantKey(incoming);
  return time !== null && zonedQuoteTime(current) !== null && instantKey(current) === time;
}

function updateQuoteRows<T extends Pick<TerminalRow, 'security_code' | 'quote' | 'data_status' | 'data_as_of'>>(
  rows: T[], freshness: QuoteFreshnessOptions, patches?: ReadonlyMap<string, QuotePatch>, dataAsOf?: string,
): T[] {
  const blockTime = instantKey(dataAsOf);
  let changed = false;
  const nextRows = rows.map((row) => {
    const patch = patches?.get(row.security_code);
    if (patches && (!patch || !isAtLeastAsNew(patch.t, row.quote?.t))) return row;
    let next = row;
    if (patch) {
      const { price, change_pct, amount, t } = patch;
      const quote = row.quote;
      const sameQuote = quote != null && sameQuoteTime(quote.t, t)
        && quote.price === price && quote.change_pct === change_pct && quote.amount === amount;
      const timeChanged = blockTime !== null && blockTime !== instantKey(row.data_as_of);
      if (!sameQuote || timeChanged) {
        next = {
          ...row,
          quote: sameQuote ? quote : { price, change_pct, amount, t },
          ...(timeChanged ? { data_as_of: dataAsOf } : {}),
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
  qc.setQueriesData<TerminalResponse>({ queryKey: ['terminal'] }, (old) => {
    if (!old) return undefined;
    const rows = updateQuoteRows(old.rows, quoteFreshnessAt(qc, old), patches, dataAsOf);
    return rows === old.rows ? undefined : { ...old, rows };
  });
  qc.setQueryData<TodayResponse>(['today'], (old) => {
    if (!old) return undefined;
    const items = updateQuoteRows(old.focus.items, quoteFreshnessAt(qc, old), patches, dataAsOf);
    return items === old.focus.items ? undefined : { ...old, focus: { ...old.focus, items } };
  });
}

function latestAggregateSnapshot(qc: QueryClient): TerminalResponse | TodayResponse | undefined {
  let latest: TerminalResponse | TodayResponse | undefined;
  let latestAt = -Infinity;
  const snapshots = qc.getQueriesData<TerminalResponse | TodayResponse>({ predicate: ({ queryKey }) => AGGREGATES.some(([key]) => key === queryKey[0]) });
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

export function applyStreamEvent(qc: QueryClient, e: ParsedStreamEvent) {
  switch (e.type) {
    case 'heartbeat': {
      const heartbeat = e.data as unknown;
      if (!isRecord(heartbeat) || !own(heartbeat, 'at') || zonedQuoteTime(heartbeat.at) === null || !advanceQuoteObservation(qc, heartbeat.at)) return;
      updateAggregateQuotes(qc);
      refreshDueTerminalSessions(qc, heartbeat.at);
      const freshness = individualQuoteFreshness(qc);
      if (!freshness) return;
      qc.setQueriesData<QuoteItem | null>({ queryKey: ['quotes'] }, (old) => {
        if (!old) return undefined;
        const next = withQuoteFreshness(old, old.t, freshness);
        return next === old ? undefined : next;
      });
      return;
    }
    case 'quote': {
      const d = e.data as unknown;
      if (!isRecord(d) || !own(d, 'items') || !Array.isArray(d.items) || !own(d, 'data_as_of') || typeof d.data_as_of !== 'string') return;
      const dataAsOf = d.data_as_of;
      const blockTime = zonedQuoteTime(dataAsOf) === null ? null : instantKey(dataAsOf);
      const updates = d.items.map(quotePatch).filter((q): q is QuoteUpdate => q !== null);
      const byCode = new Map<string, QuotePatch>();
      for (const update of updates) {
        const previous = byCode.get(update.code);
        if (!previous || isAtLeastAsNew(update.patch.t, previous.t)) byCode.set(update.code, update.patch);
      }
      if (!byCode.size) return;
      // 块时点无效时只接收合格的项，不改缓存截至。
      updateAggregateQuotes(qc, byCode, blockTime === null ? undefined : dataAsOf);
      const freshness = individualQuoteFreshness(qc);
      for (const [code, patch] of byCode) {
        const key = ['quotes', code] as const;
        if (!qc.getQueryData(key)) continue;
        qc.setQueryData<QuoteItem>(key, (old) => {
          if (!old || !isAtLeastAsNew(patch.t, old.t)) return undefined;
          const sameTime = blockTime === null || dataAsOf === old.data_as_of || blockTime === instantKey(old.data_as_of);
          const unchanged = sameTime && sameQuoteTime(old.t, patch.t) && old.name === patch.name
            && old.price === patch.price && old.change_pct === patch.change_pct && old.amount === patch.amount;
          const next = unchanged ? old : { ...old, ...patch, data_as_of: sameTime ? old.data_as_of : dataAsOf };
          const result = freshness ? withQuoteFreshness(next, patch.t, freshness) : next;
          return result === old ? undefined : result;
        });
      }
      return;
    }
    case 'suggestion': {
      const d = e.data as StreamEventMap['suggestion'];
      qc.setQueriesData<TerminalResponse>({ queryKey: ['terminal'] }, (old) => {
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
      if ((e.data as StreamEventMap['data_status'] | null)?.dataset === 'daily_bars') restartAggregateReads(qc);
      else inv(qc, ...AGGREGATES);
      return;
    case 'data_licence':
      // Me.data_licence_status 驱动全站证书横幅；['me'] 前缀同时覆盖 /me/data-licence
      inv(qc, ['me']);
      return;
    default:
      return;
  }
}

export function cancelNotificationRecovery(qc: QueryClient) {
  for (const queryKey of [nk.reset, nk.catchup, nk.catchupCount]) void qc.cancelQueries({ queryKey, exact: true });
}

async function revalidateAfterPendingReset(qc: QueryClient, isCurrent: () => boolean) {
  let pending;
  while ((pending = pendingAggregateResets.get(qc))) {
    await pending;
    if (!isCurrent()) return;
  }
  inv(qc, ...AGGREGATES);
}

/** 断线重连成功后：可能错过了超出服务端 10 分钟保留期的事件，未读数与聚合视图各补拉一次 */
export async function resyncAfterReconnect(qc: QueryClient, full = false, isCurrent = () => true) {
  if (full) {
    restartAggregateReads(qc, true);
  } else {
    void revalidateAfterPendingReset(qc, isCurrent);
  }
  const listKey = full ? nk.reset : nk.catchup;
  void qc.cancelQueries({ queryKey: listKey, exact: true });
  void qc.cancelQueries({ queryKey: nk.catchupCount, exact: true });
  inv(qc, nk.all);
  const [rows, count] = await Promise.all([
    qc.fetchQuery({ queryKey: listKey, queryFn: ({ signal }) => readUnreadNotifications(signal, full), staleTime: 0, retry: false }),
    // 独立于活动计数查询：实时事件会取消/替代其refetch，不应误把正常取消当补读失败。
    qc.fetchQuery({ queryKey: nk.catchupCount, queryFn: ({ signal }) => apiGet<{ count: number }>('/notifications/unread-count', undefined, signal), staleTime: 0, retry: false }),
  ]);
  if (!isCurrent()) return;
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
