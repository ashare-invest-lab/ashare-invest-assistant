import type { QueryClient } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import type { QuoteItem } from '../api/types';
import { applyStreamEvent } from '../app/streamEvents';
import { server } from '../mocks/server';

export const code = '999991.SH';
export const other = '999992.SH';
export const t = '2026-11-02T15:00:00+08:00';
export const utc = '2026-11-02T07:00:00Z';
export const clock = '2026-11-02T17:20:00+08:00';
export const quote: QuoteItem = {
  security_code: code, name: '虚构证券甲', price: '10.00', change_pct: '1.00', amount: '100.00',
  volume: '500', t, data_as_of: t, data_status: 'stale', gaps: [],
};

export function empty(reason: 'data_licence_unavailable' | 'no_source' | 'not_yet_published'): QuoteItem {
  return {
    ...quote, price: null, change_pct: null, amount: null, volume: null, t: null, data_as_of: null,
    data_status: 'unavailable', gaps: [{ key: 'quotes', reason, message: '虚构行情缺口' }],
  };
}

// 每次发布新实体都改变验证器。只对与当前实体相符的条件头发送无体 304。
export function serveQuotes(initial: object[], otherItems?: object[]) {
  const requests: { validator: string | null; status: number }[] = [];
  let version = 1;
  let items = initial;
  server.use(http.get('/api/v1/quotes', ({ request }) => {
    const requestedCode = new URL(request.url).searchParams.get('codes');
    const responseItems = requestedCode === other && otherItems ? otherItems : items;
    const validator = request.headers.get('If-None-Match');
    const etag = '"f5-' + version + '"';
    const status = validator === etag ? 304 : 200;
    requests.push({ validator, status });
    return status === 304 ? new HttpResponse(null, { status, headers: { ETag: etag } })
      : HttpResponse.json({ items: responseItems }, { headers: { ETag: etag } });
  }));
  return { requests, publish(next: object[]) { items = next; version++; } };
}

export function frame(client: QueryClient, patch: Partial<{ security_code: string; price: string; t: string; amount: string }> = {}) {
  const item = { security_code: code, name: '虚构证券新名', price: '11.00', change_pct: '1.0', amount: '100', t, ...patch };
  applyStreamEvent(client, { type: 'quote', id: null, data: { items: [item], data_as_of: item.t } }, Date.parse(clock));
}

export function heartbeat(client: QueryClient) {
  applyStreamEvent(client, { type: 'heartbeat', id: null, data: { at: clock } }, Date.parse(clock));
}
