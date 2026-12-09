import { QueryClient } from '@tanstack/react-query';
import { expect, it } from 'vitest';
import { mk } from '../api/marketQueries';
import { qk } from '../api/queries';
import type { CachedTerminalResponse, CachedTodayResponse, Gap, QuoteItem } from '../api/types';
import { applyStreamEvent, createStreamConsumer } from './streamEvents';

const security = { security_code: '999991.SH', name: '虚构证券' };
const t = '2026-11-02T15:15:00+08:00';
const utc = '2026-11-02T07:15:00Z';
const values = { price: '10.00', change_pct: '1.2', amount: '200', t };
const evidence = { closing_snapshot_at: t, formal_close_at: t };
const pending: Gap = { key: 'quotes.close_pending', reason: 'not_yet_published', message: '待日线终值' };
const otherGap: Gap = { key: 'quotes.volume', reason: 'no_source', message: '虚构缺口' };

it.each([
  { label: '纯等值异串', time: utc, delta: { price: '10.0' }, keep: true, numbered: true },
  { label: '同原串清幅', time: t, delta: { change_pct: null }, keep: true, numbered: true },
  { label: '同原串清额', time: t, delta: { amount: null }, keep: true, numbered: true },
  { label: '有号异串清幅', time: utc, delta: { change_pct: null }, keep: false, numbered: true },
  { label: '有号异串清额', time: utc, delta: { amount: null }, keep: false, numbered: true },
  { label: '无号直接投影等值异串', time: utc, delta: {}, keep: false, numbered: false },
])('B4 $label 时三处缓存按同一规则处理收盘证据', ({ time, delta, keep, numbered }) => {
  const client = new QueryClient();
  const shell = { trade_date: '2026-11-02', server_time: t, account_id: null, session: 'closed', stale_threshold_s: 30, gaps: [] };
  const row = { ...security, quote: { ...values, ...evidence }, data_status: 'stale', data_as_of: t };
  const terminalKey = qk.terminal('all');
  const stockKey = mk.quote(security.security_code);
  client.setQueryData(terminalKey, { ...shell, rows: [row] });
  client.setQueryData(qk.today, { ...shell, focus: { items: [row], more: false } });
  client.setQueryData(stockKey, {
    ...security, ...values, ...evidence, volume: null, data_status: 'stale', data_as_of: t, gaps: [otherGap, pending],
  });

  const item = { ...security, ...values, ...delta, t: time };
  const payload = { data_as_of: time, items: [item] };
  if (numbered) {
    const consume = createStreamConsumer(client);
    expect(consume({ id: '1', event: 'quote', data: JSON.stringify(payload) })).toBe(true);
  } else {
    applyStreamEvent(client, { id: null, type: 'quote', data: payload }, Date.parse(t));
  }

  const stock = client.getQueryData<QuoteItem>(stockKey);
  const terminal = client.getQueryData<CachedTerminalResponse>(terminalKey)?.rows[0];
  const today = client.getQueryData<CachedTodayResponse>(qk.today)?.focus.items[0];
  const expected = { ...values, ...delta, price: values.price, t: keep ? t : time };
  for (const quote of [stock, terminal?.quote, today?.quote]) {
    expect(quote).toMatchObject(expected);
    if (keep) {
      expect(quote).toMatchObject(evidence);
    } else {
      expect(quote).not.toHaveProperty('closing_snapshot_at');
      expect(quote).not.toHaveProperty('formal_close_at');
    }
  }
  for (const row of [stock, terminal, today]) expect(row?.data_as_of).toBe(expected.t);
  expect(stock?.gaps).toEqual(keep ? [otherGap, pending] : [otherGap]);
});
