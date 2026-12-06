import { Blob as NodeBlob, File as NodeFile } from 'node:buffer';
import { createHash, webcrypto } from 'node:crypto';
import { gzipSync } from 'node:zlib';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { qk } from '../api/queries';
import type { DailyReportStock } from '../api/types';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
import { server } from '../mocks/server';
import { DailyReportPage } from './DailyReportPage';
import * as prices from './market/localPrices';

vi.mock('../lib/env', () => ({ IS_MOCK: false }));
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });
beforeEach(() => server.use(http.get('/api/v1/daily-reports/:date/late-market-observation',
  () => HttpResponse.json(null))));

const date = '2026-12-02';
const digest = 'a'.repeat(64);
const user = { id: 'synthetic-one', status: 'approved', role: 'user' };
const row = [1, 700, 901, 612, 806];
const doc = {
  schema: 'tdx-price-v1', usage: 'historical_reference_only',
  source: 'tdx_local', adjustment: 'raw', snapshot_sha256: digest,
  dates: ['2026-12-01', date],
  symbols: { '999991.SH': [row], '999992.SZ': [[0, 700, 901, 612, 799]], '999993.SH': [row] },
};

function stock(code: string, extra: Partial<DailyReportStock> = {}): DailyReportStock {
  return {
    security_code: code, name: '合成证券', close: null, change_pct: null,
    data_status: 'unavailable', max_risk_level: null, suggestion_id: null, suggestion: null,
    change_from_previous: null, change_fields: [], highlights: [], invalidation: [], next_watch: [],
    analysis_snapshot_id: null, dimensions: null, ...extra,
  };
}
const report = {
  date, generated_at: date + 'T17:30:00+08:00', data_status: 'partial', data_as_of: null,
  account_id: null, account: null, market: { regime: null, regime_position_range: null, breadth: null, summary: [] },
  reconciliation: { status: 'not_imported', as_of: null, diff_count: 0, important_count: 0 },
  stocks: [stock('999991.SH')], gaps: [], pending: { plan_drafts: 0, active_reasons: 0 },
  explanation: { source: 'template', text: '合成日报', llm_call_id: null }, evidence: [],
};
const open = '核对本机参考价';
const region = () => screen.getByRole('region', { name: '本机参考价对照' });
const table = () => screen.findByRole('table', { name: '缺价卡对照' });

