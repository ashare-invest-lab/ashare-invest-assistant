import { act, render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { TerminalResponse, TerminalRow } from '../../api/types';
import { qk } from '../../api/queries';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { server } from '../../mocks/server';
import { TerminalPage } from './TerminalPage';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: () => <div>日 K 图</div> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div>分时图</div> }));

const serverTime = '2026-11-02T10:31:00+08:00';
const securityCode = '999991.SH';
const name = '虚构证券甲';
const price = '12.34';

function terminalResponse(ageMs: number, threshold: unknown) {
  const t = new Date(Date.parse(serverTime) - ageMs).toISOString();
  const row: TerminalRow = {
    security_code: securityCode,
    name,
    security_type: 'stock',
    in_watchlist: true,
    focus: false,
    quote: { price, change_pct: '0.25', amount: '1234', t },
    holding: null,
    suggestion: null,
    active_reason_count: 0,
    max_risk_level: null,
    data_status: 'fresh',
    data_as_of: t,
  };
  const snapshot = {
    account_id: null,
    server_time: serverTime,
    trade_date: '2026-11-02',
    session: 'morning',
    account: null,
    rows: [row],
    truncated: false,
    unread_notifications: 0,
  } satisfies Omit<TerminalResponse, 'stale_threshold_s'>;
  return {
    ...snapshot,
    data_status: 'fresh',
    data_as_of: t,
    gaps: [],
    ...(threshold === undefined ? {} : { stale_threshold_s: threshold }),
  };
}

function closingResponse({ t, observedAt, tradeDate = '2026-11-02', session = 'closed', marker, closePrice }: {
  t: string;
  observedAt: string;
  tradeDate?: string;
  session?: 'closed' | 'pre_open';
  marker?: string;
  closePrice?: string;
}) {
  const snapshot = terminalResponse(0, 60);
  const row = snapshot.rows[0]!;
  const status = closePrice ? 'fresh' : 'stale';
  return {
    ...snapshot,
    trade_date: tradeDate,
    server_time: observedAt,
    session,
    data_status: status,
    data_as_of: t,
    rows: [{
      ...row,
      data_status: status,
      data_as_of: t,
      quote: {
        ...row.quote!, t, price: closePrice ?? price, closing_snapshot_at: marker,
        ...(closePrice ? { formal_close_at: t } : {}),
      },
    }],
  };
}

function renderTerminal() {
  const client = makeQueryClient(true);
  render(
    <AppProviders client={client}>
      <MemoryRouter initialEntries={['/terminal']}>
        <TerminalPage />
      </MemoryRouter>
    </AppProviders>,
  );
  return client;
}

