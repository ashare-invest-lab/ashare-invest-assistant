import { isTrustedEventTime } from './streamEventTime';
import { aggregateSource, clearAggregateProjections, rememberAggregateQuote, recordAggregateSource, projectedAsOf, projectWinningQuote, hasLicenceGap, restBlocksQuote, type Aggregate } from '../api/aggregateQuoteSource';
import { sameQuote, sameQuoteTime } from '../lib/quoteIdentity';
import { sessionGeneration } from './queryClient';
import { apiGet, clearEtagCache } from '../api/client';
import { ENUMS } from '../api/enums';
import { nk, readUnreadNotifications } from '../api/notificationQueries';
import { compareNotificationTime, isNotificationInput, latestNotifications, projectNotification, notificationVersion, rememberNotificationVersions } from '../lib/notifications';
/**
 * 把 §8 SSE 事件落到 TanStack Query 缓存（T-F14）。原则：
 * - 能直接就地更新的（quote 的行情、suggestion 的摘要）先就地改，避免整页重拉；
 * - 其余一律按查询键前缀失效，由各页面按需重拉（失效不会请求没有挂载的查询）；
 * - 未知事件类型忽略（契约后续加事件时前端不报错）；data 不是合法 JSON 的事件丢弃。
 */
import type { InfiniteData, QueryClient, QueryKey } from '@tanstack/react-query';
import type {
  CachedTerminalQuote, CachedTerminalResponse, CachedTerminalRow, CachedTodayResponse, Decimal,
  Notification, Paged, QuoteItem, TerminalResponse, TerminalRow,
} from '../api/types';
import { isResumeId, isStreamReset, isStreamEventType, type StreamEventMap, type StreamEventType } from '../api/streamTypes';
import type { SseMessage } from '../lib/sseParser';
import { recordStreamQuoteChange } from '../api/marketQueries';
import { carryStreamEvidence } from '../lib/individualQuote';
import { isQuoteDecimal, quoteDecimalsEqual } from '../lib/quoteDecimal';
import { advanceQuoteObservation, isValidStaleThreshold, quoteFreshnessAt, quoteTime, withQuoteFreshness, zonedQuoteTime, type QuoteFreshnessOptions } from '../lib/quoteDisplay';
import { refreshDueTerminalSessions } from '../lib/terminalSessionCheck';

export interface ParsedStreamEvent<K extends StreamEventType = StreamEventType> { id: string | null; type: K; data: StreamEventMap[K] }

export function parseStreamMessage(m: SseMessage): ParsedStreamEvent | null {
  if (!isStreamEventType(m.event)) return null;
  try {
    const raw: unknown = JSON.parse(m.data);
    if (!isRecord(raw) || (m.id !== null && !isResumeId(m.id))) return null;
    if (m.event === 'data_status' && (!isRecord(raw) || typeof raw.dataset !== 'string' || !raw.dataset
      || !ENUMS.data_status.some(status => status === raw.data_status)
      || (raw.data_as_of !== null && zonedQuoteTime(raw.data_as_of) === null))) return null;
    // 以下载荷至少要包含用于投影或选择失效查询的业务字段。
    if (m.event === 'report' && (typeof raw.date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(raw.date)
      || zonedQuoteTime(raw.date + 'T00:00:00Z') === null)) return null;
    if (m.event === 'suggestion' && (typeof raw.security_code !== 'string' || !isRecord(raw.summary)
      || typeof raw.summary.id !== 'string' || !Array.isArray(raw.summary.actions))) return null;
    const identifier = { candidate_signal: 'id', reason_released: 'signal_id', plan_draft_ready: 'plan_draft_id',
      plan_triggered: 'plan_id', signal: 'signal_event_id', data_licence: 'status' } as const;
    if (Object.hasOwn(identifier, m.event)) {
      const value = raw[identifier[m.event as keyof typeof identifier]];
      if (typeof value !== 'string' || !value) return null;
    }
    if (m.event === 'reset' && !isStreamReset(raw)) return null;
    if (m.event === 'notification' && !isNotificationInput(raw)) return null;
    const data = m.event === 'notification' && isNotificationInput(raw) ? projectNotification(raw) : raw;
    return { id: m.id, type: m.event, data: data as StreamEventMap[StreamEventType] };
  } catch {
    return null;
  }
}

