import { aggregateFixtureAsOf } from '../../test/aggregateFixtureAsOf';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { getGridApi, type GridApi } from 'ag-grid-community';
import { http, HttpResponse } from 'msw';
import { onTestFinished } from 'vitest';
import { useState } from 'react';
import { qk, useTerminal } from '../../api/queries';
import type { StreamEventMap } from '../../api/streamTypes';
import type { TerminalResponse, TerminalRow } from '../../api/types';
import { applyStreamEvent } from '../../app/streamEvents';
import { isQuoteStale, quoteCloseTagText, quoteFreshnessAt } from '../../lib/quoteDisplay';
import { server } from '../../mocks/server';
import { WatchTable } from './WatchTable';

const key = qk.terminal('all');
const code = '999991.SH';
const close = '2026-10-30T15:00:00+08:00';
const monday = '2026-11-02T10:31:00+08:00';
const threshold = 30;
const staleCell = (price: string, dateOrClose: string, time = '') => `${price}${time}已过期 ·${dateOrClose}`;

// 全部证券和行情均为虚构夹具。日期与盘口时点均按北京时间构造。
function row(t: string, fields: Partial<TerminalRow> = {}): TerminalRow {
  return {
    security_code: code, name: '虚构证券', security_type: 'stock', in_watchlist: true, focus: false,
    quote: { t, price: '12.34', change_pct: '1', amount: '100' }, data_status: 'fresh', data_as_of: t,
    holding: null, suggestion: null, active_reason_count: 0, max_risk_level: null, ...fields,
  };
}

function formalRow(t: string): TerminalRow {
  const item = row(t);
  return { ...item, quote: { ...item.quote!, formal_close_at: t } };
}

function snapshot(rows: TerminalRow[], server_time = monday, session: TerminalResponse['session'] = 'morning', trade_date = server_time.slice(0, 10)): TerminalResponse {
  return { ...aggregateFixtureAsOf(rows), rows, server_time, session, trade_date, stale_threshold_s: threshold, account: null, account_id: null, truncated: false, unread_notifications: 0 };
}

function LiveWatch() {
  const { data, isLoading } = useTerminal('all');
  const [selected, setSelected] = useState<string | null>(null);
  return <WatchTable
    rows={data?.rows ?? []} loading={isLoading} scope="all" onScope={() => {}}
    selected={selected} onSelect={(item) => setSelected(item.security_code)} onOpen={() => {}}
    serverTime={data?.server_time} session={data?.session} tradeDate={data?.trade_date} staleThresholdS={data?.stale_threshold_s}
  />;
}

async function openWatch(initial: TerminalResponse, revalidatedAt?: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  let response = initial;
  const etag = 'W/"synthetic-watch"';
  const reads: (string | null)[] = [];
  server.use(http.get('/api/v1/terminal', ({ request }) => {
    const match = request.headers.get('If-None-Match');
    reads.push(match);
    const headers = { ETag: etag };
    if (match === etag && revalidatedAt && response === initial) {
      return new HttpResponse(null, { status: 304, headers: { ...headers, Date: revalidatedAt } });
    }
    return HttpResponse.json(response, { headers: revalidatedAt ? headers : {} });
  }));

  // jsdom 没有布局。给视口尺寸，真实 AG Grid 才能计算滚动和虚拟行。
  const layout = [
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 900, 300)),
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(300),
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(300),
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(900),
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(900),
  ];
  onTestFinished(() => layout.forEach((mock) => mock.mockRestore()));
  const view = render(<QueryClientProvider client={client}><LiveWatch /></QueryClientProvider>);
  onTestFinished(() => { view.unmount(); client.clear(); });
  const table = screen.getByTestId('watch-table');
  const cell = (id: string) => table.querySelector(`[row-id="${id}"] [col-id="price"]`);
  const gridApi = () => getGridApi(table.querySelector('[grid-id]')) as GridApi<TerminalRow> | undefined;
  await waitFor(() => {
    expect(gridApi()?.getDisplayedRowCount()).toBe(initial.rows.length);
    expect(cell(initial.rows[0].security_code)).toBeInTheDocument();
  });
  const api = gridApi()!;
  const cache = () => client.getQueryData<TerminalResponse>(key)!;
  const quote = (t: string, { id = code, price = '12.34', change_pct = '1' } = {}) => {
    const items: StreamEventMap['quote']['items'] = [{ security_code: id, name: '虚构证券', t, price, change_pct, amount: '100' }];
    applyStreamEvent(client, { id: t, type: 'quote', data: { items, data_as_of: t } });
  };
  const heartbeat = (at: string) => applyStreamEvent(client, { id: null, type: 'heartbeat', data: { at } }, Date.parse(at));
  const read = async (next?: TerminalResponse) => {
    if (next) response = { ...next, ...aggregateFixtureAsOf(next.rows) };
    await client.refetchQueries({ queryKey: key }, { throwOnError: true });
  };
  const expectCell = async (id: string, expected: Partial<TerminalRow>, label: string) => {
    const cached = cache().rows.find((item) => item.security_code === id);
    expect(cached).toMatchObject(expected);
    await waitFor(() => {
      expect(gridApi()).toBe(api);
      expect(api.getRowNode(id)?.data).toBe(cached);
      expect(cell(id)?.textContent).toBe(label);
    });
  };
  return { api, cell, cache, client, quote, heartbeat, read, reads, expectCell };
}