describe('FE-1 GET /terminal HTTP 200 表格灰显与价头状态一致', () => {
  beforeEach(() => {
    vi.setSystemTime(new Date(serverTime));
    server.use(
      http.get(`/api/v1/securities/${securityCode}/bars`, ({ request }) => {
        const params = new URL(request.url).searchParams;
        return HttpResponse.json({
          security_code: securityCode,
          name,
          freq: params.get('freq'),
          adjust: params.get('adjust'),
          pre_close: null,
          adjust_as_of: null,
          next_before: null,
          items: [],
          data_status: 'unavailable',
          data_as_of: null,
          gaps: [],
        });
      }),
      http.get('/api/v1/candidate-signals', () => HttpResponse.json({ items: [], next_cursor: null })),
      http.get('/api/v1/signals', () => HttpResponse.json({ items: [], next_cursor: null })),
      http.get('/api/v1/notifications', () => HttpResponse.json({ items: [], next_cursor: null })),
      http.get('/api/v1/daily-reports', () => HttpResponse.json({ items: [], next_cursor: null })),
    );
  });

  it.each([
    { label: '阈值 60 秒，恰好 60 秒不过期', threshold: 60, ageMs: 60_000, stale: false },
    { label: '阈值 60 秒，超过 1 毫秒即过期', threshold: 60, ageMs: 60_001, stale: true },
    { label: '阈值 10 秒，恰好 10 秒不过期', threshold: 10, ageMs: 10_000, stale: false },
    { label: '阈值 10 秒，超过 1 毫秒且小于 30 秒即过期', threshold: 10, ageMs: 10_001, stale: true },
    { label: '缺阈值，10 秒的报价按过期显示', threshold: undefined, ageMs: 10_000, stale: true },
    { label: '缺阈值，30 秒的报价按过期显示', threshold: undefined, ageMs: 30_000, stale: true },
    { label: '阈值为 JSON null，10 秒的报价按过期显示', threshold: null, ageMs: 10_000, stale: true },
    { label: '阈值为 JSON null，30 秒的报价按过期显示', threshold: null, ageMs: 30_000, stale: true },
    // G-REVIEW-573 裁定 3：非整数 / <1 / 非数值与缺字段同样按 stale。用 1 秒年龄，避免把 1.5 误当作有效阈值而显示「最新」。
    { label: '裁定3：阈值为 0，1 秒的报价按过期显示', threshold: 0, ageMs: 1_000, stale: true },
    { label: '裁定3：阈值为 1.5，1 秒的报价按过期显示', threshold: 1.5, ageMs: 1_000, stale: true },
    { label: '裁定3：阈值为字符串 "30"，1 秒的报价按过期显示', threshold: '30', ageMs: 1_000, stale: true },
    { label: '裁定3：阈值 1 是有效下限，恰好 1 秒不过期', threshold: 1, ageMs: 1_000, stale: false },
  ])('FE-1 $label', async ({ threshold, ageMs, stale }) => {
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json(terminalResponse(ageMs, threshold))));
    renderTerminal();

    const head = await screen.findByTestId('quote-head');
    expect(within(head).getByText(securityCode)).toBeInTheDocument();
    expect(within(head).getByText(price)).toBeInTheDocument();
    const table = screen.getByTestId('watch-table');
    const nameCell = await within(table).findByText(name);
    const row = nameCell.closest<HTMLElement>('.ag-row');
    if (!row) throw new Error('虚构证券缺少表格数据行');
    expect(within(row).getByText(price)).toBeInTheDocument();

    const expectedStatus = stale ? '已过期' : '最新';
    expect({
      watchTableRowStale: row.classList.contains('row-stale'),
      watchTableDataStatus: within(row).getByTestId('data-status-tag').textContent,
      chartPanelQuoteHeadDataStatus: within(head).getByTestId('data-status-tag').textContent,
    }).toEqual({
      watchTableRowStale: stale,
      watchTableDataStatus: expectedStatus,
      chartPanelQuoteHeadDataStatus: expectedStatus,
    });
  });

  it.each([
    ['15:05:00', '15:05'], ['15:30:27', '15:30:27'], ['15:59:00', '15:59'], ['21:14:07', '21:14:07'],
  ])('显示有证盘后报价的真实时间 %s', async (time, clock) => {
    const t = `2026-11-02T${time}+08:00`;
    const observedAt = '2026-11-02T21:15:00+08:00';
    vi.setSystemTime(new Date(observedAt));
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json(closingResponse({ t, marker: t, observedAt }))));
    renderTerminal();

    const table = within(await screen.findByTestId('watch-table'));
    expect(await table.findByText('盘后报价／待日线终值')).toBeInTheDocument();
    expect(table.getByText(clock)).toHaveAttribute('title', `2026-11-02 ${clock}`);
    expect(table.getByText('盘后报价')).toBeInTheDocument();
    expect(table.getByText(price).closest('.ag-row')).not.toHaveClass('row-stale');
    expect(table.queryByText('已过期')).not.toBeInTheDocument();
    expect(table.queryByText('最新')).not.toBeInTheDocument();
  });

  it('个人 15:00 报价没有日线证明时保留真实时点', async () => {
    const t = '2026-11-02T15:00:00+08:00';
    const snapshot = closingResponse({ t, observedAt: '2026-11-02T15:00:05+08:00' });
    snapshot.rows[0]!.data_status = 'fresh';
    vi.setSystemTime(new Date(snapshot.server_time));
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json(snapshot)));
    renderTerminal();
    const table = within(await screen.findByTestId('watch-table'));
    expect(await table.findByText('15:00')).toHaveAttribute('title', '2026-11-02 15:00');
    expect(table.queryByText(/收盘·|收盘价·/)).not.toBeInTheDocument();
  });

  it.each(['next_day', 'formal_close'] as const)('常开终端原位重读报价：%s', async (scenario) => {
    const t = '2026-11-02T15:30:27+08:00';
    let snapshot = closingResponse({ t, marker: t, observedAt: '2026-11-02T15:31:00+08:00' });
    vi.setSystemTime(new Date(snapshot.server_time));
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json(snapshot)));
    const client = renderTerminal();
    const page = await screen.findByTestId('terminal');
    const table = within(await screen.findByTestId('watch-table'));
    expect(await table.findByText('盘后报价／待日线终值')).toBeInTheDocument();
    expect(table.getByText('15:30:27')).toBeInTheDocument();

    if (scenario === 'next_day') {
      snapshot = closingResponse({ t, marker: t, observedAt: '2026-11-03T09:00:00+08:00', tradeDate: '2026-11-03', session: 'pre_open' });
    } else {
      snapshot = closingResponse({ t: '2026-11-02T15:00:00+08:00', observedAt: '2026-11-02T17:10:00+08:00', closePrice: '13.87' });
    }
    vi.setSystemTime(new Date(snapshot.server_time));
    await act(async () => { await client.refetchQueries({ queryKey: qk.terminal('all') }); });

    if (scenario === 'next_day') {
      expect(await within(page).findByText(/交易日 2026-11-03/)).toBeInTheDocument();
      expect(table.getByTestId('data-status-tag')).toHaveTextContent('已过期');
      expect(table.getByText('15:30:27')).toHaveAttribute('title', '2026-11-02 15:30:27');
      expect(table.getByText(price).closest('.ag-row')).toHaveClass('row-stale');
    } else {
      expect(await table.findByText('收盘·2026-11-02')).toBeInTheDocument();
      expect(table.getByText('13.87')).toBeInTheDocument();
      expect(table.queryByText('15:30:27')).not.toBeInTheDocument();
    }
    expect(table.queryByText('盘后报价／待日线终值')).not.toBeInTheDocument();
  });

  it.each([undefined, '2026-11-02T15:29:00+08:00'])('缺证或旧标记与当前报价不匹配：%s', async (marker) => {
    const t = '2026-11-02T15:30:27+08:00';
    const observedAt = '2026-11-02T15:31:00+08:00';
    vi.setSystemTime(new Date(observedAt));
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json(closingResponse({ t, marker, observedAt }))));
    renderTerminal();

    const table = within(await screen.findByTestId('watch-table'));
    expect(await table.findByTestId('data-status-tag')).toHaveTextContent('已过期');
    expect(table.queryByText('盘后报价／待日线终值')).not.toBeInTheDocument();
    expect(table.getByText('15:30:27')).toBeInTheDocument();
  });

  it('带有效证据的非当日整点盘后观察仍过期，不能冒充正式收盘', async () => {
    const t = '2026-11-02T15:00:00+08:00';
    const observedAt = '2026-11-03T15:31:00+08:00';
    vi.setSystemTime(new Date(observedAt));
    server.use(http.get('/api/v1/terminal', () => HttpResponse.json(closingResponse({ t, marker: t, observedAt, tradeDate: '2026-11-03' }))));
    renderTerminal();

    const table = within(await screen.findByTestId('watch-table'));
    expect(await table.findByTestId('data-status-tag')).toHaveTextContent('已过期');
    expect(table.getByText('15:00')).toHaveAttribute('title', '2026-11-02 15:00');
    expect(table.queryByText('盘后报价／待日线终值')).not.toBeInTheDocument();
    expect(table.queryByText(/收盘价·/)).not.toBeInTheDocument();
  });
});
