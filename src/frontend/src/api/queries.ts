import { clearSessionQueries, confirmedSessionUser, confirmSessionUser, sessionGeneration } from '../app/queryClient';
import { aggregateRows, aggregateSource, formalClose, hasLicenceGap, projectWinningQuote, snapshotCandidates, recordAggregateSource, restBlocksQuote, sameAggregateContext } from './aggregateQuoteSource';
import { fmtTime } from '../lib/format';
import { cachedQuoteWins, sameQuote, sameQuoteTime } from '../lib/quoteIdentity';
import { hashKey, keepPreviousData, replaceEqualDeep, useInfiniteQuery, useMutation, useQuery, useQueryClient, type Query, type QueryClient, type QueryKey } from '@tanstack/react-query';
import { useStreamPolling } from '../app/streamContext';
import { compareNotificationTime } from '../lib/notifications';
import { isQuoteDecimal } from '../lib/quoteDecimal';
import { advanceQuoteObservation, quoteFreshnessAt, quoteTime, withQuoteFreshness, zonedQuoteTime } from '../lib/quoteDisplay';
import { recordTerminalSessionCheck } from '../lib/terminalSessionCheck';
import { apiGet, apiPost, request, type QueryParams } from './client';
import { isRoutePending } from './errorPolicy';
import { min1PollInterval, readMin1Bars, USE_MIN1_API } from './min1Bars';
import type {
  BarsResponse, CachedTerminalResponse, CachedTodayResponse, CandidateSignal, DailyReport, DailyReportListItem,
  HorizonAssessment, Me, NonExecutableReason, Notification, Paged, Portfolio,
  SignalEvent, Suggestion, SuggestionListItem, TerminalResponse, TerminalRow, TerminalScope, TodayResponse, UnreadCount,
} from './types';
import type { BarAdjust, BarFreq } from './enums';

/** 查询键集中定义，SSE 增量更新时按键失效 */
export const qk = {
  me: ['me'] as const,
  terminal: (scope: TerminalScope) => ['terminal', scope] as const,
  today: ['today'] as const,
  bars: (code: string, freq: BarFreq, adjust: BarAdjust) => ['bars', code, freq, adjust] as const,
  suggestion: (id: string) => ['suggestion', id] as const,
  candidateSignals: (code: string) => ['candidate-signals', code] as const,
  candidateSignal: (id: string) => ['candidate-signal', id] as const,
  reasons: (signalId: string) => ['non-executable-reasons', 'signal', signalId] as const,
  /** v0.2.3 #17：按建议卡批量取原因（失效时用前缀 ['non-executable-reasons']） */
  reasonsBySuggestion: (suggestionId: string) => ['non-executable-reasons', 'suggestion', suggestionId] as const,
  signals: ['signals'] as const,
  /** v0.2.3 #6：分时标记必须带 security_code（与 since） */
  signalsOf: (code: string, since: string) => ['signals', code, since] as const,
  suggestions: (status: string) => ['suggestions', status] as const,
  notifications: ['notifications'] as const,
  unread: ['notifications', 'unread-count'] as const,
  dailyReports: ['daily-reports'] as const,
  dailyReport: (date: string) => ['daily-report', date] as const,
  portfolio: (accountId?: string) => ['portfolio', accountId ?? 'all'] as const,
  horizon: (code: string) => ['horizon-assessments', code] as const,
};

export async function readVerifiedMe(client: QueryClient, signal: AbortSignal, remount = false) {
  const generation = sessionGeneration(client);
  const me = await request<Me>('GET', '/me', { signal, cache: 'no-store', canRevalidate: () => false });
  signal.throwIfAborted();
  if (generation !== sessionGeneration(client)) throw new DOMException('Session changed', 'AbortError');
  if (typeof me?.id !== 'string' || !me.id.trim()) throw new Error('无法确认当前用户');
  const previous = client.getQueryData<Me>(qk.me);
  // 页面失效重读可能接替结算中的 /me。它也必须核对暂种用户的角色及权益。
  const seedChanged = previous && !confirmedSessionUser(client) && replaceEqualDeep(previous, me) !== previous;
  if (remount || seedChanged || (previous && previous.id !== me.id)) {
    clearSessionQueries(client, () => {
      confirmSessionUser(client, me.id);
      client.setQueryData(qk.me, me);
    });
  } else {
    confirmSessionUser(client, me.id);
  }
  return me;
}

/**
 * Me.data_licence_status 驱动全站证书横幅（契约 v0.2.6 #8）。SSE data_licence 事件接入前，
 * 用 60 秒低频轮询兜底，会话中途证书被判为额度用完/暂停时横幅也能出现（评审 T-F22a M1）。
 */
