import { clearEtagCache } from '../api/client';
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
  clearEtagCache();
  clearQuoteObservation(client);
  clearTerminalSessionChecks(client);
  client.clear();
}
