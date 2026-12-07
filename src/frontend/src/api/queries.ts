import { hashKey, keepPreviousData, replaceEqualDeep, useInfiniteQuery, useMutation, useQuery, useQueryClient, type QueryClient, type QueryKey } from '@tanstack/react-query';
import { useStreamPolling } from '../app/streamContext';
import { isTrustedEventTime } from '../app/streamEventTime';
import { quoteDecimalsEqual } from '../lib/quoteDecimal';
import { advanceQuoteObservation, quoteFreshnessAt, quoteTime, withQuoteFreshness, type QuoteFreshnessOptions } from '../lib/quoteDisplay';
import { recordTerminalSessionCheck } from '../lib/terminalSessionCheck';
import { apiGet, apiPost, request, type QueryParams } from './client';
import { isRoutePending } from './errorPolicy';
import { compareQuoteInstants, validateQuoteSnapshot } from './httpQuoteValidation';
import { min1PollInterval, readMin1Bars, USE_MIN1_API } from './min1Bars';
import type {
  BarsResponse, CandidateSignal, DailyReport, DailyReportListItem, HorizonAssessment, Me, NonExecutableReason, Notification, Paged, Portfolio,
  SignalEvent, Suggestion, SuggestionListItem, TerminalQuote, TerminalResponse, TerminalRow, TerminalScope, TodayResponse, UnreadCount,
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

/**
 * Me.data_licence_status 驱动全站证书横幅（契约 v0.2.6 #8）。SSE data_licence 事件接入前，
 * 用 60 秒低频轮询兜底，会话中途证书被判为额度用完/暂停时横幅也能出现（评审 T-F22a M1）。
 */
export const ME_POLL_MS = 60_000;
export const useMe = () =>
  useQuery({ queryKey: qk.me, queryFn: ({ signal }) => apiGet<Me>('/me', undefined, signal), refetchInterval: ME_POLL_MS });

type QuoteSnapshot = TerminalResponse | TodayResponse;
interface QuoteSnapshotRequest {
  client: QueryClient;
  keyHash: string;
  signal: AbortSignal;
  revalidated: boolean;
  date: string | null;
  terminalScope: TerminalScope | undefined;
  sessionUntil: string | null;
}

// 每次 HTTP 投影都有独立对象身份，响应头只在本次查询提交时生效。
const quoteSnapshotRequests = new WeakMap<QuoteSnapshot, QuoteSnapshotRequest>();

async function readQuoteSnapshot<T extends QuoteSnapshot>(
  client: QueryClient, key: QueryKey, path: '/terminal' | '/today', params: QueryParams | undefined, signal: AbortSignal,
  terminalScope?: TerminalScope,
) {
  let revalidated = false;
  let sessionCheckedAt: string | null = null;
  let sessionUntil: string | null = null;
  let date: string | null = null;
  const snapshot = await request<T>('GET', path, {
    params, signal,
    validateResponse: (body, nowMs) => validateQuoteSnapshot<T>(body, path, nowMs),
    onResponse: (response) => {
      sessionUntil = response.headers.get('X-Terminal-Session-Until');
      if (response.status !== 304) return;
      revalidated = true;
      if (terminalScope !== undefined) {
        const checkedAt = response.headers.get('X-Terminal-Session-Checked-At');
        if (quoteTime(checkedAt) !== null) sessionCheckedAt = checkedAt;
      }
      date = response.headers.get('Date');
    },
  });
  signal.throwIfAborted();
  const result = revalidated
    ? { ...snapshot, server_time: sessionCheckedAt ?? snapshot.server_time }
    : projectQuoteSnapshot(client, snapshot);
  quoteSnapshotRequests.set(result, { client, keyHash: hashKey(key), signal, revalidated, date, terminalScope, sessionUntil });
  return result;
}

function hasCloseEvidence(quote: TerminalQuote) {
  return quote.price != null && quote.price !== ''
    && (quote.closing_snapshot_at === quote.t || quote.formal_close_at === quote.t);
}

function cachedQuoteWins(cached: TerminalQuote, incoming: TerminalQuote | null) {
  if (!isTrustedEventTime(cached.t, Infinity)) return false;
  if (!incoming) return true;
  const order = compareQuoteInstants(cached.t, incoming.t);
  if (order !== 0) return order > 0;

  const samePrice = quoteDecimalsEqual(cached, incoming);
  return !samePrice || hasCloseEvidence(cached) || !hasCloseEvidence(incoming);
}

function mergeQuoteRows<T extends Pick<TerminalRow, 'security_code' | 'quote' | 'data_status' | 'data_as_of'>>(
  rows: T[], previous: T[] | undefined, freshness: QuoteFreshnessOptions,
): T[] {
  const byCode = new Map(previous?.map(row => [row.security_code, row]));
  return rows.map(row => {
    const cached = byCode.get(row.security_code);
    const next = cached?.quote && cachedQuoteWins(cached.quote, row.quote)
      ? { ...row, quote: cached.quote, data_as_of: cached.data_as_of } : row;
    return withQuoteFreshness(next, next.quote?.t, freshness);
  });
}

function projectQuoteSnapshot<T extends QuoteSnapshot>(client: QueryClient, snapshot: T, current?: QuoteSnapshot): T {
  const previous = current?.account_id === snapshot.account_id && current?.trade_date === snapshot.trade_date ? current : undefined;
  const freshness = quoteFreshnessAt(client, snapshot);
  if ('rows' in snapshot) {
    const rows = mergeQuoteRows(snapshot.rows, previous && 'rows' in previous ? previous.rows : undefined, freshness);
    return { ...snapshot, rows };
  }
  const items = mergeQuoteRows(snapshot.focus.items, previous && 'focus' in previous ? previous.focus.items : undefined, freshness);
  return { ...snapshot, focus: { ...snapshot.focus, items } };
}

function shareQuoteSnapshot(client: QueryClient, key: QueryKey, current: unknown, incoming: unknown) {
  const snapshot = incoming as QuoteSnapshot;
  const request = quoteSnapshotRequests.get(snapshot);
  if (request?.client !== client || request.keyHash !== hashKey(key)) return replaceEqualDeep(current, incoming);
  quoteSnapshotRequests.delete(snapshot);
  if (request.signal.aborted) return replaceEqualDeep(current, incoming);
  if (request.terminalScope !== undefined) {
    recordTerminalSessionCheck(client, request.terminalScope, request.sessionUntil);
  }
  if (!request.revalidated) return replaceEqualDeep(current, incoming);
  advanceQuoteObservation(client, request.date);
  return replaceEqualDeep(current, projectQuoteSnapshot(client, snapshot, current as QuoteSnapshot | undefined));
}

export const useTerminal = (scope: TerminalScope) => {
  const client = useQueryClient();
  const polling = useStreamPolling();
  const key = qk.terminal(scope);
  return useQuery({
    queryKey: key,
    queryFn: ({ queryKey, signal }) => readQuoteSnapshot<TerminalResponse>(client, queryKey, '/terminal', { scope }, signal, scope),
    structuralSharing: (current, incoming) => shareQuoteSnapshot(client, key, current, incoming),
    placeholderData: keepPreviousData,
    // 契约 §8：SSE 连上时由 quote / suggestion 等事件更新；断线（或未启用）时退回 ≥ 15 秒带 If-None-Match 轮询（T-F14）
    refetchInterval: polling ? 15_000 : false,
  });
};

/** 评审 T-F08 m6：收盘后与非交易日数据基本不变，轮询放慢到 60 秒；其余时段 15 秒（契约 §8 要求 ≥ 15 秒） */
export const todayPollMs = (session: TodayResponse['session'] | undefined) => (session === 'closed' || session === 'non_trading_day' ? 60_000 : 15_000);

/** T-F08：首页聚合 GET /today（契约 §7.3，弱 ETag；SSE 未接入前按 §8 带 If-None-Match 轮询） */
export const useToday = () => {
  const client = useQueryClient();
  const polling = useStreamPolling();
  return useQuery({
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
  return useQuery({
    queryKey: qk.unread,
    queryFn: ({ signal }) => apiGet<UnreadCount>('/notifications/unread-count', undefined, signal),
    // T-F20：路由未实现的 404 不再轮询（出错后本组件会重渲染，读到最新的 error）
    refetchInterval: !polling || pending ? false : UNREAD_POLL_MS,
  });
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
