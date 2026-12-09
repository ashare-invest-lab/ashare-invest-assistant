import { confirmedSessionUser, sessionGeneration } from '../app/queryClient';
import { request } from './client';
import { rowAsOf, sameQuote, sameQuoteTime, suggestionAsOf, type QuoteRow } from '../lib/quoteIdentity';
import { QueryObserver, type Query, type QueryClient, type QueryKey } from '@tanstack/react-query';
import type { Suggestion, TerminalResponse, TerminalRow, TodayResponse } from './types';
import { closedSessionQuoteDate, isValidStaleThreshold, zonedQuoteTime } from '../lib/quoteDisplay';
import { fmtTime } from '../lib/format';
import { compareNotificationTime } from '../lib/notifications';

export type Aggregate = TerminalResponse | TodayResponse;
export const aggregateRows = (value: Aggregate) => 'rows' in value ? value.rows : value.focus.items;
export const sameAggregateContext = (left: Aggregate | undefined, right: Aggregate) =>
  !!left && left.account_id === right.account_id && left.trade_date === right.trade_date;

export function hasLicenceGap(snapshot: Aggregate) {
  return snapshot.gaps?.some(gap => gap.reason === 'data_licence_unavailable') === true;
}

export function formalClose(snapshot: Aggregate, quote: TerminalRow['quote']) {
  return !!quote?.price && quote.formal_close_at === quote.t
    && closedSessionQuoteDate(quote.t, { now: snapshot.server_time, session: snapshot.session, tradeDate: snapshot.trade_date }) !== null;
}

function replacementStatus(source: Source | undefined, code: string, status: TerminalRow['data_status']) {
  if (!source) return status;
  const { snapshot } = source;
  const baseline = source.rows.get(code);
  if (snapshot.gaps?.some(gap => gap.reason === 'data_licence_unavailable' || gap.key === 'quotes' || gap.key.startsWith('quotes.'))) return status;
  if (status === 'unavailable' && baseline?.quote === null) return 'fresh';
  const quote = baseline?.quote;
  if (!source.confirmed || status !== 'stale' || baseline?.data_status !== 'stale' || !quote
    || quote.formal_close_at || quote.closing_snapshot_at || !isValidStaleThreshold(snapshot.stale_threshold_s)
    || !['morning', 'lunch_break', 'afternoon'].includes(snapshot.session)) return status;
  // 只有原查询钟与原报价都可证处于该交易日的普通实时窗口，才能反推旧因。
  const open = Date.parse(snapshot.trade_date + 'T09:30:00+08:00');
  const close = Date.parse(snapshot.trade_date + 'T15:00:00+08:00');
  const inWindow = (stamp: string) => {
    const ms = zonedQuoteTime(stamp);
    return ms !== null && ms >= open && ms < close;
  };
  if (inWindow(quote.t) && inWindow(snapshot.server_time)
    && compareNotificationTime(snapshot.server_time, quote.t, snapshot.stale_threshold_s * 1000) > 0) return 'fresh';
  return status;
}

type Source = {
  confirmed: boolean;
  owner?: string;
  snapshot: Aggregate;
  finalQuotes: Map<string, NonNullable<TerminalRow['quote']>>;
  rows: Map<string, QuoteRow & Pick<TerminalRow, 'data_status'>>;
};
// 查询被清理时，来源记录随同该查询失效。结构共享不改变来源。
const sources = new WeakMap<object, Source>();
export function recordAggregateSource(client: QueryClient, key: QueryKey, snapshot: Aggregate, confirmed: boolean, requestOwner?: string) {
  const query = client.getQueryCache().find({ queryKey: key, exact: true });
  if (!query) return;
  const rows = aggregateRows(snapshot);
  const source: Source = {
    confirmed, owner: requestOwner === confirmedSessionUser(client) ? requestOwner : undefined, snapshot,
    rows: new Map(rows.map(row => [row.security_code, row])), finalQuotes: new Map(),
  };
  for (const stop of projections.get(query)?.details.values() ?? []) stop();
  if (confirmed) {
    for (const row of rows) {
      if (row.quote && formalClose(snapshot, row.quote)) source.finalQuotes.set(row.security_code, row.quote);
    }
  }
  sources.set(query, source);
  return source;
}

export function aggregateSource(client: QueryClient, key: QueryKey, current: Aggregate) {
  const query = client.getQueryCache().find({ queryKey: key, exact: true });
  const source = query && sources.get(query);
  return source && sameAggregateContext(source.snapshot, current) ? source : undefined;
}