/** 首页与终端都是聚合视图：多数业务事件都会让它们变化（ETag 未变时服务端回 304，代价很小） */
const AGGREGATES: QueryKey[] = [['terminal'], ['today']];
const pendingAggregateResets = new WeakMap<QueryClient, { generation: number; done: Promise<void> }>();

function pendingAggregateReset(qc: QueryClient) {
  const reset = pendingAggregateResets.get(qc);
  return reset?.generation === sessionGeneration(qc) ? reset.done : undefined;
}

function restartAggregateReads(qc: QueryClient, reset = false) {
  const full = reset || pendingAggregateReset(qc) !== undefined;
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
      if (pendingAggregateResets.get(qc)?.done === run) pendingAggregateResets.delete(qc);
    });
    pendingAggregateResets.set(qc, { generation: sessionGeneration(qc), done: run });
  }
}

const inv = (qc: QueryClient, ...keys: QueryKey[]) => {
  // reset 尚未收齐两页时，业务通知触发的聚合读也要接续该次全量恢复。
  const pending = pendingAggregateReset(qc) !== undefined;
  let restart = false;
  for (const queryKey of keys) {
    if (pending && AGGREGATES.some(([name]) => queryKey[0] === name)) restart = true;
    else void qc.invalidateQueries({ queryKey });
  }
  if (restart) restartAggregateReads(qc);
};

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
type QuoteValues = Pick<QuoteItem, 'price' | 'change_pct' | 'amount' | 't'>;
type CachedAggregate = CachedTerminalResponse | CachedTodayResponse;

function isNullableQuoteDecimal(value: unknown): value is Decimal | null {
  return value === null || (typeof value === 'string' && isQuoteDecimal(value));
}

function quotePatch(value: unknown, nowMs: number): QuoteUpdate | null {
  if (!isRecord(value) || !['security_code', 'name', 'price', 'change_pct', 'amount', 't'].every((key) => own(value, key))) return null;
  const { security_code, name, price, change_pct, amount, t } = value;
  if (typeof security_code !== 'string' || !security_code.trim() || typeof name !== 'string' || !name.trim()) return null;
  if (!isNullableQuoteDecimal(price)) return null;
  if (!isNullableQuoteDecimal(change_pct) || !isNullableQuoteDecimal(amount) || !isTrustedEventTime(t, nowMs)) return null;
  return { code: security_code, patch: { name, price, change_pct, amount, t } };
}

/** SSE 可以重放旧帧。项级 t 倒退时保留缓存中的较新行情。 */
function isAtLeastAsNew(incoming: string, current: string | null | undefined): boolean {
  return !current || (zonedQuoteTime(current) === null ? incoming >= current : compareNotificationTime(incoming, current) >= 0);
}

function isQuoteReplay(current: QuoteValues, patch: QuotePatch): boolean {
  // 旧缓存缺键仍须写入显式 null；重复的空价按瞬时及幅额判定。
  if ((patch.change_pct === null && current.change_pct === undefined)
    || (patch.amount === null && current.amount === undefined)) return false;
  if (patch.price === null && current.price === null) {
    return sameQuote({ ...current, price: '0' }, { ...patch, price: '0' });
  }
  return sameQuote(current, patch);
}

function keepsCloseEvidence(current: QuoteValues, patch: QuotePatch): boolean {
  // 实际清空幅额时，收盘证据只适用于同一项级 t 原串。
  return patch.price !== null && current.t === patch.t && quoteDecimalsEqual(current, {
    price: patch.price,
    change_pct: patch.change_pct ?? current.change_pct,
    amount: patch.amount ?? current.amount,
  });
}

