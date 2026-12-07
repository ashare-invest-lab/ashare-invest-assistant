import type { Query, QueryClient } from '@tanstack/react-query';
import type { QuoteItem } from '../api/types';

export function hasLicenceGap(item: QuoteItem | null | undefined) {
  return item?.gaps?.some(gap => Object.hasOwn(gap, 'reason') && gap.reason === 'data_licence_unavailable') ?? false;
}

// 原生 useQuery 在挂载时绑定客户端。切换 Provider 时，个股子树以此键重挂。
const clientKeys = new WeakMap<QueryClient, number>();
let nextClientKey = 0;

export function stockClientKey(client: QueryClient) {
  let key = clientKeys.get(client);
  if (key === undefined) {
    key = ++nextClientKey;
    clientKeys.set(client, key);
  }
  return key;
}

// 查询实例隔离客户端、证券和会话。版本仅对应本次 setData，普通写入不会继承清证。
const clearedAt = new WeakMap<Query, { client: QueryClient; version: number }>();

export function closeEvidenceCleared(client: QueryClient, query: Query | undefined) {
  const mark = query && clearedAt.get(query);
  return mark?.client === client && mark.version === query?.state.dataUpdateCount;
}

export function markNextQuoteWrite(client: QueryClient, query: Query) {
  clearedAt.set(query, { client, version: query.state.dataUpdateCount + 1 });
}

export function forgetClearedEvidence(query: Query) {
  clearedAt.delete(query);
}

export function carryStreamEvidence(client: QueryClient, code: string, removed: boolean) {
  const query = client.getQueryCache().find({ queryKey: ['quotes', code], exact: true });
  if (query && (removed || closeEvidenceCleared(client, query))) markNextQuoteWrite(client, query);
}