export const ME_POLL_MS = 60_000;
export const useMe = () =>
  useQuery({
    queryKey: qk.me,
    queryFn: ({ client, signal }) => readVerifiedMe(client, signal),
    refetchInterval: ME_POLL_MS,
  });

type QuoteSnapshot = TerminalResponse | TodayResponse;
type QuoteRead = {
  client: QueryClient;
  keyHash: string;
  query: Query | undefined;
  generation: number;
  owner?: string;
  source: ReturnType<typeof aggregateSource>;
  before: QuoteSnapshot | undefined;
  entity: QuoteSnapshot;
  revalidated: boolean;
  signal: AbortSignal;
  terminalScope?: TerminalScope;
  sessionUntil: string | null;
  date: string | null;
};
// 关联单次 HTTP 结果，在 TanStack 提交缓存时读取最新 SSE 行。
const quoteReads = new WeakMap<QuoteSnapshot, QuoteRead>();
// 查询对象可先于 URL 的 ETag 实体退役。304 不能为此前未确认归属的 200 补签本人。
const entityOwners = new WeakMap<QuoteSnapshot, Pick<QuoteRead, 'client' | 'generation' | 'owner'>>();

async function readQuoteSnapshot<T extends QuoteSnapshot>(
  client: QueryClient, key: QueryKey, path: '/terminal' | '/today', params: QueryParams | undefined, signal: AbortSignal,
  terminalScope?: TerminalScope,
) {
  const before = client.getQueryData<T>(key);
  const read: Omit<QuoteRead, 'entity'> = {
    query: client.getQueryCache().find({ queryKey: key, exact: true }),
    client, keyHash: hashKey(key), generation: sessionGeneration(client), owner: confirmedSessionUser(client), before,
    source: before && aggregateSource(client, key, before), revalidated: false, signal, terminalScope,
    sessionUntil: null, date: null,
  };
  let sessionCheckedAt: string | null = null;
  const snapshot = await request<T>('GET', path, {
    // 条件读取只用本客户端的 ETag。reset 清掉它后，浏览器也须读取完整响应。
    params, signal, cache: 'no-store',
    canRevalidate: entity => !before || sameAggregateContext(before, entity),
    onResponse: (response) => {
      if (response.ok && response.status !== 200) throw new Error('聚合行情响应状态异常');
      read.sessionUntil = response.headers.get('X-Terminal-Session-Until');
      if (response.status !== 304) return;
      read.revalidated = true;
      if (terminalScope !== undefined) {
        const checkedAt = response.headers.get('X-Terminal-Session-Checked-At');
        if (quoteTime(checkedAt) !== null) sessionCheckedAt = checkedAt;
      }
      read.date = response.headers.get('Date');
    },
  });
  // 304 复用的也是 HTTP 实体。只有 SSE 写入的缓存报价允许空价。
  if (('rows' in snapshot) !== (path === '/terminal')) throw new Error('聚合行情响应与请求不匹配');
  for (const { quote } of aggregateRows(snapshot)) {
    if (quote != null && (typeof quote.price !== 'string' || !isQuoteDecimal(quote.price))) {
      throw new Error('聚合行情响应中的价格必须为十进制字符串');
    }
  }
  if (read.revalidated) {
    const original = entityOwners.get(snapshot);
    if (original?.client !== client || original.generation !== read.generation || original.owner !== read.owner) {
      read.owner = undefined;
    }
  } else if (read.owner) {
    entityOwners.set(snapshot, { client, generation: read.generation, owner: read.owner });
  }
  const result = { ...snapshot, server_time: sessionCheckedAt ?? snapshot.server_time };
  quoteReads.set(result, { ...read, entity: snapshot });
  return result;
}

type SnapshotRow = Pick<TerminalRow, 'security_code' | 'quote' | 'data_status' | 'data_as_of' | 'suggestion'>;