function hasCloseEvidenceFields(quote: CloseEvidence): boolean {
  return Object.hasOwn(quote, 'closing_snapshot_at') || Object.hasOwn(quote, 'formal_close_at');
}

type CachedQuoteRow = Pick<CachedTerminalRow, 'security_code' | 'quote' | 'data_status' | 'data_as_of' | 'suggestion'>;
type HttpQuoteRow = Pick<TerminalRow, keyof CachedQuoteRow>;

function updateQuoteRows<T extends CachedQuoteRow>(
  qc: QueryClient, key: QueryKey, rows: T[], freshness: QuoteFreshnessOptions, snapshot: Aggregate, source: ReturnType<typeof aggregateSource>,
  patches?: ReadonlyMap<string, QuotePatch>, canCorrect = false, accepted?: Set<string>, directUnnumbered = false,
): T[] {
  let changed = false;
  const nextRows = rows.map((row) => {
    const patch = patches?.get(row.security_code);
    if (patches && (!patch || hasLicenceGap(snapshot) || restBlocksQuote(source, row.security_code, patch.t) || !isAtLeastAsNew(patch.t, row.quote?.t))) return row;
    let next = row;
    if (patch) {
      const { price, change_pct, amount, t } = patch;
      const replay = row.quote && isQuoteReplay(row.quote, patch);
      if (!canCorrect && !replay && sameQuoteTime(row.quote?.t, t)) return row;
      accepted?.add(row.security_code);
      const previous = row.quote;
      const replaceOriginalTime = directUnnumbered && previous?.t !== t;
      const quote = replay && previous && !replaceOriginalTime && (price !== null || !hasCloseEvidenceFields(previous))
        ? previous
        : previous && keepsCloseEvidence(previous, patch)
          ? { ...previous, price, change_pct, amount }
          : { price, change_pct, amount, t };
      // ADJ-06 投影只用时点、数值等值比较与来源，候选记录原样保存报价字段。
      const projectedQuote = quote as NonNullable<TerminalRow['quote']>;
      next = projectWinningQuote(qc, key, snapshot, source, row as T & HttpQuoteRow, projectedQuote, { liveStream: true });
      rememberAggregateQuote(qc, key, source, row.security_code, projectedQuote, canCorrect);
    }
    if (freshness.now !== undefined) next = withQuoteFreshness(next, next.quote?.t, freshness);
    changed ||= next !== row;
    return next;
  });
  return changed ? nextRows : rows;
}

