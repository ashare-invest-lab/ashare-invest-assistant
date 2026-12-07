import { apiGet } from './client';
import { rowAsOf, sameQuoteTime, suggestionAsOf, type QuoteRow } from '../lib/quoteIdentity';
import { QueryObserver, type QueryClient, type QueryKey } from '@tanstack/react-query';
import type { Suggestion, TerminalResponse, TerminalRow, TodayResponse } from './types';
import { closedSessionQuoteDate, isQuoteStale, isValidStaleThreshold, zonedQuoteTime } from '../lib/quoteDisplay';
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

export function replacementStatus(snapshot: Aggregate, baseline: Pick<TerminalRow, 'quote' | 'data_status'> | undefined,
  status: TerminalRow['data_status']): TerminalRow['data_status'] {
  if (snapshot.gaps?.some(gap => gap.reason === 'data_licence_unavailable' || gap.key === 'quotes' || gap.key.startsWith('quotes.'))) return status;
  if (status === 'unavailable' && baseline?.quote === null) return 'fresh';
  // 用 REST 判定当时的时钟辨认旧价计龄，后来的心跳不能改变旧状态的原因。
  if (status === 'stale' && baseline?.quote && isValidStaleThreshold(snapshot.stale_threshold_s)
    && isQuoteStale(baseline.quote.t, { now: snapshot.server_time, session: snapshot.session,
      tradeDate: snapshot.trade_date, staleThresholdS: snapshot.stale_threshold_s })) return 'fresh';
  return status;
}

type Source = {
  confirmed: boolean;
  snapshot: Aggregate;
  finalQuotes: Map<string, NonNullable<TerminalRow['quote']>>;
  rows: Map<string, QuoteRow & Pick<TerminalRow, 'data_status'>>;
};
// 查询被清理时，来源记录随同该查询失效。结构共享不改变来源。
const sources = new WeakMap<object, Source>();
export function recordAggregateSource(client: QueryClient, key: QueryKey, snapshot: Aggregate, confirmed = true) {
  const query = client.getQueryCache().find({ queryKey: key, exact: true });
  if (!query) return;
  const rows = aggregateRows(snapshot);
  const source: Source = { confirmed, snapshot, rows: new Map(rows.map(row => [row.security_code, row])), finalQuotes: new Map() };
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

// 摘要只有 created_at。行情原先是最小值时，用同码建议详情确认其独立截至。
export function projectedAsOf(client: QueryClient, key: QueryKey, row: QuoteRow & { security_code: string }, t: string | null,
  fallback = row.data_as_of) {
  const id = row.suggestion?.id;
  if (!id) return t;
  const detailKey = ['suggestion', id];
  const cache = client.getQueryCache();
  const query = cache.find({ queryKey: key, exact: true });
  const original = client.getQueryData<Aggregate>(key);
  const source = original && aggregateSource(client, key, original);
  const baseline = source?.rows.get(row.security_code);
  const known = baseline?.suggestion?.id === id ? suggestionAsOf(baseline) : undefined;
  if (known !== undefined) return rowAsOf(row, t, known);
  const detail = client.getQueryData<Suggestion>(detailKey);
  if (detail?.id === id && detail.security_code === row.security_code
    && (detail.data_as_of === null || zonedQuoteTime(detail.data_as_of) !== null)) return rowAsOf(row, t, detail.data_as_of);
  if (query?.isActive()) {
    // 两页共享详情请求；最后一个使用者卸载时，QueryObserver 会取消在途读取。
    const observer = new QueryObserver(client, {
      queryKey: detailKey, queryFn: ({ signal }) => apiGet<Suggestion>('/suggestions/' + encodeURIComponent(id), undefined, signal),
      enabled: false,
    });
    const release = observer.subscribe(() => {});
    let active = true;
    const stop = () => {
      if (!active) return;
      active = false;
      release();
    };
    const unsubscribe = cache.subscribe(event => {
      if (event.query === query && (event.type === 'removed' || !query.isActive())) stop();
    });
    void observer.refetch({ cancelRefetch: false }).then(({ data: suggestion, isSuccess }) => {
      if (!active || !isSuccess || !suggestion || suggestion.id !== id || suggestion.security_code !== row.security_code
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
    }).finally(() => {
      unsubscribe();
      stop();
    });
  }
  return fallback;
}