function shareQuoteSnapshot(client: QueryClient, key: QueryKey, current: unknown, incoming: unknown) {
  const snapshot = incoming as QuoteSnapshot;
  const read = quoteReads.get(snapshot);
  if (read?.client !== client || read.keyHash !== hashKey(key)) return replaceEqualDeep(current, incoming);
  quoteReads.delete(snapshot);
  if (read.generation !== sessionGeneration(client)) return current;
  const query = client.getQueryCache().find({ queryKey: key, exact: true });
  if (!query || query !== read.query) return current;
  if (read.signal.aborted) return replaceEqualDeep(current, incoming);

  const latest = current as QuoteSnapshot | undefined;
  if (latest && latest !== read.before && !sameAggregateContext(read.before, latest) && !sameAggregateContext(latest, snapshot)) return latest;
  const source = aggregateSource(client, key, snapshot);
  if (source?.confirmed && source !== read.source && latest
    && (read.revalidated || compareNotificationTime(snapshot.server_time, source.snapshot.server_time) <= 0)) return latest;
  if (read.terminalScope !== undefined) recordTerminalSessionCheck(client, read.terminalScope, read.sessionUntil);
  if (read.revalidated) advanceQuoteObservation(client, read.date);
  const cached = sameAggregateContext(latest, snapshot) ? latest : undefined;
  const before = sameAggregateContext(read.before, snapshot) ? read.before : undefined;
  const freshness = quoteFreshnessAt(client, snapshot);
  const currentRows = new Map(cached && aggregateRows(cached).map(row => [row.security_code, row]));
  const beforeRows = new Map(before && aggregateRows(before).map(row => [row.security_code, row]));
  const newEntity = !source?.confirmed || source.snapshot !== read.entity;
  const nextSource = newEntity ? recordAggregateSource(client, key, read.entity, true, read.owner) : source;
  const candidates = nextSource && snapshotCandidates(query, nextSource);
  const owner = confirmedSessionUser(client);
  const merge = <T extends SnapshotRow>(items: T[]) => items.map(row => {
    const old = currentRows.get(row.security_code);
    const prior = beforeRows.get(row.security_code);
    const http = source?.rows.get(row.security_code)?.quote;
    const candidate = candidates?.get(row.security_code);
    const quote = old?.quote ?? candidate?.quote;
    const changed = quote !== prior?.quote;
    const streamed = quote && http !== undefined && (!http || !sameQuote(quote, http));
    const final = source?.finalQuotes.get(row.security_code);
    const retainedFinal = quote && final && quote.formal_close_at === quote.t && sameQuote(quote, final);
    const protect = (!old && candidate) || read.revalidated || changed || streamed || retainedFinal
      || (quote && row.quote && compareNotificationTime(quote.t, row.quote.t) > 0);
    const sameDay = quote && (fmtTime(quote.t).slice(0, 10) === snapshot.trade_date || (http && sameQuote(quote, http)) || retainedFinal);
    // 旧外壳的正式终值也须尊重同一归属、已展示且严格更新的次日空价。
    const keepEmptyPrice = !!owner && owner === read.owner && candidate?.owner === owner
      && candidate.tradeDate > snapshot.trade_date && candidate.quote.price === null && old?.quote?.price === null
      && sameQuote(old.quote, candidate.quote) && !!row.quote && zonedQuoteTime(row.quote.t) !== null
      && compareNotificationTime(old.quote.t, row.quote.t) > 0;
    const authoritative = hasLicenceGap(snapshot) || (!keepEmptyPrice && (newEntity || candidate) && formalClose(read.entity, row.quote))
      || (row.quote === null && row.data_status === 'unavailable'
        && (newEntity || !quote || restBlocksQuote(nextSource, row.security_code, quote.t)));
    const unnumberedCorrection = candidate && !candidate.canCorrect && row.quote
      && sameQuoteTime(candidate.quote.t, row.quote.t) && !sameQuote(candidate.quote, row.quote);
    const useCached = quote && (sameDay || keepEmptyPrice) && protect && !authoritative
      && !unnumberedCorrection && cachedQuoteWins(quote, row.quote);
    if (!useCached || (candidate && !sameQuote(quote, candidate.quote))) candidates?.delete(row.security_code);
    if (!useCached) return withQuoteFreshness(row, row.quote?.t, freshness);
    if (retainedFinal && nextSource) nextSource.finalQuotes.set(row.security_code, quote);
    const fallback = old && old.suggestion?.id === row.suggestion?.id ? old.data_as_of : row.data_as_of;
    const next = projectWinningQuote(client, key, snapshot, nextSource, row, quote, { fallback, liveStream: keepEmptyPrice });
    // 304 也可复用同一外壳内已有的 HTTP 报价组，包括它的可空截至。
    const keepAsOf = read.revalidated && !candidate && old && !old.suggestion && !row.suggestion;
    const result = keepAsOf && next.data_as_of !== old.data_as_of ? { ...next, data_as_of: old.data_as_of } : next;
    return withQuoteFreshness(result, quote.t, freshness);
  });
  const merged = 'rows' in snapshot
    ? { ...snapshot, rows: merge(snapshot.rows) }
    : { ...snapshot, focus: { ...snapshot.focus, items: merge(snapshot.focus.items) } };
  return replaceEqualDeep(current, merged);
}

