import type { QueryClient } from '@tanstack/react-query';
import type { TerminalScope } from '../api/types';
import { quoteTime } from './quoteDisplay';

type SessionCheck = { at: number; requested: boolean };
const schedules = new WeakMap<QueryClient, Map<TerminalScope, SessionCheck>>();

export function clearTerminalSessionChecks(client: QueryClient) {
  schedules.delete(client);
}

/** The server calendar supplies the deadline. Keep it separate from quote timestamps. */
export function recordTerminalSessionCheck(client: QueryClient, scope: TerminalScope, value: string | null) {
  const at = quoteTime(value);
  const checks = schedules.get(client) ?? new Map<TerminalScope, SessionCheck>();
  if (at === null) checks.delete(scope);
  else checks.set(scope, { at, requested: false });
  schedules.set(client, checks);
}

export function terminalSessionNeedsCheck(client: QueryClient, scope: TerminalScope): boolean {
  return schedules.get(client)?.get(scope)?.requested === true;
}

export function refreshDueTerminalSessions(client: QueryClient, heartbeatAt: unknown) {
  const now = quoteTime(heartbeatAt);
  const checks = schedules.get(client);
  if (now === null || !checks) return;
  for (const [scope, check] of checks) {
    if (check.requested || now < check.at) continue;
    const filters = { queryKey: ['terminal', scope], exact: true, type: 'active' as const };
    if (client.getQueryCache().find(filters)?.state.fetchStatus !== 'idle') continue;
    // Keep the session unconfirmed until HTTP succeeds, even if SSE patches a row.
    check.requested = true;
    void client.refetchQueries(filters, { cancelRefetch: false });
  }
}
