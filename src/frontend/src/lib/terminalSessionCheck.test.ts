import { QueryClient, QueryObserver } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import { recordTerminalSessionCheck, refreshDueTerminalSessions, terminalSessionNeedsCheck } from './terminalSessionCheck';

const key = ['terminal', 'all'] as const;
const before = '2026-12-04T09:29:59+08:00';
const boundary = '2026-12-04T09:30:00+08:00';
const overlap = '2026-12-04T09:30:15+08:00';

describe('terminal session check on server heartbeats', () => {
  it('checks an active scope at the deadline once without cancelling an in-flight read', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
    client.setQueryData(key, 'pre-open');
    let finish: (value: string) => void = () => { throw new Error('read did not start'); };
    const queryFn = vi.fn(({ signal }: { signal: AbortSignal }) => new Promise<string>((resolve, reject) => {
      signal.addEventListener('abort', () => reject(new Error('cancelled')));
      finish = resolve;
    }));
    const observer = new QueryObserver(client, { queryKey: key, queryFn });
    const unsubscribe = observer.subscribe(() => {});
    try {
      recordTerminalSessionCheck(client, 'all', boundary);
      refreshDueTerminalSessions(client, before);
      expect(queryFn).not.toHaveBeenCalled();
      refreshDueTerminalSessions(client, boundary);
      refreshDueTerminalSessions(client, overlap);
      expect(queryFn).toHaveBeenCalledTimes(1);
      expect(queryFn.mock.calls[0][0].signal.aborted).toBe(false);
      recordTerminalSessionCheck(client, 'all', '2026-12-04T11:30:00+08:00');
      finish('morning');
      await vi.waitFor(() => expect(client.getQueryData(key)).toBe('morning'));
      refreshDueTerminalSessions(client, overlap);
      expect(queryFn).toHaveBeenCalledTimes(1);
    } finally {
      unsubscribe();
      client.clear();
    }
  });

  it('does not repeat a failed boundary check or fetch an unobserved scope', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    client.setQueryData(key, 'pre-open');
    const queryFn = vi.fn().mockRejectedValue(new Error('calendar unavailable'));
    const observer = new QueryObserver(client, { queryKey: key, queryFn });
    recordTerminalSessionCheck(client, 'all', boundary);
    refreshDueTerminalSessions(client, boundary);
    expect(queryFn).not.toHaveBeenCalled();
    const unsubscribe = observer.subscribe(() => {});
    try {
      refreshDueTerminalSessions(client, boundary);
      await vi.waitFor(() => expect(observer.getCurrentResult().isRefetchError).toBe(true));
      client.setQueryData(key, 'new-quote-on-old-session');
      expect(terminalSessionNeedsCheck(client, 'all')).toBe(true);
      refreshDueTerminalSessions(client, overlap);
      expect(queryFn).toHaveBeenCalledTimes(1);
      recordTerminalSessionCheck(client, 'all', '2026-12-04T11:30:00+08:00');
      expect(terminalSessionNeedsCheck(client, 'all')).toBe(false);
    } finally {
      unsubscribe();
      client.clear();
    }
  });
});