export const useTerminal = (scope: TerminalScope) => {
  const client = useQueryClient();
  const polling = useStreamPolling();
  const key = qk.terminal(scope);
  return useQuery<CachedTerminalResponse>({
    queryKey: key,
    queryFn: ({ queryKey, signal }) => readQuoteSnapshot<TerminalResponse>(client, queryKey, '/terminal', { scope }, signal, scope),
    structuralSharing: (current, incoming) => shareQuoteSnapshot(client, key, current, incoming),
    placeholderData: keepPreviousData,
    // 契约 §8：SSE 连上时由 quote / suggestion 等事件更新；断线（或未启用）时退回 ≥ 15 秒带 If-None-Match 轮询（T-F14）
    refetchInterval: (query) => polling && todayPollMs(query.state.data?.session),
  });
};

/** 评审 T-F08 m6：收盘后与非交易日数据基本不变，轮询放慢到 60 秒；其余时段 15 秒（契约 §8 要求 ≥ 15 秒） */
export const todayPollMs = (session: TodayResponse['session'] | undefined) => (session === 'closed' || session === 'non_trading_day' ? 60_000 : 15_000);

/** T-F08：首页聚合 GET /today（契约 §7.3，弱 ETag；SSE 未接入前按 §8 带 If-None-Match 轮询） */
export const useToday = () => {
  const client = useQueryClient();
  const polling = useStreamPolling();
  return useQuery<CachedTodayResponse>({
    queryKey: qk.today,
    queryFn: ({ queryKey, signal }) => readQuoteSnapshot<TodayResponse>(client, queryKey, '/today', undefined, signal),
    structuralSharing: (current, incoming) => shareQuoteSnapshot(client, qk.today, current, incoming),
    placeholderData: keepPreviousData,
    // T-F14：SSE 连上时不轮询（事件触发失效重拉），断线时按 §8 退回轮询
    refetchInterval: (query) => (!polling ? false : todayPollMs(query.state.data?.session)),
  });
};

export const useBars = (code: string | undefined, freq: BarFreq) => {
  const adjust: BarAdjust = freq === '1m' ? 'none' : 'qfq';
  return useQuery({
    queryKey: qk.bars(code ?? '', freq, adjust),
    queryFn: ({ signal }) =>
      apiGet<BarsResponse>(`/securities/${encodeURIComponent(code!)}/bars`, { freq, adjust, limit: freq === '1m' ? 240 : 120 }, signal),
    enabled: !!code,
  });
};

export const useTerminalMin1Bars = (code: string | undefined, session?: string, tradeDate?: string | null) => useQuery({
  queryKey: ['terminal-min1-bars', code ?? '', USE_MIN1_API, tradeDate ?? ''],
  queryFn: ({ signal }) => readMin1Bars(code!, signal, USE_MIN1_API, tradeDate ?? undefined),
  enabled: !!code,
  refetchInterval: min1PollInterval(session, USE_MIN1_API),
});

export const useSuggestion = (id: string | undefined) =>
  useQuery({
    queryKey: qk.suggestion(id ?? ''),
    queryFn: ({ signal }) => apiGet<Suggestion>(`/suggestions/${encodeURIComponent(id!)}`, undefined, signal),
    enabled: !!id,
  });

export const useCandidateSignals = (code: string | undefined) =>
  useQuery({
    queryKey: qk.candidateSignals(code ?? ''),
    queryFn: ({ signal }) => apiGet<Paged<CandidateSignal>>('/candidate-signals', { security_code: code, limit: 50 }, signal),
    enabled: !!code,
  });

export const useReasons = (signalId: string | null | undefined) =>
  useQuery({
    queryKey: qk.reasons(signalId ?? ''),
    queryFn: ({ signal }) => apiGet<Paged<NonExecutableReason>>('/non-executable-reasons', { status: 'active', signal_id: signalId }, signal),
    enabled: !!signalId,
  });

/** 分时标记：只取本证券、本交易日以来的规则事件（v0.2.3 #6，不再拉全市场再过滤） */
export const useSecuritySignals = (code: string | undefined, tradeDate: string | null) => {
  const since = tradeDate ? `${tradeDate}T09:15:00+08:00` : '';
  return useQuery({
    queryKey: qk.signalsOf(code ?? '', since),
    queryFn: ({ signal }) => apiGet<Paged<SignalEvent>>('/signals', { security_code: code, since, limit: 200 }, signal),
    enabled: !!code && !!since,
    refetchInterval: 15_000,
  });
};

