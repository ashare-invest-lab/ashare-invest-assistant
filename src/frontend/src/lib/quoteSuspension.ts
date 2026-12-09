import type { QuoteItem } from '../api/types';

export function isQuoteSuspended(quote: QuoteItem | null | undefined): boolean {
  return quote?.gaps?.some((gap) => gap.reason === 'suspended') ?? false;
}
