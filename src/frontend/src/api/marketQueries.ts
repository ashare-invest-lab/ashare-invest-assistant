import { useCallback, useEffect, useMemo } from 'react';
import { hashKey, keepPreviousData, replaceEqualDeep, useInfiniteQuery, useQuery, useQueryClient, type InfiniteData, type Query, type QueryClient, type QueryKey } from '@tanstack/react-query';
import { apiGet } from './client';
import { useCursorPages } from '../lib/cursorPaging';
import { isTrustedEventTime } from '../app/streamEventTime';
import { closeEvidenceCleared, forgetClearedEvidence, hasLicenceGap, markNextQuoteWrite } from '../lib/individualQuote';
import { compareNotificationTime } from '../lib/notifications';
import { isQuoteDecimal, quoteDecimalsEqual } from '../lib/quoteDecimal';
import { zonedQuoteTime } from '../lib/quoteDisplay';
import { cachedQuoteWins, hasCloseEvidence, sameQuote, sameQuoteTime } from '../lib/quoteIdentity';
import { CODE_RE } from '../lib/securityCode';
import type { BarAdjust, BarFreq, SectorSort } from './enums';
import type { Bar, BarsResponse, MarketOverview, QuoteItem } from './types';
import type {
  Announcement, AnnouncementsResponse, FactorsResponse, FinancialsResponse, FundFlowsResponse, SecurityProfile, SecuritySearchResponse, SectorFlowsResponse, SectorKind,
} from './marketTypes';

const enc = encodeURIComponent;
export { CODE_RE } from '../lib/securityCode';

export const mk = {
  profile: (code: string) => ['security', code] as const,
  quote: (code: string) => ['quotes', code] as const,
  bars: (code: string, freq: BarFreq, adjust: BarAdjust, limit: number) => ['bars', code, freq, adjust, limit] as const,
  barsWindow: (code: string, freq: BarFreq, adjust: BarAdjust, pageSize: number) => ['bars', code, freq, adjust, `window:${pageSize}`] as const,
  financials: (code: string) => ['financials', code] as const,
  fundFlows: (code: string, days: number) => ['fund-flows', code, days] as const,
  factors: (code: string) => ['factors', code] as const,
  announcements: (code: string) => ['announcements', code] as const,
  overview: ['market-overview'] as const,
  sectors: (kind: SectorKind, sort: SectorSort) => ['sector-flows', kind, sort] as const,
  search: (q: string) => ['securities-search', q] as const,
};

const opt = (code: string | undefined) => !!code && CODE_RE.test(code);

/** 契约 §7.3 GET /securities/{code}（v0.2.7 SecurityProfile） */
export const useSecurityProfile = (code: string | undefined) =>
  useQuery({
    queryKey: mk.profile(code ?? ''),
    queryFn: ({ signal }) => apiGet<SecurityProfile>(`/securities/${enc(code!)}`, undefined, signal),
    enabled: opt(code),
  });

/** 未验证：/quotes 的轮询间隔暂沿用 15 秒，§8 不规定 /quotes 的间隔。 */
const QUOTE_POLL_INTERVAL_MS_UNVERIFIED = 15_000;

function isEmptyMarketQuote(item: QuoteItem) {
  return item.data_status === 'unavailable' && item.price === null && item.change_pct === null
    && item.volume === null && item.amount === null && item.t === null && item.data_as_of === null
    && item.gaps?.some(gap => gap.key === 'quotes' && (gap.reason === 'no_source' || gap.reason === 'not_yet_published'));
}

