import type { QueryClient } from '@tanstack/react-query';
import type { TerminalScope } from '../api/types';
import { quoteTime } from './quoteDisplay';

const schedules = new WeakMap<QueryClient, Map<TerminalScope, number>>();

/** The server calendar supplies the deadline. Keep it separate from quote timestamps. */
export function recordTerminalSessionCheck(client: QueryClient, scope: TerminalScope, value: string | null) {
  const at = quoteTime(value);
  const checks = schedules.get(client) ?? new Map<TerminalScope, number>();
  if (at === null) checks.delete(scope);
  else checks.set(scope, at);
  schedules.set(client, checks);
}

export function refreshDueTerminalSessions(client: QueryClient, heartbeatAt: unknown) {
  const now = quoteTime(heartbeatAt);
  const checks = schedules.get(client);
  if (now === null || !checks) return;
  for (const [scope, at] of checks) {
    if (now < at) continue;
    const filters = { queryKey: ['terminal', scope], exact: true, type: 'active' as const };
    if (client.getQueryCache().find(filters)?.state.fetchStatus !== 'idle') continue;
    // Consume the deadline before starting. Success installs the next one;
    // a failure uses ordinary query error/reconnect behavior, not each heartbeat.
    checks.delete(scope);
    void client.refetchQueries(filters, { cancelRefetch: false });
  }
}
