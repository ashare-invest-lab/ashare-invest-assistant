import { clearEtagCache, newIdempotencyKey, setCsrfToken } from '../api/client';
import { clearNotificationVersions } from '../lib/notifications';
import { clearQuoteObservation } from '../lib/quoteDisplay';
import { clearTerminalSessionChecks } from '../lib/terminalSessionCheck';
import { MutationCache, QueryCache, QueryClient } from '@tanstack/react-query';
import { handleGlobalError, retryDelay, shouldRetry } from '../api/errorPolicy';

export function makeQueryClient(test = false) {
  return new QueryClient({
    queryCache: new QueryCache({ onError: handleGlobalError }),
    mutationCache: new MutationCache({ onError: handleGlobalError }),
    defaultOptions: {
      queries: { retry: test ? false : shouldRetry, retryDelay, refetchOnWindowFocus: false, staleTime: 5_000 },
    },
  });
}

export function clearSessionQueries(client: QueryClient) {
  generations.set(client, sessionGeneration(client) + 1);
  setCsrfToken(null);
  clearEtagCache();
  clearQuoteObservation(client);
  clearNotificationVersions(client);
  clearTerminalSessionChecks(client);
  client.clear();
  subscribers.get(client)?.forEach(listener => listener());
}

const invalidationKey = 'ashare-session-invalidation';
const generations = new WeakMap<QueryClient, number>();
const subscribers = new WeakMap<QueryClient, Set<() => void>>();
export const sessionGeneration = (client: QueryClient) => generations.get(client) ?? 0;

export function subscribeSession(client: QueryClient, listener: () => void) {
  let listeners = subscribers.get(client);
  if (!listeners) {
    listeners = new Set();
    subscribers.set(client, listeners);
  }
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function listenForSessionChanges(client: QueryClient) {
  const onStorage = (event: StorageEvent) => {
    if (event.key !== invalidationKey) return;
    // storage 异步投递；本标签后续登录写入的新信号可能已经取代队列中的旧值。
    if (event.storageArea && event.newValue !== event.storageArea.getItem(invalidationKey)) return;
    clearSessionQueries(client);
  };
  window.addEventListener('storage', onStorage);
  return () => window.removeEventListener('storage', onStorage);
}

export function signalSessionChange() {
  // 只广播变更标志；新主体必须由本标签重新请求 /me 取得。
  try {
    localStorage.setItem(invalidationKey, newIdempotencyKey());
  } catch {
    // 浏览器禁用存储时，本标签照常提交，其他标签仍通过 /me 重验身份。
  }
}