function mergeQuote(current: QuoteItem | null | undefined, incoming: QuoteItem | null,
  read?: QuoteRequest, cleared = false,
) {
  const revalidated = read?.revalidated === true;
  if (current && hasLicenceGap(current)) {
    if (!revalidated) return incoming;
    // 304 复用的实体可能缺码。已有许可缺口仍须清空 SSE 写入的六字段。
    const baseline = incoming && hasLicenceGap(incoming) ? incoming : current;
    return { ...baseline, price: null, change_pct: null, volume: null, amount: null, t: null, data_as_of: null,
      data_status: current.data_status, gaps: current.gaps };
  }
  if (revalidated && !incoming) return current ?? null;
  if (revalidated && current === null) return null;
  if (!current || !incoming) return incoming;
  if (hasLicenceGap(incoming)) return incoming;
  if (revalidated && isEmptyMarketQuote(incoming)) return current;
  const streamChanged = read && streamRevisions.get(read.query) !== read.streamRevision;
  const strictlyNewer = current.t && incoming.t && zonedQuoteTime(current.t) !== null && zonedQuoteTime(incoming.t) !== null
    && compareNotificationTime(current.t, incoming.t) > 0;
  if (read && !revalidated && current.data_status === 'unavailable') {
    // 已采纳的 SSE 空价在请求发起前也能遮蔽严格更早的报价。
    if (strictlyNewer && current.price === null && streamEmptyTimes.get(read.query) === current.t) return current;
    // 同刻更正仍须在本次请求期间发生。
    if (!streamChanged || zonedQuoteTime(current.t) === null
      || (current.price !== null && (typeof current.price !== 'string' || !isQuoteDecimal(current.price)))) return incoming;
  }
  if (revalidated && current.t !== null && incoming.t !== null) {
    // 自动进位或不可解析的时点无法凭 304 恢复收盘证据。
    if (!isTrustedEventTime(incoming.t, Infinity)) return current;
    if (!isTrustedEventTime(current.t, Infinity)) return incoming;
    if (compareNotificationTime(current.t, incoming.t) === 0) {
      return quoteDecimalsEqual(current, incoming) && hasCloseEvidence(incoming) && !hasCloseEvidence(current)
        ? incoming : current;
    }
  }
  // 请求开始后的传输更正优先于同刻旧快照。直接投影的无号变价仍可由带证 200 确认。
  const restoresClose = !streamChanged && cleared && hasCloseEvidence(incoming) && sameQuoteTime(current.t, incoming.t);
  if (read && !revalidated && incoming.t && !restoresClose
    && (streamChanged || (current !== read.before && (!read.before || !sameQuote(current, read.before))))
    && cachedQuoteWins(current, incoming)) return current;
  return strictlyNewer ? current : incoming;
}

// 每个 HTTP 结果有独立对象身份，包括预选为空的结果。只有最终胜方进入报价缓存。
type QuoteCandidate = QuoteItem | { quote: null };
interface QuoteRequest {
  client: QueryClient;
  query: Query;
  streamRevision: symbol | undefined;
  signal: AbortSignal;
  item: QuoteItem | null;
  before: QuoteItem | null | undefined;
  revalidated: boolean;
}

const streamRevisions = new WeakMap<Query, symbol>();
const streamEmptyTimes = new WeakMap<Query, string>();

export function recordStreamQuoteChange(query: Query, quote: { price: string | null; t: string }, canRevise: boolean) {
  if (canRevise) streamRevisions.set(query, Symbol());
  if (quote.price === null) streamEmptyTimes.set(query, quote.t);
  else streamEmptyTimes.delete(query);
}

const quoteRequests = new WeakMap<QuoteCandidate, QuoteRequest>();

/** 契约 §7.3 /quotes。请求进行中 SSE 仍可写入，在提交时重新择侧。 */
export function useQuote(code: string | undefined) {
  const client = useQueryClient();
  const key = mk.quote(code ?? '');
  return useQuery<QuoteCandidate, Error, QuoteItem | null>({
    queryKey: key,
    queryFn: async ({ client, queryKey, signal }) => {
      const query = client.getQueryCache().find({ queryKey, exact: true })!;
      const before = query.state.data as QuoteItem | null | undefined;
      const streamRevision = streamRevisions.get(query);
      let revalidated = false;
      const { items } = await apiGet<{ items: QuoteItem[] }>('/quotes', { codes: code }, signal,
        res => { revalidated = res.status === 304; });
      signal.throwIfAborted();
      const item = items.find(row => row.security_code === code) ?? null;
      const current = client.getQueryData<QuoteItem | null>(queryKey);
      const request = { client, query, signal, item, before, streamRevision, revalidated };
      const preview = mergeQuote(current, item, request, closeEvidenceCleared(client, query));
      const candidate = preview ? { ...preview } : { quote: null };
      quoteRequests.set(candidate, request);
      return candidate;
    },
    structuralSharing: (previous, incoming) => {
      const current = previous as QuoteItem | null | undefined;
      const candidate = incoming as QuoteCandidate | null;
      const query = client.getQueryCache().find({ queryKey: key, exact: true });
      const request = candidate && quoteRequests.get(candidate);
      const cleared = closeEvidenceCleared(client, query);
      let winner;
      if (request && request.client === client && request.query === query) {
        quoteRequests.delete(candidate);
        winner = request.signal.aborted ? current : mergeQuote(current, request.item, request, cleared);
      } else {
        // 手动清空、普通报价及 SSE 都没有本次 HTTP 的仲裁权限。
        const item = candidate && 'security_code' in candidate ? candidate : null;
        winner = mergeQuote(current, item);
      }
      if (!query) return winner;
      if (winner === current) {
        if (cleared) markNextQuoteWrite(client, query);
        return current;
      }
      // SSE 会在进入此回调前为本次写入打标。只有 HTTP 胜出或清空才主动清标。
      if (request?.query === query || !winner) {
        forgetClearedEvidence(query);
        streamEmptyTimes.delete(query);
      }
      return cleared ? winner : replaceEqualDeep(current, winner);
    },
    enabled: opt(code),
    refetchInterval: QUOTE_POLL_INTERVAL_MS_UNVERIFIED,
  });
}