async function mount(data = {} as Record<string, unknown>, me = user, hash = '') {
  const snapshot = { ...report, ...data };
  const serve = vi.fn(() => HttpResponse.json(snapshot));
  server.use(
    http.get('/api/v1/daily-reports/:date', serve),
    http.get('/api/v1/daily-reports', () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get('/api/v1/me', () => HttpResponse.json(me)),
  );
  const router = createMemoryRouter([{ path: '/daily-reports/:date', element: <DailyReportPage /> }],
    { initialEntries: ['/daily-reports/' + date + hash] });
  const client = makeQueryClient(true);
  render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
  if (snapshot.date === date) await screen.findByRole('region', { name: /^逐股卡片/ });
  return { router, client, serve, snapshot };
}

it('从市场进入日报后在归档返回时定位到账户与市场', async () => {
  await mount({}, user, '#report-context');
  expect(screen.getByRole('region', { name: '账户与市场' })).toHaveFocus();
});

function choose(data: unknown = doc) {
  vi.stubGlobal('Blob', NodeBlob);
  vi.stubGlobal('crypto', webcrypto);
  const raw = gzipSync(JSON.stringify(data));
  const name = createHash('sha256').update(raw).digest('hex') + '.json.gz';
  fireEvent.change(screen.getByLabelText('选择本机价格包'), { target: { files: [new NodeFile([raw], name)] } });
}

it('在旧日报市场栏显示晚到独立报价的原分母和收件时点', async () => {
  const sourceTime = date + 'T15:00:00+08:00';
  const receipt = date + 'T17:29:58+08:00';
  server.use(http.get('/api/v1/daily-reports/:date/late-market-observation', ({ request }) => {
    expect(new URL(request.url).searchParams.get('viewer_id')).toBe(user.id);
    return HttpResponse.json({ trade_date: date, scope: '沪深京上市股票', first_quote_at: sourceTime,
      last_quote_at: sourceTime, fetched_at: receipt, finished_at: date + 'T17:30:01+08:00',
      requested: 3, observed: 2, trading: 2,
      up: 1, flat: 0, down: 1 });
  }));
  const { client, snapshot } = await mount({ stocks: [] });
  const panel = await screen.findByRole('region', { name: '定稿后核实的市场观察' });
  expect(panel).toHaveTextContent('当批请求 3 只，取得有效报价 2 只');
  expect(panel).toHaveTextContent('收件于 ' + date + ' 17:29:58，确证于 ' + date + ' 17:30:01');
  expect(screen.getByTestId('report-no-breadth')).toBeVisible();
  expect(client.getQueryData([...qk.dailyReport(date), user.id])).toEqual(snapshot);
});

it('定稿后正式价格单列，原卡及本机入口保留；收起后重新查询', async () => {
  const value = { security_code: '999991.SH', close: '12.34', fetched_at: date + 'T10:08:12Z' };
  let items = [value];
  let available = true;
  const read = vi.fn(({ request }: { request: Request }) => {
    const params = new URL(request.url).searchParams;
    expect(params.get('viewer_id')).toBe(user.id);
    expect(params.get('generated_at')).toBe(report.generated_at);
    return HttpResponse.json({ checked_at: date + 'T10:09:00Z', licence_available: available, items });
  });
  server.use(http.get('/api/v1/daily-reports/:date/late-closes', read));
  const { client, snapshot } = await mount({ stocks: [stock('999991.SH'), stock('999992.SZ')] });
  const toggle = () => fireEvent.click(screen.getByRole('button', { name: /定稿后正式收盘价/ }));
  expect(read).not.toHaveBeenCalled();
  toggle();
  const prices = await screen.findByRole('table', { name: '定稿后正式价格对照' });
  expect(prices).toHaveTextContent('12.34');
  expect(prices).toHaveTextContent(date + ' 18:08:12');
  expect(prices).toHaveTextContent('无定稿后新价');
  expect(screen.getByTestId('stc-999991.SH')).toHaveTextContent('收盘价 —（缺数据）');
  expect(screen.getByText(open)).toBeVisible();
  expect(client.getQueryData([...qk.dailyReport(date), user.id])).toEqual(snapshot);
  toggle();
  items = [];
  toggle();
  await screen.findByText('尚未查到定稿后首次可见的当日正式收盘价。');
  toggle();
  available = false;
  toggle();
  await screen.findByText('本人行情许可当前不可用，暂时无法核对。');
});

it('切换身份时清除迟到的正式对照响应', async () => {
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  const read = vi.fn(async () => {
    await held;
    return HttpResponse.json({ licence_available: true, checked_at: report.generated_at,
      items: [{ security_code: '999991.SH', close: '77.77', fetched_at: report.generated_at }] });
  });
  server.use(http.get('/api/v1/daily-reports/:date/late-closes', read));
  const { client } = await mount();
  fireEvent.click(screen.getByRole('button', { name: '查看定稿后正式收盘价' }));
  await waitFor(() => expect(read).toHaveBeenCalledOnce());
  act(() => { client.setQueryData(qk.me, { ...user, id: 'synthetic-other' }); });
  await act(async () => { release(); });
  expect(screen.queryByText('77.77')).toBeNull();
  expect(screen.queryByRole('region', { name: '定稿后正式收盘价' })).toBeNull();
});

it('只对照同证券同日的缺价卡，不改归档、缓存、URL，不借昨日或其他市场价格', async () => {
  const { client, router, serve, snapshot } = await mount({
    stocks: [stock('999991.SH'), stock('999991.SZ'), stock('999992.SZ'), stock('999993.SH'),
      stock('999994.SH', { close: '9.23' }), stock('999995.SH', { change_from_previous: 'removed' })],
    gaps: [{ reason: 'suspended', key: 'stocks.999993.SH.bars', message: '当日停牌' }],
  });
  fireEvent.click(screen.getByText(open));
  choose();
  const rows = within(await table()).getAllByRole('row');
  expect(rows).toHaveLength(5);
  expect(rows[1]).toHaveTextContent('8.06');
  expect(rows[2]).toHaveTextContent('未收录该证券代码');
  expect(rows[3]).toHaveTextContent('当日缺少有效价格');
  expect(rows[4]).toHaveTextContent('日报已确认当日停牌');
  expect(screen.getByTestId('stc-999991.SH')).toHaveTextContent('收盘价 —（缺数据）');
  expect(region()).toHaveTextContent('不补旧档、不计入日报');
  expect(client.getQueryData([...qk.dailyReport(date), user.id])).toEqual(snapshot);
  expect(router.state.location.search + router.state.location.hash).toBe('');
  expect(serve).toHaveBeenCalledOnce();
  choose({ ...doc, dates: ['2026-11-27', '2026-11-30'] });
  expect(await table()).toHaveTextContent('没有这个交易日');
  choose({ ...doc, adjustment: 'qfq' });
  await within(region()).findByRole('alert');
  expect(within(region()).queryByRole('table')).toBeNull();
});

it('沪深京包区分名单、整段无记录和可查价，收起清空', async () => {
  await mount({ stocks: ['920999.BJ', '920998.BJ', '920997.BJ'].map(code => stock(code)) });
  fireEvent.click(screen.getByText(open));
  choose({
    ...doc, schema: 'tdx-price-v2', symbols: { ...doc.symbols, '920999.BJ': [row] },
    bj: { base_sha256: digest, whitelist_sha256: digest, generator_sha256: digest, calendar_sha256: digest,
      reference_sha256: digest, decoder_sha256: digest, files: {
        '920999.BJ': { sha256: digest, days: [1] }, '920998.BJ': { sha256: digest, days: [1] },
        '920997.BJ': { sha256: digest, days: [0] },
      } },
  });
  const rows = within(await table()).getAllByRole('row');
  expect(rows[1]).toHaveTextContent('8.06');
  expect(rows[2]).toHaveTextContent('没有通过校验的记录');
  expect(rows[3]).toHaveTextContent('当日不在北交所本地名单内');
  fireEvent.click(screen.getByText('收起并清空本机参考价'));
  fireEvent.click(screen.getByText(open));
  expect(within(region()).queryByRole('table')).toBeNull();
});

it.each([
  [{}, { ...user, id: '' }],
  [{}, { ...user, status: 'pending' }],
  [{ account_id: undefined }, user],
  [{ stocks: [stock('999991.SH', { close: '8.52' })] }, user],
] as const)('身份不符或没有缺价卡不提供核对', async (data, me) => {
  await mount(data, me);
  expect(screen.queryByText(open)).toBeNull();
});

it('返回前一日的日报时隐藏整份快照，重试只展示所选日期', async () => {
  await mount({ date: '2026-12-01' });
  const error = await screen.findByRole('alert', { name: '日报日期不符' });
  expect(error).toHaveTextContent('返回的日报日期与所选日期不符');
  expect(screen.queryByTestId('daily-report')).toBeNull();
  expect(screen.queryByText('不可变快照')).toBeNull();
  expect(screen.queryByTestId('stc-999991.SH')).toBeNull();
  expect(screen.queryByText(open)).toBeNull();
  server.use(http.get('/api/v1/daily-reports/' + date, () => HttpResponse.json(report)));
  fireEvent.click(within(error).getByRole('button', { name: '重试' }));
  expect(await screen.findByText('日报日期 ' + date)).toBeTruthy();
  expect(screen.getByText(open)).toBeTruthy();
});

it('切换本人后同日报告无权限，不能用前一用户迟到的日报开启对照', async () => {
  const { client } = await mount();
  fireEvent.click(screen.getByText(open));
  choose();
  await table();
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  const serve = vi.fn(async () => {
    await held;
    return HttpResponse.json(report);
  });
  server.use(http.get('/api/v1/daily-reports/:date', serve));
  const refresh = client.invalidateQueries({ queryKey: qk.dailyReport(date) });
  await waitFor(() => expect(serve).toHaveBeenCalledOnce());
  server.use(http.get('/api/v1/daily-reports/:date', () => HttpResponse.json({
    error: { code: 'NOT_FOUND', message: '未找到本人日报', details: null, request_id: 'synthetic' },
  }, { status: 404 })));
  act(() => { client.setQueryData(qk.me, { ...user, id: 'synthetic-other' }); });
  await screen.findByText('查看最新一期日报 ›');
  await act(async () => { release(); await refresh; });
  expect(screen.queryByText(open)).toBeNull();
  expect(screen.queryByRole('table', { name: '缺价卡对照' })).toBeNull();
});

it('替换文件、切换用户、账户和同日刷新时，迟到文件都不能污染当前日报', async () => {
  const { client, serve } = await mount();
  const reader = vi.spyOn(prices, 'readFile');
  function delay() {
    let finish!: (value: prices.PriceBook) => void;
    reader.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    choose();
    return () => act(async () => { finish(prices.parsePrices(doc)); });
  }
  fireEvent.click(screen.getByText(open));
  const late = delay();
  choose({ ...doc, symbols: { '999991.SH': [[1, 700, 901, 612, 722]] } });
  expect(await table()).toHaveTextContent('7.22');
  await late();
  expect(await table()).toHaveTextContent('7.22');
  const previous = delay();
  const other = { ...user, id: 'synthetic-two' };
  act(() => { client.setQueryData(qk.me, other); });
  await waitFor(() => expect(serve).toHaveBeenCalledTimes(2));
  fireEvent.click(await screen.findByText(open));
  await previous();
  expect(within(region()).queryByRole('table')).toBeNull();
  choose();
  await table();
  act(() => { client.setQueryData([...qk.dailyReport(date), other.id], { ...report, account_id: 'synthetic-acct' }); });
  fireEvent.click(await screen.findByText(open));
  expect(within(region()).queryByRole('table')).toBeNull();
  const old = delay();
  await act(async () => { await client.invalidateQueries({ queryKey: qk.dailyReport(date) }); });
  expect(serve).toHaveBeenCalledTimes(3);
  fireEvent.click(await screen.findByText(open));
  await old();
  expect(within(region()).queryByRole('table')).toBeNull();
});

it('T-M1206-TZ-01 FE3 等价归档保持四处挂载与请求，微秒修订、账户、查看者各自隔离', async () => {
  const utc = '2026-11-06T18:04:05.123456Z';
  const offset = '2026-11-07T02:04:05.123456+08:00';
  const revised = '2026-11-07T02:04:05.123457+08:00';
  const endpoints = ['late-market-observation', 'late-closes', 'fund-flow-observation'] as const;
  const requests = endpoints.map(() => vi.fn());
  const code = '999991.SH';
  server.use(...endpoints.map((path, i) => http.get('/api/v1/daily-reports/:date/' + path, ({ request }) => {
    const params = new URL(request.url).searchParams;
    requests[i](params.get('generated_at'), params.get('account_id'), params.get('viewer_id'));
    if (path === 'late-market-observation') return HttpResponse.json(null);
    if (path === 'late-closes') return HttpResponse.json({ licence_available: true, checked_at: utc, items: [] });
    return HttpResponse.json({ security_code: code, status: 'no_receipt' });
  })));
  const { client, snapshot } = await mount({ generated_at: utc });
  const key = [...qk.dailyReport(date), user.id];
  // 独立控制真实刷新时钟，避免更新发生在同一毫秒掩盖挂载错误。
  const updatedAt = client.getQueryState(key)!.dataUpdatedAt;
  const update = async (generated_at: string, account_id: string | null) => {
    // 等 React Query 排定的通知提交到组件。
    await act(async () => {
      client.setQueryData(key, { ...snapshot, account_id, generated_at }, { updatedAt });
      await new Promise(resolve => setTimeout(resolve, 0));
    });
  };
  const expand = async () => {
    fireEvent.click(await screen.findByText(open));
    fireEvent.click(screen.getByRole('button', { name: '查看定稿后正式收盘价' }));
    fireEvent.click(screen.getByRole('button', { name: '查看个股资金流原件' }));
    await screen.findByText('本股本期尚无同许可的资金流原件。');
    await screen.findByText('尚未查到定稿后首次可见的当日正式收盘价。');
  };
  await expand();
  const local = region();
  const marketQuery = () => client.getQueryCache().find({ queryKey: ['late-market-observation'], exact: false, type: 'active' });
  const market = marketQuery();
  expect(market).toBeDefined();
  const closeButton = screen.getByRole('button', { name: '收起定稿后正式收盘价' });
  const flow = screen.getByRole('region', { name: '个股资金流原件' });
  await update(offset, null);
  expect(region()).toBe(local);
  expect(screen.getByRole('button', { name: '收起定稿后正式收盘价' })).toBe(closeButton);
  expect(screen.getByRole('region', { name: '个股资金流原件' })).toBe(flow);
  expect(marketQuery()).toBe(market);
  requests.forEach(read => expect(read.mock.calls).toEqual([[utc, null, user.id]]));

  // 同归档只改目标证券，固定缓存更新时间，使刷新只能来自组件的证券依赖。
  act(() => {
    client.setQueryData(key, { ...snapshot, generated_at: offset,
      stocks: [...snapshot.stocks, stock('999992.SH')] }, { updatedAt });
  });
  await screen.findByText(open);
  await waitFor(() => requests.slice(1).forEach(read =>
    expect(read.mock.calls).toEqual([[utc, null, user.id], [offset, null, user.id]])));
  expect(requests[0]).toHaveBeenCalledOnce();
  expect(marketQuery()).toBe(market);

  await update(revised, null);
  await expand();
  await update(revised, 'synthetic-account');
  await expand();
  const other = 'synthetic-viewer';
  act(() => {
    client.setQueryData([...qk.dailyReport(date), other], { ...snapshot, generated_at: revised, account_id: 'synthetic-account' });
    client.setQueryData(qk.me, { ...user, id: other });
  });
  await expand();
  requests.forEach((read, i) => expect(read.mock.calls).toEqual([
    [utc, null, user.id], ...(i === 0 ? [] : [[offset, null, user.id]]), [revised, null, user.id], [revised, 'synthetic-account', user.id],
    [revised, 'synthetic-account', other],
  ]));

  const otherKey = [...qk.dailyReport(date), other];
  act(() => { client.setQueryData(otherKey, client.getQueryData(otherKey), {
    updatedAt: client.getQueryState(otherKey)!.dataUpdatedAt + 1,
  }); });
  await screen.findByText(open);
  expect(screen.queryByRole('region', { name: '本机参考价对照' })).toBeNull();
});

it.each(['bad-time', '2026-11-06T18:04:05.123456', null])(
  'T-M1206-TZ-01 FE3 无法识别的归档时间 %s 不开启对照或附属请求', async generated_at => {
    const read = vi.fn(() => HttpResponse.json(null));
    server.use(http.get('/api/v1/daily-reports/:date/late-market-observation', read));
    await mount({ generated_at });
    expect(screen.queryByText(open)).toBeNull();
    expect(screen.queryByRole('button', { name: /查看定稿后正式收盘价|查看个股资金流原件/ })).toBeNull();
    expect(read).not.toHaveBeenCalled();
  },
);