export const useSignals = (code: string | null) =>
  useQuery({
    queryKey: [...qk.signals, code],
    queryFn: ({ signal }) => apiGet<Paged<SignalEvent>>('/signals', { security_code: code, limit: 50 }, signal),
    enabled: !!code,
    refetchInterval: 15_000,
  });

export const useNotifications = () =>
  useQuery({ queryKey: qk.notifications, queryFn: ({ signal }) => apiGet<Paged<Notification>>('/notifications', { limit: 50 }, signal) });

/** 契约 §8：SSE 连上时未读数随 notification 事件刷新；断线（或未启用）时退回轮询 /notifications/unread-count */
export const UNREAD_POLL_MS = 15_000;
export const useUnreadCount = () => {
  const polling = useStreamPolling();
  const pending = isRoutePending(useQueryClient().getQueryState(qk.unread)?.error);
  const result = useQuery({
    queryKey: qk.unread,
    queryFn: ({ signal }) => apiGet<UnreadCount>('/notifications/unread-count', undefined, signal),
    // T-F20：路由未实现的 404 不再轮询（出错后本组件会重渲染，读到最新的 error）
    refetchInterval: polling && !pending && UNREAD_POLL_MS,
  });
  // 订阅错误变化，使只显示 count 的外壳也能及时停止 404 后的轮询。
  void result.error;
  return result;
};

export const useDailyReports = () =>
  useQuery({ queryKey: qk.dailyReports, queryFn: ({ signal }) => apiGet<Paged<DailyReportListItem>>('/daily-reports', { limit: 20 }, signal) });

/**
 * T-F13：日报日期列表按 §1.2 游标逐页加载（日期选择器里“加载更早”）。
 * 与 useDailyReports 分开缓存键，避免改变首页跳转所用的单页结构。
 */
export const useDailyReportPages = (limit = 20) =>
  useInfiniteQuery({
    queryKey: [...qk.dailyReports, 'pages', limit],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      apiGet<Paged<DailyReportListItem>>('/daily-reports', pageParam ? { limit, cursor: pageParam } : { limit }, signal),
    getNextPageParam: (last) => last.next_cursor,
  });

export const useDailyReport = (date: string | undefined, owner?: string) =>
  useQuery({
    // Keep the stream's date invalidation prefix. Never reuse another /me's report.
    queryKey: owner ? [...qk.dailyReport(date ?? ''), owner] : qk.dailyReport(date ?? ''),
    queryFn: ({ signal }) => apiGet<DailyReport>(`/daily-reports/${encodeURIComponent(date!)}`, undefined, signal),
    enabled: !!date,
  });

/** GET /portfolio?account_id=（v0.2.4 #14）：不传 account_id 时合并全部账户 */
export const usePortfolio = (accountId?: string) =>
  useQuery({ queryKey: qk.portfolio(accountId), queryFn: ({ signal }) => apiGet<Portfolio>('/portfolio', accountId ? { account_id: accountId } : undefined, signal) });

export function useMarkNotificationRead() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => apiPost<void>(`/notifications/${encodeURIComponent(id)}/read`),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.notifications });
    },
  });
}

/**
 * 一张建议卡下全部候选信号的原因：一次请求、不分页（v0.2.3 #17）。
 * v0.2.9 #12：建议卡原因列表要显示已解除的原因，传 status=all（默认只有 active）；终端右栏只取 active。
 */
export const useSuggestionReasons = (suggestionId: string | undefined) =>
  useQuery({
    queryKey: qk.reasonsBySuggestion(suggestionId ?? ''),
    queryFn: ({ signal }) => apiGet<{ items: NonExecutableReason[] }>('/non-executable-reasons', { status: 'all', suggestion_id: suggestionId }, signal),
    enabled: !!suggestionId,
  });

export const useSuggestions = () =>
  useQuery({
    queryKey: qk.suggestions('active'),
    queryFn: ({ signal }) => apiGet<Paged<SuggestionListItem>>('/suggestions', { status: 'active', limit: 100 }, signal),
  });

/** v0.2.2 周期分类结果（v0.2.3：evidence 取自本响应自带的 evidence[]） */
export const useHorizonAssessment = (code: string | undefined) =>
  useQuery({
    queryKey: qk.horizon(code ?? ''),
    queryFn: ({ signal }) => apiGet<HorizonAssessment>('/horizon-assessments', { security_code: code! }, signal),
    enabled: !!code,
  });