/**
 * v0.2.7 §5.1 adjust_as_of：同一证券、同一复权方式的基准日变了（除权除息后重算），之前缓存的日/周 K 价格口径已不一致，
 * 丢弃这些缓存（当前这次请求除外），让它们下次使用时重新拉取。返回是否发生了变化。
 */
export function syncAdjustAsOf(
  qc: QueryClient, code: string, adjust: BarAdjust, freq: BarFreq, limit: number, asOf: string | null, self?: QueryKey,
): boolean {
  if (adjust === 'none' || asOf === null) return false;
  let changed = false;
  const selfHash = self ? hashKey(self) : null;
  for (const q of qc.getQueryCache().findAll({ queryKey: ['bars', code] })) {
    const [, , f, a, l] = q.queryKey as ReturnType<typeof mk.bars>;
    // 窗口加载（T-F21）的缓存是 InfiniteData：取最新一页（pages[0]）的基准日
    const data = q.state.data as BarsResponse | InfiniteData<BarsResponse> | undefined;
    const prev = data && 'pages' in data ? data.pages[0]?.adjust_as_of : data?.adjust_as_of;
    const isSelf = selfHash ? q.queryHash === selfHash : f === freq && l === limit;
    if (a !== adjust || isSelf || !prev || prev === asOf) continue;
    changed = true;
    qc.removeQueries({ queryKey: q.queryKey, exact: true });
  }
  return changed;
}

/** 窗口内各页合并为升序 K 线（pages[0] 是最新一页，后面依次更早）；按 t 去重 */
export function mergeBarPages(pages: readonly BarsResponse[]): Bar[] {
  const out: Bar[] = [];
  const seen = new Set<string>();
  for (let i = pages.length - 1; i >= 0; i--) {
    for (const b of pages[i].items) {
      if (seen.has(b.t)) continue;
      seen.add(b.t);
      out.push(b);
    }
  }
  return out.sort((x, y) => (x.t < y.t ? -1 : x.t > y.t ? 1 : 0));
}

/** 只保留与最新一页复权基准日一致的页（更早的页基准日不同 → 口径不一致，不能拼接） */
export function consistentPages(pages: readonly BarsResponse[]): BarsResponse[] {
  if (pages.length === 0) return [];
  const base = pages[0].adjust_as_of;
  const out: BarsResponse[] = [];
  for (const p of pages) {
    if (p.adjust !== pages[0].adjust || p.adjust_as_of !== base) break;
    out.push(p);
  }
  return out;
}

/**
 * T-F21 K 线窗口加载（契约 §7.3 bars `before` + `limit`，§6.2 周 K 同规则）：
 * 先取最近 `pageSize` 根；图表向左拖到窗口边缘（或点“更早”）时用上一页的 `next_before` 取更早一页，拼在左侧。
 * `next_before=null` 表示已到最早。v0.2.7：翻页时发现 `adjust_as_of` 与已缓存的不同 → 丢弃整个窗口，从最新一页重新加载。
 */
