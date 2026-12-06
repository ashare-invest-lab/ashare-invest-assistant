import { render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { expect, it, vi } from 'vitest';
import type { TerminalResponse, TerminalRow } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { server } from '../../mocks/server';
import { qk } from '../../api/queries';
import type { ChartMarker } from '../../components/charts/chartBase';
import { ChartPanel } from './ChartPanel';

vi.mock('../../components/charts/KlineChart', () => ({ KlineChart: ({ markers }: { markers: ChartMarker[] }) =>
  <div data-testid="日线标记" data-days={JSON.stringify(markers.map(m => m.time))}>日 K 图</div> }));
vi.mock('../../components/charts/IntradayChart', () => ({ IntradayChart: () => <div>分时图</div> }));

const code = '999991.SH';
const tradeDate = '2026-11-02';
const officialAt = '2026-11-02T15:00:00+08:00';
const observedAt = '2026-11-02T15:30:27+08:00';
const oldAt = '2026-10-30T15:00:00+08:00';
const closedAt = '2026-11-02T17:15:00+08:00';
const pending = '盘后报价／待日线终值';

type Scenario = {
  title: string;
  t: string;
  clock: string;
  session: TerminalResponse['session'];
  status: TerminalRow['data_status'];
  proof?: 'formal' | 'observation' | 'wrong_observation';
  statusText: string;
  sourceLabel?: string;
  expiry: boolean;
  businessTime: string;
};

const cases: Scenario[] = [
  { title: '当日个人报价在 15:00 仍是个人报价', t: officialAt, clock: '2026-11-02T15:00:01+08:00',
    session: 'closed', status: 'fresh', statusText: '最新', expiry: false, businessTime: '2026-11-02 15:00' },
  { title: '正确批据显示盘后和待日线', t: observedAt, clock: closedAt, session: 'closed', status: 'stale',
    proof: 'observation', statusText: '盘后报价', sourceLabel: pending, expiry: false, businessTime: '2026-11-02 15:30:27' },
  { title: '只到普通盘后帧，旧批证不贴给新报价', t: observedAt, clock: closedAt, session: 'closed',
    status: 'stale', proof: 'wrong_observation', statusText: '已过期', expiry: true, businessTime: '2026-11-02 15:30:27' },
  { title: '正式日线接替较晚盘后观察', t: officialAt, clock: closedAt, session: 'closed',
    status: 'fresh', proof: 'formal', statusText: '最新', sourceLabel: '收盘·2026-11-02', expiry: false, businessTime: '2026-11-02 15:00' },
  { title: '旧日正式值显示真正的收盘日期', t: oldAt, clock: closedAt, session: 'closed',
    status: 'stale', proof: 'formal', statusText: '已过期', sourceLabel: '收盘价·10-30', expiry: true, businessTime: '2026-10-30 15:00' },
  { title: '真的盘中时效过期', t: '2026-11-02T10:00:09+08:00', clock: '2026-11-02T10:01:00+08:00',
    session: 'morning', status: 'fresh', statusText: '已过期', expiry: true, businessTime: '2026-11-02 10:00:09' },
  { title: '真正不可用，旧证据不能覆盖服务端状态', t: observedAt, clock: closedAt, session: 'closed',
    status: 'unavailable', proof: 'observation', statusText: '不可用', expiry: false, businessTime: '2026-11-02 15:30:27' },
  { title: '跨日旧盘后值从待日线恢复为真过期', t: '2026-10-30T15:30:27+08:00', clock: closedAt, session: 'closed',
    status: 'stale', proof: 'observation', statusText: '已过期', expiry: true, businessTime: '2026-10-30 15:30:27' },
];

it.each(cases)('图表价头独立验证：$title', async ({ t, clock, session, status, proof, statusText, sourceLabel, expiry, businessTime }) => {
  const row: TerminalRow = {
    security_code: code, name: '合成价头', security_type: 'stock', in_watchlist: true, focus: false,
    quote: {
      t, price: '12.34', change_pct: '0.50', amount: '1088',
      ...(proof === 'formal' ? { formal_close_at: t } : {}),
      ...(proof === 'observation' ? { closing_snapshot_at: t } : {}),
      ...(proof === 'wrong_observation' ? { closing_snapshot_at: officialAt } : {}),
    },
    holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
    // 组级状态时点可能比当前报价早，价头必须沿当前标的报价 t。
    data_status: status, data_as_of: '2026-10-29T09:30:00+08:00',
  };
  server.use(
    http.get(`/api/v1/securities/${code}/bars`, ({ request }) => HttpResponse.json({
      security_code: code, items: [], gaps: [], data_status: 'unavailable',
      freq: new URL(request.url).searchParams.get('freq'), data_as_of: '2026-10-29T09:30:00+08:00',
    })),
    http.get('/api/v1/signals', () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get('/api/v1/candidate-signals', () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  render(<AppProviders client={makeQueryClient(true)}>
    <MemoryRouter>
      <ChartPanel row={row} suggestion={undefined} tradeDate={tradeDate} serverTime={clock} session={session} staleThresholdS={30} />
    </MemoryRouter>
  </AppProviders>);

  const head = within(await screen.findByTestId('quote-head'));
  expect(head.getByText('合成价头')).toBeInTheDocument();
  expect(head.getByText('12.34')).toBeInTheDocument();
  expect(head.getByText('成交额 1088')).toBeInTheDocument();
  if (sourceLabel) expect(head.getByText(sourceLabel, { exact: true })).toBeInTheDocument();
  else expect(head.queryByText(/收盘价·|收盘·|待日线终值/)).toBeNull();
  expect(head.getByText(statusText, { exact: true })).toBeInTheDocument();
  expect(head.queryByText('已过期', { exact: true }) !== null).toBe(expiry);
  if (sourceLabel?.startsWith('收盘价·')) {
    expect(head.getByText(`数据时间 ${businessTime}`, { exact: true })).toBeInTheDocument();
  } else {
    expect(head.getByTitle(businessTime)).toBeInTheDocument();
  }
});

async function markerDays(times: (string | undefined)[]) {
  const client = makeQueryClient(true);
  client.setQueryData(qk.candidateSignals(code), { items: times.map(created_at => ({
    state: 'open', strategy_name: '合成', proposed_action: 'buy', created_at,
  })) });
  server.use(http.get(`/api/v1/securities/${code}/bars`, ({ request }) => HttpResponse.json({
    security_code: code, items: [], gaps: [], data_status: 'fresh', adjust: 'qfq',
    freq: new URL(request.url).searchParams.get('freq'), data_as_of: null,
  })));
  const row: TerminalRow = {
    security_code: code, name: '合成标记', security_type: 'stock', in_watchlist: true, focus: false, quote: null,
    holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null,
    data_status: 'unavailable', data_as_of: null,
  };
  render(<AppProviders client={client}><MemoryRouter>
    <ChartPanel row={row} suggestion={undefined} />
  </MemoryRouter></AppProviders>);
  const chart = await screen.findByTestId('日线标记');
  return JSON.parse(chart.getAttribute('data-days')!);
}

it.each([
  ['America/Denver', 11], ['Asia/Shanghai', 2],
] as const)('T-M1206-TZ-01 FE1 %s 浏览器按北京自然日标记', async (zone, localHour) => {
  vi.stubEnv('TZ', zone);
  try {
    const utc = '2026-11-06T18:04:05.123456Z';
    expect(new Date(utc).getHours()).toBe(localHour);
    expect(await markerDays([utc, '2026-11-07T02:04:05.123456+08:00',
      '2026-11-06T15:59:59.999999Z', '2026-11-06T16:00:00Z',
      '2026-12-31T23:59:59.999999+08:00', '2026-12-31T16:00:00Z',
      'bad-time', '2026-11-06T18:04:05.123456',
    ])).toEqual(['2026-11-07', '2026-11-07', '2026-11-06', '2026-11-07', '2026-12-31', '2027-01-01']);
  } finally { vi.unstubAllEnvs(); }
});

it('T-M1206-TZ-01 FE1 缺 created_at 时跳过标记', async () => {
  expect(await markerDays([undefined])).toEqual([]);
});

it('T-M1206-TZ-01 FE1 空候选集没有标记', async () => {
  expect(await markerDays([])).toEqual([]);
});