export function restBlocksQuote(source: Source | undefined, code: string, t: string) {
  if (!source?.confirmed) return false;
  const row = source.rows.get(code);
  if (!row) return false;
  if (hasLicenceGap(source.snapshot)) return true;
  if (source.finalQuotes.has(code) && fmtTime(t).slice(0, 10) <= source.snapshot.trade_date) return true;
  return row.quote === null && row.data_status === 'unavailable'
    && (zonedQuoteTime(source.snapshot.server_time) === null || compareNotificationTime(t, source.snapshot.server_time) <= 0);
}

type Candidate = {
  owner?: string;
  account: Aggregate['account_id'];
  sourceDate: string;
  tradeDate: string;
  quote: NonNullable<TerminalRow['quote']>;
  canCorrect: boolean;
};
type Projections = {
  account: Aggregate['account_id'];
  candidates: Map<string, Candidate>;
  details: Map<string, () => void>;
  dispose: () => void;
};

const projections = new WeakMap<Query, Projections>();
function queryProjections(client: QueryClient, query: Query, account: Aggregate['account_id']) {
  const existing = projections.get(query);
  if (existing && existing.account === account) return existing;
  existing?.dispose();
  const details = new Map<string, () => void>();
  const state: Projections = {
    account, details, candidates: new Map(),
    dispose() {
      unsubscribe();
      projections.delete(query);
      state.candidates.clear();
      for (const stop of details.values()) stop();
      details.clear();
    },
  };
  const unsubscribe = client.getQueryCache().subscribe(event => {
    if (event.query !== query) return;
    if (event.type === 'removed'
      || (event.type === 'updated' && (query.state.data as Aggregate | undefined)?.account_id !== account)) {
      state.dispose();
    } else if (event.type === 'observerRemoved' && !query.isActive()) {
      for (const stop of details.values()) stop();
      const owner = confirmedSessionUser(client);
      for (const [code, candidate] of state.candidates) {
        if (!owner || candidate.owner !== owner || candidate.quote.price !== null) state.candidates.delete(code);
      }
      if (!state.candidates.size) state.dispose();
    }
  });
  projections.set(query, state);
  return state;
}

export function clearAggregateProjections(client: QueryClient) {
  for (const query of client.getQueryCache().getAll()) projections.get(query)?.dispose();
}

export function rememberAggregateQuote(client: QueryClient, key: QueryKey, source: Source | undefined,
  code: string, quote: Candidate['quote'], canCorrect: boolean) {
  const query = client.getQueryCache().find({ queryKey: key, exact: true });
  if (!query || !source?.confirmed || !source.rows.has(code)) return;
  // 离页期间 SSE 仍可更新缓存行。只有本人显式空价可在无观察者时登记。
  const ownedEmpty = quote.price === null && !!source.owner && source.owner === confirmedSessionUser(client);
  if (!query.isActive() && !ownedEmpty) {
    const state = projections.get(query);
    state?.candidates.delete(code);
    if (state && !state.candidates.size) state.dispose();
    return;
  }
  const state = queryProjections(client, query, source.snapshot.account_id);
  const prior = state.candidates.get(code);
  state.candidates.set(code, {
    owner: source.owner, account: source.snapshot.account_id, sourceDate: source.snapshot.trade_date,
    tradeDate: fmtTime(quote.t).slice(0, 10),
    quote: { t: quote.t, price: quote.price, amount: quote.amount, change_pct: quote.change_pct },
    canCorrect: canCorrect || (!!prior?.canCorrect && sameQuote(prior.quote, quote)),
  });
}

export function snapshotCandidates(query: Query, source: Source) {
  const state = projections.get(query);
  if (!state) return;
  for (const [code, candidate] of state.candidates) {
    const crossing = candidate.sourceDate !== source.snapshot.trade_date;
    const accountKnown = candidate.account === null || (typeof candidate.account === 'string' && candidate.account.trim() !== '');
    // 旧外壳仍可保留已显示的异日空价。新外壳复用候选时仍要求项级日期匹配。
    const pendingEmpty = !crossing && !!candidate.owner && accountKnown && candidate.quote.price === null
      && candidate.tradeDate > source.snapshot.trade_date;
    if (!source.rows.has(code) || candidate.account !== source.snapshot.account_id
      || (candidate.tradeDate !== source.snapshot.trade_date && !pendingEmpty)
      || candidate.owner !== source.owner || (crossing && (!candidate.owner || !accountKnown))) state.candidates.delete(code);
  }
  return state.candidates;
}

