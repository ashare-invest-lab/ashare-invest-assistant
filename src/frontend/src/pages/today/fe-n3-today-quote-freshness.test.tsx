import { render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { TodayResponse } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { server } from '../../mocks/server';
import { TodayPage } from './TodayPage';

const tradeDate = '2026-11-02';
const serverTime = `${tradeDate}T10:31:00+08:00`;
const securityCode = '999992.SH';
const price = '12.34';

function todayResponse(ageMs: number, threshold: unknown) {
  const t = new Date(Date.parse(serverTime) - ageMs).toISOString();
  const emptyList = { items: [], more: false };
  const snapshot = {
    account_id: null,
    server_time: serverTime,
    trade_date: tradeDate,
    session: 'morning',
    market: { regime: null, regime_position_range: null, data_status: 'fresh' },
    focus: {
      items: [{
        security_code: securityCode,
        name: '虚构证券乙',
        security_type: 'stock',
        in_watchlist: false,
        focus: true,
        quote: { price, change_pct: '0.25', amount: '1234', t },
        holding: null,
        suggestion: null,
        active_reason_count: 0,
        max_risk_level: null,
        data_status: 'fresh',
        data_as_of: t,
      }],
      more: false,
    },
    pending_plan_drafts: emptyList,
    released_reasons: emptyList,
    risk_flags: emptyList,
    invalidations_today: emptyList,
    daily_report: { date: tradeDate, status: 'not_yet' },
    reconciliation: { status: 'not_imported', as_of: null, diff_count: 0, important_count: 0 },
    unread_notifications: 0,
    alerts: emptyList,
    plan_triggers: emptyList,
    data_gaps: emptyList,
    evidence: [],
  } satisfies Omit<TodayResponse, 'stale_threshold_s'>;
  return { ...snapshot, data_as_of: t, ...(threshold === undefined ? {} : { stale_threshold_s: threshold }) };
}

describe('N3 Today 页重点关注表的报价状态', () => {
  beforeEach(() => {
    vi.setSystemTime(new Date(serverTime));
    server.use(http.get('/api/v1/watchlist', () => HttpResponse.json({ items: [], caps: { watchlist: 100, focus: 10 } })));
  });

  it.each([
    { label: '阈值为 0，年龄 1 秒', threshold: 0, ageMs: 1_000, stale: true },
    { label: '阈值为 1.5，年龄 1 秒', threshold: 1.5, ageMs: 1_000, stale: true },
    { label: '阈值为字符串 "30"，年龄 1 秒', threshold: '30', ageMs: 1_000, stale: true },
    { label: '阈值为 null，年龄 1 秒', threshold: null, ageMs: 1_000, stale: true },
    { label: '缺阈值字段，年龄 1 秒', threshold: undefined, ageMs: 1_000, stale: true },
    { label: '阈值为 10 秒，年龄恰好 10 秒', threshold: 10, ageMs: 10_000, stale: false },
    { label: '阈值为 10 秒，年龄超过 10 秒 1 毫秒', threshold: 10, ageMs: 10_001, stale: true },
    { label: '阈值为 1 秒，年龄恰好 1 秒', threshold: 1, ageMs: 1_000, stale: false },
  ])('$label', async ({ threshold, ageMs, stale }) => {
    server.use(http.get('/api/v1/today', () => HttpResponse.json(todayResponse(ageMs, threshold))));
    render(
      <AppProviders client={makeQueryClient(true)}>
        <MemoryRouter initialEntries={['/today']}>
          <TodayPage />
        </MemoryRouter>
      </AppProviders>,
    );

    const focus = await screen.findByTestId('today-focus');
    const row = within(focus).getByRole('row', { name: (name) => name.includes(securityCode) });
    const cells = within(row);
    expect(cells.getByText(price)).toBeInTheDocument();
    expect(cells.getByTestId('data-status-tag').textContent).toBe(stale ? '已过期' : '最新');
    expect(cells.queryByText(stale ? '最新' : '已过期')).not.toBeInTheDocument();
  });
});
