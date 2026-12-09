import { render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { expect, it, vi } from 'vitest';
import type { TodayResponse } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { applyStreamEvent } from '../../app/streamEvents';
import { DATA_STATUS } from '../../i18n/labels';
import { server } from '../../mocks/server';
import { actOnQueryUpdate } from '../../test/timing';
import { TodayPage } from './TodayPage';

it('B1 今日关注行显示超龄盘中报价的过期文字', async () => {
  const date = '2026-11-02';
  const initialTime = `${date}T10:30:00+08:00`;
  const at = `${date}T10:31:00+08:00`;
  const t = `${date}T10:30:10+08:00`;
  const security = { security_code: '999991.SH', name: '虚构证券' };
  const oldQuote = { price: '86.90', change_pct: '1.0', amount: '1000', t: initialTime };
  const empty = { items: [], more: false };
  const snapshot: TodayResponse = {
    account_id: null, trade_date: date, server_time: initialTime, session: 'morning', stale_threshold_s: 30,
    market: { regime: null, regime_position_range: null, data_status: 'fresh' },
    focus: { items: [{
      ...security, quote: oldQuote, security_type: 'stock', in_watchlist: false, focus: true,
      holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
      data_status: 'fresh', data_as_of: initialTime,
    }], more: false },
    pending_plan_drafts: empty, released_reasons: empty, risk_flags: empty, invalidations_today: empty,
    daily_report: { date, status: 'not_yet' },
    reconciliation: { status: 'not_imported', as_of: null, diff_count: 0, important_count: 0 },
    unread_notifications: 0, alerts: empty, plan_triggers: empty, data_gaps: empty, evidence: [],
  };
  server.use(
    http.get('/api/v1/today', () => HttpResponse.json(snapshot)),
    http.get('/api/v1/watchlist', () => HttpResponse.json({ items: [], caps: { watchlist: 100, focus: 10 } })),
  );
  vi.setSystemTime(new Date(initialTime));
  const client = makeQueryClient(true);
  render(<AppProviders client={client}><MemoryRouter><TodayPage /></MemoryRouter></AppProviders>);
  const focus = within(await screen.findByTestId('today-focus'));
  const row = within(focus.getByRole('row', { name: /999991\.SH/ }));
  expect(row.getByText(oldQuote.price)).toBeVisible();
  expect(row.queryByText(DATA_STATUS.stale.text)).not.toBeInTheDocument();

  const item = { ...security, ...oldQuote, price: '77.77', t };
  await actOnQueryUpdate(() => {
    applyStreamEvent(client, { type: 'heartbeat', id: null, data: { at } }, Date.parse(at));
    applyStreamEvent(client, { type: 'quote', id: '1', data: { data_as_of: t, items: [item] } }, Date.parse(at));
  });
  expect(row.getByText(item.price)).toBeVisible();
  expect(row.getByText(DATA_STATUS.stale.text)).toBeVisible();
});