function useAdjustedBarsWindow(code: string | undefined, freq: Exclude<BarFreq, '1m'>, adjust: BarAdjust, pageSize: number, opts: { keepPrevious?: boolean; enabled?: boolean } = {}) {
  const qc = useQueryClient();
  const key = mk.barsWindow(code ?? '', freq, adjust, pageSize);
  const query = useInfiniteQuery({
    queryKey: key,
    initialPageParam: null as string | null,
    queryFn: async ({ signal, pageParam }) => {
      const res = await apiGet<BarsResponse>(`/securities/${enc(code!)}/bars`, { freq, adjust, limit: pageSize, before: pageParam }, signal);
      if (pageParam === null) syncAdjustAsOf(qc, code!, adjust, freq, pageSize, res.adjust_as_of, key);
      return res;
    },
    getNextPageParam: (last) => last.next_before ?? undefined,
    enabled: (opts.enabled ?? true) && opt(code),
    placeholderData: opts.keepPrevious ? (prev, prevQuery) => (prevQuery?.queryKey[1] === code ? prev : undefined) : undefined,
  });
  const pages = query.data?.pages;
  const good = useMemo(() => consistentPages(pages ?? []), [pages]);
  const stale = !!pages && good.length < pages.length;
  // 更早一页的基准日与最新一页不同：整窗重载（resetQueries 只会重取第一页）
  useEffect(() => {
    if (stale) void qc.resetQueries({ queryKey: key, exact: true });
    // key 由 code/freq/adjust/pageSize 决定，已在依赖里
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stale, qc, code, freq, adjust, pageSize]);
  const bars = useMemo(() => mergeBarPages(good), [good]);
  const { hasNextPage, isFetching, fetchNextPage } = query;
  const { isFetchNextPageError } = query;
  /**
   * 取更早一页；正在请求时不重复发（fetchNextPage 默认会取消进行中的请求）。
   * 拖动触发的自动加载在上次失败后不再自动重试（避免每次拖动都打请求），由“重试”按钮传 force。
   */
  const loadOlder = useCallback((force = false) => {
    if (hasNextPage && !isFetching && (force || !isFetchNextPageError)) void fetchNextPage({ cancelRefetch: false });
  }, [hasNextPage, isFetching, isFetchNextPageError, fetchNextPage]);
  const loadOlderAuto = useCallback(() => loadOlder(false), [loadOlder]);
  return { ...query, first: good[0], bars, loadOlder, loadOlderAuto, reachedStart: !!pages && !hasNextPage };
}

/** 仅明确的日K qfq 无来源空响应允许回落；HTTP错误、pending与正常空窗均保持原结果。 */
export function dailyQfqUnavailable(res: BarsResponse | undefined): boolean {
  return !!res && res.freq === 'd' && res.adjust === 'qfq' && res.items.length === 0
    && res.data_status === 'unavailable' && res.gaps.some((gap) => gap.key === 'bars' && gap.reason === 'no_source');
}

/** qfq 与 none 使用独立缓存及游标；回落后只消费 none 窗口，不拼接两个价格口径。 */
export function useBarsWindow(code: string | undefined, freq: Exclude<BarFreq, '1m'>, pageSize: number, opts: { keepPrevious?: boolean; enabled?: boolean; adjust?: BarAdjust } = {}) {
  const forceNone = opts.adjust === 'none';
  const qfq = useAdjustedBarsWindow(code, freq, 'qfq', pageSize, {
    ...opts,
    enabled: !forceNone && (opts.enabled ?? true),
  });
  const fallbackToNone = !forceNone && freq === 'd' && !qfq.isPlaceholderData && !qfq.isError && dailyQfqUnavailable(qfq.first);
  const none = useAdjustedBarsWindow(code, freq, 'none', pageSize, {
    keepPrevious: opts.keepPrevious,
    enabled: (opts.enabled ?? true) && (forceNone || fallbackToNone),
  });
  const useNone = forceNone || fallbackToNone;
  return { ...(useNone ? none : qfq), fallbackToNone };
}

/** 契约 §7.3 /securities/{code}/bars；日/周默认前复权，1m 只能不复权 */
export const useBarsOf = (code: string | undefined, freq: BarFreq, limit: number, opts: { keepPrevious?: boolean; enabled?: boolean } = {}) => {
  const adjust: BarAdjust = freq === '1m' ? 'none' : 'qfq';
  const qc = useQueryClient();
  return useQuery({
    queryKey: mk.bars(code ?? '', freq, adjust, limit),
    queryFn: async ({ signal }) => {
      const res = await apiGet<BarsResponse>(`/securities/${enc(code!)}/bars`, { freq, adjust, limit }, signal);
      syncAdjustAsOf(qc, code!, adjust, freq, limit, res.adjust_as_of);
      return res;
    },
    // enabled=false 时同一 key 的缓存仍返回，只是不请求、不轮询（T-F21：切到别的周期时分时停止轮询）
    enabled: (opts.enabled ?? true) && opt(code),
    // 评审 T-F22a m17：同一证券切换周期时保留旧图；换证券时不沿用（key 第二段是证券代码）
    // v0.2.7：复权基准日不同的旧图不能当占位（价格口径不同）——由 syncAdjustAsOf 清掉旧缓存后自然不再沿用
    placeholderData: opts.keepPrevious ? (prev, prevQuery) => (prevQuery?.queryKey[1] === code ? prev : undefined) : undefined,
    refetchInterval: freq === '1m' ? 60_000 : false,
  });
};