function updateAggregateQuotes(
  qc: QueryClient, patches?: ReadonlyMap<string, QuotePatch>, canCorrect = false, accepted?: Set<string>, directUnnumbered = false,
) {
  for (const [key, snapshot] of qc.getQueriesData<CachedAggregate>({
    predicate: query => AGGREGATES.some(([name]) => query.queryKey[0] === name),
  })) {
    if (!snapshot) continue;
    const options = quoteFreshnessAt(qc, snapshot);
    // 查询缓存可含空价。来源查找只看账户和交易日，未确认来源不建立正式终值。
    const sourceSnapshot = snapshot as Aggregate;
    const source = aggregateSource(qc, key, sourceSnapshot) ?? recordAggregateSource(qc, key, sourceSnapshot, false);
    if ('rows' in snapshot) {
      const rows = updateQuoteRows(qc, key, snapshot.rows, options, sourceSnapshot, source, patches, canCorrect, accepted, directUnnumbered);
      if (rows !== snapshot.rows) qc.setQueryData(key, { ...snapshot, rows });
    } else {
      const items = updateQuoteRows(qc, key, snapshot.focus.items, options, sourceSnapshot, source, patches, canCorrect, accepted, directUnnumbered);
      if (items !== snapshot.focus.items) qc.setQueryData(key, { ...snapshot, focus: { ...snapshot.focus, items } });
    }
  }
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

/** 将已经解析的事件直接投影。传输的 ID 校验统一在 parseStreamMessage。 */
export function applyStreamEvent(qc: QueryClient, e: ParsedStreamEvent, nowMs = Date.now()): void {
  projectStreamEvent(qc, e, nowMs);
}

function projectStreamEvent(qc: QueryClient, e: ParsedStreamEvent, nowMs: number,
  revisions?: Map<string, { t: string; id: bigint }>) {
  switch (e.type) {
    case 'heartbeat': {
      const heartbeat = e.data as unknown;
      if (!isRecord(heartbeat) || !own(heartbeat, 'at') || !isTrustedEventTime(heartbeat.at, nowMs) || !advanceQuoteObservation(qc, heartbeat.at)) return;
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
      if (!isRecord(d) || !own(d, 'items') || !Array.isArray(d.items) || !own(d, 'data_as_of')
          || !isTrustedEventTime(d.data_as_of, nowMs)) return false;
      const byCode = new Map<string, QuotePatch>();
      // 帧截至仅做入站校验。每行只采纳本项和同码建议的时点。
      for (const item of d.items) {
        const update = quotePatch(item, nowMs);
        if (!update) continue;
        const { code, patch } = update;
        if (isAtLeastAsNew(patch.t, byCode.get(code)?.t)) byCode.set(code, patch);
      }
      const id = revisions && e.id !== null ? BigInt(e.id) : null;
      for (const [code, patch] of byCode) {
        const prior = revisions?.get(code);
        if (prior && (compareNotificationTime(patch.t, prior.t) < 0
          || (sameQuoteTime(patch.t, prior.t) && (id === null || id <= prior.id)))) byCode.delete(code);
      }
      if (!byCode.size) return false;
      const accepted = new Set<string>();
      const directUnnumbered = !revisions && e.id === null;
      updateAggregateQuotes(qc, byCode, e.id !== null, accepted, directUnnumbered);
      const freshness = individualQuoteFreshness(qc);
      for (const [code, patch] of byCode) {
        const key = ['quotes', code] as const;
        const query = qc.getQueryCache().find({ queryKey: key, exact: true });
        if (!query?.state.data) continue;
        qc.setQueryData<CachedQuoteItem>(key, (old) => {
          if (!old || !isAtLeastAsNew(patch.t, old.t)) return undefined;
          const replay = isQuoteReplay(old, patch);
          // 只有传输入口持有续传序列，无号帧不能作为同刻更正。
          if (revisions && e.id === null && !replay && sameQuoteTime(old.t, patch.t)) return undefined;
          accepted.add(code);
          if (!replay) recordStreamQuoteChange(query, patch, !directUnnumbered);
          // 无号直接投影遇到时点原串变更时，换整组并清证。传输重发沿用原组。
          const replaceOriginalTime = directUnnumbered && old.t !== patch.t;
          const clearEvidence = replaceOriginalTime || patch.price === null || (!replay && !keepsCloseEvidence(old, patch));
          const next = { ...old, ...(!replay || replaceOriginalTime ? patch : { name: patch.name }) };
          if (!clearEvidence) next.t = old.t;
          next.data_as_of = next.t;
          const removed = clearEvidence && hasCloseEvidenceFields(old);
          if (clearEvidence) {
            delete next.closing_snapshot_at;
            delete next.formal_close_at;
            const { gaps } = next;
            if (Array.isArray(gaps) && gaps.some((gap) => gap?.key === 'quotes.close_pending')) {
              next.gaps = gaps.filter((gap) => gap?.key !== 'quotes.close_pending');
            }
          }
          carryStreamEvidence(qc, code, removed);
          return freshness && !hasCachedLicenceGap(old) ? withQuoteFreshness(next, next.t, freshness) : next;
        });
      }
      if (id !== null && revisions) {
        for (const code of accepted) revisions.set(code, { t: byCode.get(code)!.t, id });
      }
      return accepted.size > 0;
    }
    case 'suggestion': {
      const d = e.data as StreamEventMap['suggestion'];
      for (const [key, snapshot] of qc.getQueriesData<TerminalResponse>({ queryKey: ['terminal'] })) {
        if (!snapshot?.rows.some(row => row.security_code === d.security_code)) continue;
        const source = aggregateSource(qc, key, snapshot) ?? recordAggregateSource(qc, key, snapshot, false);
        const rows = snapshot.rows.map(row => {
          if (row.security_code !== d.security_code) return row;
          const next = { ...row, suggestion: d.summary };
          const baseline = source?.rows.get(row.security_code);
          const fallback = row.suggestion?.id === d.summary.id ? row.data_as_of
            : baseline?.suggestion?.id === d.summary.id ? baseline.data_as_of : null;
          return { ...next, data_as_of: projectedAsOf(qc, key, snapshot, source, next, next.quote?.t ?? null, fallback) };
        });
        qc.setQueryData(key, { ...snapshot, rows });
      }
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
      if (n.version <= notificationVersion(qc, n.id)) return false;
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

async function revalidateAfterPendingReset(qc: QueryClient, isCurrent: () => boolean, reconnect: boolean) {
  let pending;
  while ((pending = pendingAggregateReset(qc))) {
    await pending;
    if (!isCurrent()) return;
  }
  if (reconnect) restartAggregateReads(qc);
  else inv(qc, ...AGGREGATES);
}

/** 断线重连成功后：可能错过了超出服务端 10 分钟保留期的事件，未读数与聚合视图各补拉一次 */
export async function resyncAfterReconnect(qc: QueryClient, full = false, active = () => true, reconnect = true) {
  const session = sessionGeneration(qc);
  const isCurrent = () => active() && sessionGeneration(qc) === session;
  if (full) {
    restartAggregateReads(qc, true);
  } else {
    void revalidateAfterPendingReset(qc, isCurrent, reconnect);
  }
  const listKey = full ? nk.reset : nk.catchup;
  void qc.cancelQueries({ queryKey: listKey, exact: true });
  void qc.cancelQueries({ queryKey: nk.catchupCount, exact: true });
  const activeLists = qc.invalidateQueries({ queryKey: nk.all });
  const [rows, count] = await Promise.all([
    qc.fetchQuery({ queryKey: listKey, queryFn: ({ signal }) => readUnreadNotifications(signal, full), staleTime: 0, retry: false }),
    // 独立于活动计数查询：实时事件会取消/替代其refetch，不应误把正常取消当补读失败。
    qc.fetchQuery({ queryKey: nk.catchupCount, queryFn: ({ signal }) => apiGet<{ count: number }>('/notifications/unread-count', undefined, signal), staleTime: 0, retry: false }),
    activeLists,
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
  const revisions = new Map<string, { t: string; id: bigint }>();
  const generation = sessionGeneration(qc);
  return (message: SseMessage) => {
    if (sessionGeneration(qc) !== generation) return false;
    const e = parseStreamMessage(message); if (!e) return false;
    // 控制帧独立于业务事件号的去重。
    if (e.type === 'heartbeat') { applyStreamEvent(qc, e); return; }
    if (e.type === 'reset') {
      seen.clear();
      revisions.clear();
      clearAggregateProjections(qc);
      onReset?.(e.data as StreamEventMap['reset']);
      return;
    }
    if (e.id && seen.has(e.id)) return false;
    if (projectStreamEvent(qc, e, Date.now(), revisions) === false) return false;
    if (e.id) { seen.add(e.id); if (seen.size > STREAM_EVENT_DEDUP_LIMIT) { const first = seen.values().next().value; if (first) seen.delete(first); } }
    return true;
  };
}