// 摘要只有 created_at。行情原先是最小值时，用同码建议详情确认其独立截至。
export function projectedAsOf(client: QueryClient, key: QueryKey, original: Aggregate, source: Source | undefined, row: QuoteRow & { security_code: string }, t: string | null,
  fallback = row.data_as_of) {
  const id = row.suggestion?.id;
  if (!id) return t;
  const detailKey = ['suggestion', id];
  const cache = client.getQueryCache();
  const query = cache.find({ queryKey: key, exact: true });
  const generation = sessionGeneration(client);
  const baseline = source?.rows.get(row.security_code);
  const known = baseline?.suggestion?.id === id ? suggestionAsOf(baseline) : undefined;
  if (known !== undefined) return rowAsOf(row, t, known);
  const scopedKey = [...detailKey, 'aggregate', { account: original.account_id, tradeDate: original.trade_date }];
  // 原始 HTTP 行的详情须与其账户、交易日匹配，普通卡片缓存不带这两项来源。
  const detail = client.getQueryData<Suggestion>(scopedKey)
    ?? (!source?.confirmed ? client.getQueryData<Suggestion>(detailKey) : undefined);
  if (detail?.id === id && detail.security_code === row.security_code
    && (detail.data_as_of === null || zonedQuoteTime(detail.data_as_of) !== null)) return rowAsOf(row, t, detail.data_as_of);
  if (query?.isActive()) {
    const state = queryProjections(client, query, original.account_id);
    // 两页共享详情请求；最后一个使用者卸载时，QueryObserver 会取消在途读取。
    const observer = new QueryObserver(client, {
      queryKey: scopedKey, queryFn: ({ signal }) => request<Suggestion>('GET', '/suggestions/' + encodeURIComponent(id), {
        signal, cache: 'no-store', canRevalidate: () => false,
      }),
      enabled: false,
    });
    const release = observer.subscribe(() => {});
    let active = true;
    const stop = () => {
      if (!active) return;
      active = false;
      release();
      if (state.details.get(row.security_code) === stop) state.details.delete(row.security_code);
    };
    state.details.get(row.security_code)?.();
    state.details.set(row.security_code, stop);
    void observer.refetch({ cancelRefetch: false }).then(({ data: suggestion, isSuccess }) => {
      if (!active || generation !== sessionGeneration(client) || !isSuccess || !suggestion || suggestion.id !== id || suggestion.security_code !== row.security_code
        || (suggestion.data_as_of !== null && zonedQuoteTime(suggestion.data_as_of) === null)
        || !query.isActive() || cache.find({ queryKey: key, exact: true }) !== query || sources.get(query) !== source) return;
      client.setQueryData<Aggregate>(key, current => {
        if (!current || !sameAggregateContext(original, current)) return undefined;
        const rows = aggregateRows(current);
        const index = rows.findIndex(r => r.security_code === row.security_code);
        const latest = rows[index];
        if (latest?.suggestion?.id !== id || ((latest.quote?.t ?? null) !== t && !sameQuoteTime(latest.quote?.t, t))) return undefined;
        const asOf = rowAsOf(latest, t, suggestion.data_as_of);
        if (latest.data_as_of === asOf) return undefined;
        if ('rows' in current) return { ...current, rows: current.rows.map((r, i) => i === index ? { ...r, data_as_of: asOf } : r) };
        return { ...current, focus: { ...current.focus, items: rows.map((r, i) => i === index ? { ...r, data_as_of: asOf } : r) } };
      });
    }).finally(stop);
  }
  return zonedQuoteTime(fallback) !== null ? fallback : null;
}

// SSE 投影和 HTTP 提交采用同一新行、卡片与原始 HTTP 来源。
export function projectWinningQuote<T extends QuoteRow & Pick<TerminalRow, 'security_code' | 'data_status'> & { quoteStaleByAge?: true }>(
  client: QueryClient, key: QueryKey, snapshot: Aggregate, source: Source | undefined,
  row: T, quote: NonNullable<TerminalRow['quote']>,
  { fallback = row.data_as_of, liveStream = false }: { fallback?: string | null; liveStream?: boolean } = {},
): T {
  const asOf = projectedAsOf(client, key, snapshot, source, row, quote.t, fallback);
  const data_as_of = row.quote === quote && sameQuoteTime(asOf, row.data_as_of) ? row.data_as_of : asOf;
  if (row.quote === quote && data_as_of === row.data_as_of) return row;
  const replay = row.quote && sameQuote(quote, row.quote);
  // 跨北京日的实时替换须保留当前的服务端 stale，清掉旧项的计龄标记，避免本帧或心跳解除该状态。
  const keepServerStale = !replay && liveStream && source?.confirmed && row.data_status === 'stale'
    && source.rows.get(row.security_code)?.data_status === 'stale' && fmtTime(quote.t).slice(0, 10) !== source.snapshot.trade_date;
  const data_status = replay || keepServerStale ? row.data_status : replacementStatus(source, row.security_code, row.data_status);
  const next = { ...row, quote, data_as_of, data_status };
  if (keepServerStale) delete next.quoteStaleByAge;
  return next;
}