/** 契约 §7.3 GET /securities/{code}/financials（默认 8 期） */
export const useFinancials = (code: string | undefined, enabled = true) =>
  useQuery({
    queryKey: mk.financials(code ?? ''),
    queryFn: ({ signal }) => apiGet<FinancialsResponse>(`/securities/${enc(code!)}/financials`, { limit: 8 }, signal),
    enabled: enabled && opt(code),
  });

/** 契约 §7.3 GET /securities/{code}/fund-flows（days 默认 60，最大 250） */
export const useFundFlows = (code: string | undefined, days = 60, enabled = true) =>
  useQuery({
    queryKey: mk.fundFlows(code ?? '', days),
    queryFn: ({ signal }) => apiGet<FundFlowsResponse>(`/securities/${enc(code!)}/fund-flows`, { days }, signal),
    enabled: enabled && opt(code),
  });

/** 契约 §7.3 GET /securities/{code}/factors */
export const useFactors = (code: string | undefined, enabled = true) =>
  useQuery({
    queryKey: mk.factors(code ?? ''),
    queryFn: ({ signal }) => apiGet<FactorsResponse>(`/securities/${enc(code!)}/factors`, undefined, signal),
    enabled: enabled && opt(code),
  });

/** 契约 §7.3 GET /securities/{code}/announcements（§1.2 游标分页；首屏 30 条，“加载更多”取更早的，T-F21） */
const announcementId = (a: Announcement) => a.id;
export const useAnnouncements = (code: string | undefined, enabled = true) =>
  useCursorPages<Announcement, AnnouncementsResponse>({
    queryKey: mk.announcements(code ?? ''), path: `/securities/${enc(code ?? '')}/announcements`, limit: 30, enabled: enabled && opt(code), idOf: announcementId,
  });

/** 契约 §7.3 /market/overview（最小结构） */
export const useMarketOverview = () =>
  useQuery({
    queryKey: mk.overview,
    queryFn: ({ signal }) => apiGet<MarketOverview>('/market/overview', undefined, signal),
    refetchOnWindowFocus: true,
    refetchInterval: 15_000,
    placeholderData: keepPreviousData,
  });

/** 契约 §7.3 GET /market/sector-flows（v0.2.7：盘后数据，每日更新一次，不轮询；弱 ETag） */
export const useSectorFlows = (kind: SectorKind, sort: SectorSort = 'main_net_desc') =>
  useQuery({
    queryKey: mk.sectors(kind, sort),
    queryFn: ({ signal }) => apiGet<SectorFlowsResponse>('/market/sector-flows', { kind, sort, limit: 20 }, signal),
    staleTime: 10 * 60_000,
  });

/** 契约 §7.3：q 归一化（NFKC、去空白）后长度 1–20，超出服务端返回 400；前端先拦下，不发请求 */
export const SEARCH_Q_MAX = 20;
export const searchQLength = (raw: string) => raw.normalize('NFKC').replace(/\s+/g, '').length;

/**
 * 契约 §7.3 GET /securities/search（v0.2.7；不分页，默认 stock,cdr,etf，最多 20 条；/securities?q= 只是旧别名）。
 * v0.2.9 #41：响应 `Cache-Control: private, no-store` → staleTime 0（不当作新鲜缓存复用），不写本地存储；
 * 429 不自动重试（shouldRetry 不重试 4xx），由调用方按 retry_after_s 暂停（paused）。
 */
export const useSecuritySearch = (raw: string, opts: { paused?: boolean } = {}) => {
  // 评审 T-F22a m13：queryKey 与请求参数都用去空格后的 q
  const q = raw.trim();
  return useQuery({
    queryKey: mk.search(q),
    queryFn: ({ signal }) => apiGet<SecuritySearchResponse>('/securities/search', { q, limit: 20 }, signal),
    enabled: q.length > 0 && searchQLength(q) <= SEARCH_Q_MAX && !opts.paused,
    staleTime: 0,
    refetchOnWindowFocus: false,
  });
};
