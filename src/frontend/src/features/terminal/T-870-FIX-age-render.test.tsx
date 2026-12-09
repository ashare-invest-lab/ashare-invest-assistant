import { render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { expect, it, vi } from 'vitest';
import type { TerminalResponse, TerminalRow } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { applyStreamEvent } from '../../app/streamEvents';
import { DATA_STATUS } from '../../i18n/labels';
import { server } from '../../mocks/server';
import { actOnQueryUpdate } from '../../test/timing';
import { TerminalPage } from './TerminalPage';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div /> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div /> }));

it('B1 WatchTable 与 ChartPanel 显示超龄盘中报价的过期文字', async () => {
  const tradeDate = '2026-11-02';
  const initialTime = `${tradeDate}T10:30:00+08:00`;
  const at = `${tradeDate}T10:31:00+08:00`;
  const t = `${tradeDate}T10:30:10+08:00`;
  const security = { security_code: '999991.SH', name: '虚构证券' };
  const oldQuote = { price: '86.90', change_pct: '1.0', amount: '1000', t: initialTime };
  const row: TerminalRow = {
    ...security, quote: oldQuote, security_type: 'stock', in_watchlist: true, focus: true,
    holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
    data_status: 'fresh', data_as_of: initialTime,
  };
  const snapshot: TerminalResponse = {
    account_id: null, account: null, trade_date: tradeDate, server_time: initialTime, session: 'morning',
    stale_threshold_s: 30, rows: [row], truncated: false, unread_notifications: 0,
  };
  server.use(
    http.get('/api/v1/terminal', () => HttpResponse.json(snapshot)),
    http.get('/api/v1/securities/:code/bars', () => HttpResponse.json({
      ...security, freq: 'd', adjust: 'qfq', pre_close: null, adjust_as_of: null, next_before: null,
      items: [], data_status: 'unavailable', data_as_of: null, gaps: [],
    })),
  );
  vi.setSystemTime(new Date(initialTime));
  const client = makeQueryClient(true);
  render(<AppProviders client={client}><MemoryRouter><TerminalPage /></MemoryRouter></AppProviders>);
  const chart = within(await screen.findByTestId('quote-head'));
  const table = within(screen.getByTestId('watch-table'));
  expect(chart.getByText(oldQuote.price)).toBeVisible();
  expect(await table.findByText(oldQuote.price)).toBeVisible();
  expect(chart.queryByText(DATA_STATUS.stale.text)).not.toBeInTheDocument();
  expect(table.queryByText(DATA_STATUS.stale.text)).not.toBeInTheDocument();

  const item = { ...security, ...oldQuote, price: '77.77', t };
  await actOnQueryUpdate(() => {
    applyStreamEvent(client, { type: 'heartbeat', id: null, data: { at } }, Date.parse(at));
    applyStreamEvent(client, { type: 'quote', id: '1', data: { data_as_of: t, items: [item] } }, Date.parse(at));
  });
  expect(chart.getByText(item.price)).toBeVisible();
  expect(await table.findByText(item.price)).toBeVisible();
  expect(chart.getByText(DATA_STATUS.stale.text)).toBeVisible();
  const staleLabel = table.getByText(new RegExp(DATA_STATUS.stale.text), { selector: '.watch-quote-stale' });
  expect(staleLabel).toBeVisible();
  expect(screen.queryByTestId('quote-stale-tag')).not.toBeInTheDocument();
});