describe('G-FE-watch-sameprice 真实现价单元格', () => {
  it('同价盘中 SSE 替换旧收盘标签，随后验证新鲜同价、变价、同价反向和倒序回放', async () => {
    const initial = formalRow(close);
    const watch = await openWatch(snapshot([initial]));
    const originalNode = watch.api.getRowNode(code);
    await watch.expectCell(code, { quote: initial.quote, data_status: 'stale' }, staleCell('12.34', '收盘价·10-30'));

    const oldIntraday = '2026-11-02T10:00:00+08:00';
    act(() => watch.quote(oldIntraday));
    await watch.expectCell(code, { quote: row(oldIntraday).quote, data_status: 'stale' }, staleCell('12.34', '2026-11-02', '10:00'));
    expect(watch.cell(code)?.querySelector('[data-testid="quote-stale-tag"]')).toBeNull();

    const fresh = '2026-11-02T10:30:55+08:00';
    act(() => watch.quote(fresh));
    await watch.expectCell(code, { quote: row(fresh).quote, data_status: 'fresh' }, '12.34');
    const latest = '2026-11-02T10:30:56+08:00';
    act(() => watch.quote(latest, { price: '13.00' }));
    await watch.expectCell(code, { quote: { ...row(latest).quote!, price: '13.00' }, data_status: 'fresh' }, '13.00');
    expect(watch.cell(code)?.querySelector('.watch-quote-main > span')).toHaveClass('up');

    const reversed = { ...row(latest).quote!, price: '13.00', change_pct: '-1' };
    act(() => watch.quote(latest, { price: '13.00', change_pct: '-1' }));
    await watch.expectCell(code, { quote: reversed }, '13.00');
    await waitFor(() => expect(watch.cell(code)?.querySelector('.watch-quote-main > span')).toHaveClass('down'));

    const cached = watch.cache();
    act(() => watch.quote(oldIntraday, { price: '99.00' }));
    expect(watch.cache()).toBe(cached);
    await watch.expectCell(code, { quote: reversed }, '13.00');
    expect(watch.api.getRowNode(code)).toBe(originalNode);
    expect(watch.api.getCellValue({ rowNode: originalNode!, colKey: 'price' })).toBe(13);
  });

  it('空报价保留空值，ETF 同价保留三位小数，零价仍可排序', async () => {
    const etf = '999992.SH';
    const watch = await openWatch(snapshot([
      row(monday, { quote: null, data_status: 'unavailable' }),
      row(monday, { security_code: etf, security_type: 'etf', quote: { ...row(monday).quote!, price: '1.20' } }),
    ]));
    await watch.expectCell(code, { quote: null }, '—');
    expect(watch.api.getCellValue({ rowNode: watch.api.getRowNode(code)!, colKey: 'price' })).toBeNull();
    await watch.expectCell(etf, { security_type: 'etf' }, '1.200');
    const next = '2026-11-02T10:31:01+08:00';
    act(() => watch.quote(next, { id: etf, price: '1.200', change_pct: '-1' }));
    await watch.expectCell(etf, { quote: { ...row(next).quote!, price: '1.200', change_pct: '-1' } }, '1.200');
    await waitFor(() => expect(watch.cell(etf)?.querySelector('.watch-quote-main > span')).toHaveClass('down'));

    act(() => watch.quote(next, { id: etf, price: '0' }));
    await watch.expectCell(etf, { quote: { ...row(next).quote!, price: '0' } }, '0.000');
    expect(watch.api.getCellValue({ rowNode: watch.api.getRowNode(etf)!, colKey: 'price' })).toBe(0);
    const zero = watch.cache();
    act(() => watch.quote(next, { id: etf, price: '' }));
    // B5：空串整项拒收，缓存、零价单元格及排序值保持。
    expect(watch.cache()).toBe(zero);
    await watch.expectCell(etf, { quote: { ...row(next).quote!, price: '0' } }, '0.000');
    expect(watch.api.getCellValue({ rowNode: watch.api.getRowNode(etf)!, colKey: 'price' })).toBe(0);
  });

  it('周五心跳让周四的同价同 t 报价分别补出原收盘日和原盘中时点', async () => {
    const thursdayClose = '2026-10-29T15:00:00+08:00';
    const thursdayIntraday = '2026-10-29T14:59:45+08:00';
    const rows = [formalRow(thursdayClose), row(thursdayIntraday, { security_code: '999992.SH' })];
    const watch = await openWatch(snapshot(rows, '2026-10-29T18:00:00+08:00', 'closed'));
    await watch.expectCell(code, { quote: rows[0].quote, data_status: 'fresh' }, '12.34收盘·2026-10-29');
    await watch.expectCell('999992.SH', { quote: rows[1].quote, data_status: 'fresh' }, '12.34');

    for (const at of ['2026-10-30T10:31:00+08:00', '2026-10-31T00:00:05+08:00']) {
      act(() => watch.heartbeat(at));
      const freshness = quoteFreshnessAt(watch.client, watch.cache());
      expect(freshness.now).toEqual(new Date(at));
      expect(isQuoteStale(thursdayClose, freshness)).toBe(true);
      expect(quoteCloseTagText('fresh', thursdayClose, freshness)).toBe('收盘价·10-29');
      expect(quoteCloseTagText('fresh', thursdayIntraday, freshness)).toBeNull();
      await watch.expectCell(code, { quote: rows[0].quote, data_status: 'stale' }, staleCell('12.34', '收盘价·10-29'));
      await watch.expectCell('999992.SH', { quote: rows[1].quote, data_status: 'stale' }, staleCell('12.34', '2026-10-29', '14:59:45'));
    }
  });

  it.each([
    ['同日闭市', '2026-10-30T18:00:00+08:00', 'closed'],
    ['可信非交易日快照', '2026-10-31T18:00:00+08:00', 'non_trading_day'],
  ] as const)('%s保留周五收盘至同周末，下一周末过期', async (_, serverTime, session) => {
    const item = formalRow(close);
    const watch = await openWatch(snapshot([item], serverTime, session, '2026-10-30'));
    const fresh = { quote: item.quote, data_status: 'fresh' } as const;
    const freshLabel = session === 'closed' ? '12.34收盘·2026-10-30' : '12.34';
    await watch.expectCell(code, fresh, freshLabel);
    act(() => watch.heartbeat(`${serverTime.slice(0, 10)}T18:00:40+08:00`));
    expect(isQuoteStale(close, quoteFreshnessAt(watch.client, watch.cache()))).toBe(false);
    await watch.expectCell(code, fresh, freshLabel);

    act(() => watch.heartbeat('2026-11-01T12:00:00+08:00'));
    const weekend = quoteFreshnessAt(watch.client, watch.cache());
    expect(weekend).toEqual({ now: new Date('2026-11-01T12:00:00+08:00'), session, tradeDate: '2026-10-30', staleThresholdS: threshold });
    expect(isQuoteStale(close, weekend)).toBe(false);
    await watch.expectCell(code, fresh, freshLabel);

    act(() => watch.heartbeat('2026-11-07T12:00:00+08:00'));
    const later = quoteFreshnessAt(watch.client, watch.cache());
    expect(later).toEqual({ now: new Date('2026-11-07T12:00:00+08:00'), staleThresholdS: threshold });
    expect(quoteCloseTagText('fresh', close, later)).toBe('收盘价·10-30');
    await watch.expectCell(code, { quote: item.quote, data_status: 'stale' }, staleCell('12.34', '收盘价·10-30'));
  });

  it.each([
    ['午休', '2026-11-02T12:10:00+08:00', 'lunch_break', '2026-11-02', '2026-11-02T11:29:20+08:00', '11:29:20', '2026-11-02T11:29:50+08:00'],
    ['盘前可信参考日', '2026-11-02T08:55:00+08:00', 'pre_open', '2026-10-30', '2026-10-30T14:59:00+08:00', '14:59', close],
  ] as const)('%s按快照参考时点重新显示同价报价', async (_, now, session, tradeDate, old, shortTime, fresh) => {
    const watch = await openWatch(snapshot([row(old)], now, session, tradeDate));
    const freshness = quoteFreshnessAt(watch.client, watch.cache());
    expect(isQuoteStale(old, freshness)).toBe(true);
    await watch.expectCell(code, { quote: row(old).quote, data_status: 'stale' }, staleCell('12.34', old.slice(0, 10), shortTime));

    act(() => watch.quote(fresh));
    expect(isQuoteStale(fresh, freshness)).toBe(false);
    await watch.expectCell(code, { quote: row(fresh).quote, data_status: 'fresh' }, '12.34');
  });

  it('仅快照时钟推进时按新列定义判断精确收盘、前后相邻时点和未来时点', async () => {
    const rows = [
      formalRow(close),
      row('2026-10-30T14:59:59+08:00', { security_code: '999992.SH' }),
      row('2026-10-30T15:00:01+08:00', { security_code: '999993.SH' }),
      row('2026-10-30T16:00:00+08:00', { security_code: '999994.SH' }),
      row('2026-11-02T15:00:00+08:00', { security_code: '999995.SH', data_status: 'stale' }),
    ];
    const initial = snapshot(rows, '2026-10-30T14:59:58+08:00', 'afternoon');
    const watch = await openWatch(initial);
    for (const item of rows.slice(0, 4)) await watch.expectCell(item.security_code, { quote: item.quote, data_status: 'fresh' }, '12.34');
    await watch.expectCell('999995.SH', { quote: rows[4].quote, data_status: 'stale' }, staleCell('12.34', '2026-11-02', '15:00'));

    const next = { ...initial, server_time: '2026-10-30T15:01:00+08:00' };
    await act(() => watch.read(next));
    const freshness = quoteFreshnessAt(watch.client, watch.cache());
    expect(freshness).toEqual({ now: next.server_time, session: next.session, tradeDate: next.trade_date, staleThresholdS: threshold });
    const labels = ['收盘价·10-30', '14:59:59', '15:00:01', '', '15:00'];
    for (const [index, item] of rows.entries()) {
      const stale = index < 3 || index === 4;
      expect(isQuoteStale(item.quote!.t, freshness)).toBe(index < 3);
      expect(quoteCloseTagText(stale ? 'stale' : 'fresh', item.quote!.t, freshness)).toBe(index === 0 ? labels[0] : null);
      await watch.expectCell(item.security_code, { quote: item.quote, data_status: stale ? 'stale' : 'fresh' }, index === 0 ? staleCell('12.34', labels[0])
        : stale ? staleCell('12.34', item.quote!.t.slice(0, 10), labels[index]) : '12.34');
    }
  });

  it('同批 SSE、心跳和 304 只刷已提交的现价格，并保留排序、选中、滚动与虚拟化', async () => {
    const firstT = '2026-11-02T10:30:51+08:00';
    const neighborT = '2026-11-02T10:30:59+08:00';
    const rows = Array.from({ length: 100 }, (_, index) => {
      const t = index === 45 ? firstT : index === 46 ? neighborT : monday;
      return row(t, { security_code: `SYN-${index}`, quote: { ...row(t).quote!, price: String(index + 1) } });
    });
    const target = rows[45].security_code;
    const neighbor = rows[46].security_code;
    const untouched = rows[47].security_code;
    const initial = snapshot(rows);
    const watch = await openWatch(initial, 'Mon, 02 Nov 2026 02:31:30 GMT');
    const { api, cell } = watch;
    const sortPrice = () => fireEvent.click(screen.getByText('现价'));
    const sortedPrices = () => {
      const prices: (number | null | undefined)[] = [];
      api.forEachNodeAfterFilterAndSort((node) => prices.push(api.getCellValue({ rowNode: node, colKey: 'price' })));
      return prices;
    };
    const prices = rows.map((item) => Number(item.quote!.price));
    sortPrice();
    await waitFor(() => {
      expect(api.getColumnState().find((column) => column.colId === 'price')?.sort).toBe('asc');
      expect(sortedPrices()).toEqual(prices);
    });
    sortPrice();
    const descending = [...prices].reverse();
    await waitFor(() => expect(sortedPrices()).toEqual(descending));
    expect(api.getColumnState().find((column) => column.colId === 'price')?.sort).toBe('desc');

    const targetNode = api.getRowNode(target)!;
    act(() => api.ensureIndexVisible(targetNode.rowIndex!, 'top'));
    await watch.expectCell(target, { quote: rows[45].quote }, '46.00');
    const beforeSelection = cell(untouched);
    expect(beforeSelection).toBeInTheDocument();
    fireEvent.click(cell(target)!);
    // 选中会重绘行；等非目标现价格也完成这次重绘，再记录行情批次的比较基准。
    await waitFor(() => {
      expect(cell(target)?.closest('.ag-row')).toHaveClass('row-selected');
      expect(cell(untouched)?.textContent).toBe('48.00');
      expect(cell(untouched)).not.toBe(beforeSelection);
    });
    const scrollTop = api.getVerticalPixelRange().top;
    expect(scrollTop).toBeGreaterThan(0);
    expect(api.getRenderedNodes().length).toBeLessThan(40);
    const untouchedData = api.getRowNode(untouched)?.data;
    const untouchedCell = cell(untouched);
    expect(untouchedCell?.textContent).toBe('48.00');
    const enqueue = vi.spyOn(api, 'applyTransactionAsync');
    const refresh = vi.spyOn(api, 'refreshCells');

    // 逐次让 React 提交缓存更新，保留同一个尚未提交的 AG Grid 异步批次。
    // 只控制批处理的定时器，让 304 请求沿真实的异步调度完成。
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const tick = async () => { await act(async () => { await vi.advanceTimersByTimeAsync(2); }); };
    const latest = '2026-11-02T10:30:55+08:00';
    act(() => watch.quote('2026-11-02T10:30:52+08:00', { id: target, price: '46' }));
    await tick();
    act(() => watch.quote(latest, { id: target, price: '46', change_pct: '-1' }));
    await tick();
    act(() => watch.heartbeat('2026-11-02T10:31:29+08:00'));
    await tick();
    expect(watch.cache().rows[45]).toMatchObject({ quote: { t: latest }, data_status: 'stale' });
    expect(watch.cache().rows[46].data_status).toBe('fresh');
    const before304 = watch.cache().rows[45];
    await act(() => watch.read());
    await tick();
    expect(watch.reads).toEqual([null, 'W/"synthetic-watch"']);
    expect(quoteFreshnessAt(watch.client, watch.cache()).now).toEqual(new Date('2026-11-02T10:31:30+08:00'));
    expect(watch.cache().rows[46].data_status).toBe('stale');
    expect(watch.cache().rows[45]).toBe(before304);
    expect(before304.data_as_of).toBe(latest);
    // 304 保留目标行报价及截至，第四次事务仅邻行因计龄更新。
    expect(enqueue.mock.calls.map(([transaction]) => transaction.update?.map((item) => item.security_code)))
      .toEqual([[target], [target], [target], [neighbor]]);
    expect(targetNode.data?.quote?.t).toBe(firstT);
    expect(api.getRowNode(neighbor)?.data?.data_status).toBe('fresh');
    expect(cell(target)?.textContent).toBe('46.00');
    expect(refresh).not.toHaveBeenCalled();

    act(() => api.flushAsyncTransactions());
    await tick();
    const committed = watch.cache();
    act(() => watch.quote(firstT, { id: target, price: '999' }));
    await tick();
    expect(watch.cache()).toBe(committed);
    expect(enqueue).toHaveBeenCalledTimes(4);
    vi.useRealTimers();
    const targetQuote = { ...rows[45].quote!, t: latest, change_pct: '-1' };
    await watch.expectCell(target, { quote: targetQuote, data_status: 'stale' }, staleCell('46.00', '2026-11-02', '10:30:55'));
    await watch.expectCell(neighbor, { quote: rows[46].quote, data_status: 'stale' }, staleCell('47.00', '2026-11-02', '10:30:59'));
    expect(refresh).toHaveBeenCalledExactlyOnceWith({ rowNodes: [targetNode, api.getRowNode(neighbor)], columns: ['price'], force: true });
    expect(cell(target)?.querySelector('.watch-quote-main > span')).toHaveClass('down');
    expect(watch.cache().rows[47]).toBe(untouchedData);
    expect(api.getRowNode(untouched)?.data).toBe(untouchedData);
    expect(cell(untouched)).toBe(untouchedCell);
    expect(cell(untouched)?.textContent).toBe('48.00');
    expect(api.getVerticalPixelRange().top).toBe(scrollTop);
    expect(cell(target)?.closest('.ag-row')).toHaveClass('row-selected');
    expect(sortedPrices()).toEqual(descending);

    const added = row(monday, { security_code: 'SYN-NEW', quote: { ...row(monday).quote!, price: '0' } });
    const [, ...remaining] = watch.cache().rows;
    const reordered = [added, ...remaining.reverse()];
    await act(() => watch.read({ ...initial, rows: reordered }));
    await waitFor(() => {
      expect(watch.cache().rows.map((item) => item.security_code)).toEqual(reordered.map((item) => item.security_code));
      expect(api.getRowNode(rows[0].security_code)).toBeUndefined();
      expect(api.getRowNode(added.security_code)?.data).toBe(watch.cache().rows[0]);
      expect(sortedPrices()).toEqual([...descending.slice(0, -1), 0]);
    });
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(api.getVerticalPixelRange().top).toBe(scrollTop);
    expect(cell(target)?.closest('.ag-row')).toHaveClass('row-selected');

    act(() => api.ensureIndexVisible(0, 'top'));
    await waitFor(() => expect(cell(target)).toBeNull());
    expect(api.getRenderedNodes().length).toBeLessThan(40);
    const fresh = '2026-11-02T10:31:20+08:00';
    act(() => watch.quote(fresh, { id: target, price: '46' }));
    const cached = watch.cache().rows.find((item) => item.security_code === target);
    expect(cached).toMatchObject({ quote: { ...targetQuote, t: fresh, change_pct: '1' }, data_status: 'fresh' });
    await waitFor(() => expect(targetNode.data).toBe(cached));
    expect(cell(target)).toBeNull();
    act(() => api.ensureIndexVisible(targetNode.rowIndex!, 'top'));
    await watch.expectCell(target, { quote: cached!.quote, data_status: 'fresh' }, '46.00');
    expect(cell(target)?.closest('.ag-row')).toHaveClass('row-selected');
    expect(api.getRowNode(target)).toBe(targetNode);

    sortPrice();
    await waitFor(() => {
      expect(api.getDisplayedRowAtIndex(0)?.id).toBe(added.security_code);
      expect(api.getDisplayedRowAtIndex(1)?.id).toBe(rows[99].security_code);
    });
  });
});
