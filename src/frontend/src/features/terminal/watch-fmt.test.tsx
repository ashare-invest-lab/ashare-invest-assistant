import { readFileSync } from 'node:fs';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { TerminalRow } from '../../api/types';
import { WatchTable } from './WatchTable';

const names = ['虚构股票甲', '虚构股票乙', '虚构股票丙', '虚构股票丁'];
const freshTime = '2026-11-02T10:30:45+08:00';
const oldTime = '2026-10-30T07:12:05Z';
const styles = readFileSync('src/styles.css', 'utf8');

type Options = { weight?: unknown; amount?: string | null; status?: TerminalRow['data_status']; holding?: boolean };

function row(index: number, options: Options = {}): TerminalRow {
  const { weight, amount = '1234', status = 'fresh', holding = true } = options;
  const t = status === 'stale' ? oldTime : freshTime;
  return {
    security_code: `${999993 + index}.SH`,
    name: names[index],
    security_type: 'stock',
    in_watchlist: true,
    focus: false,
    quote: status === 'unavailable' ? null : { price: '12.34', change_pct: '0.25', amount, t },
    holding: holding ? {
      qty: '100', sellable_qty: '100', cost_price: '10', weight_pct: weight as string,
      pnl: null, pnl_pct: null, security_type: 'stock', estimated: false,
    } : null,
    suggestion: null,
    active_reason_count: 0,
    max_risk_level: null,
    data_status: status,
    data_as_of: status === 'unavailable' ? null : t,
  };
}

function renderWatch(rows: TerminalRow[], { serverTime = '2026-11-02T10:31:00+08:00', session = 'morning', staleThresholdS = 30 } = {}) {
  const noop = () => undefined;
  render(<WatchTable rows={rows} loading={false} scope="all" selected={null} onScope={noop} onSelect={noop} onOpen={noop}
    serverTime={serverTime} tradeDate="2026-11-02" session={session} staleThresholdS={staleThresholdS} />);
  return screen.getByTestId('watch-table');
}

async function cell(table: HTMLElement, r: TerminalRow, column: string) {
  await within(table).findByText(r.name);
  const node = table.querySelector<HTMLElement>(`[row-id="${r.security_code}"] [col-id="${column}"]`);
  if (!node) throw new Error(`缺少 ${r.name} 的 ${column} 单元格`);
  return node;
}

function rowIndex(cell: HTMLElement) {
  return Number(cell.closest('[row-index]')?.getAttribute('row-index') ?? NaN);
}

describe('WatchTable 行情与持仓格式', () => {
  it('持仓占比四舍五入到最多两位小数', async () => {
    const long = row(0, { weight: '12.3456' });
    const tiny = row(1, { weight: '0.001' });
    const table = renderWatch([long, tiny]);
    expect(await cell(table, long, 'weight')).toHaveTextContent(/^12\.35%$/);
    expect(await cell(table, tiny, 'weight')).toHaveTextContent(/^0(?:\.0{1,2})?%$/);
  });

  it('相同显示精度的占比按原值排序且只对超过 20 的原值告警', async () => {
    const low = row(0, { weight: '19.996' });
    const exact = row(1, { weight: '20' });
    const high = row(2, { weight: '20.004' });
    const table = renderWatch([low, exact, high]);
    const lowCell = await cell(table, low, 'weight');
    const exactCell = await cell(table, exact, 'weight');
    const highCell = await cell(table, high, 'weight');
    const header = within(table).getByText('持仓占比');
    fireEvent.click(header);
    fireEvent.click(header);
    await waitFor(() => {
      expect(rowIndex(highCell)).toBeLessThan(rowIndex(exactCell));
      expect(rowIndex(exactCell)).toBeLessThan(rowIndex(lowCell));
    });
    for (const item of [lowCell, exactCell, highCell]) expect(item).toHaveTextContent(/^20(?:\.0{1,2})?%$/);
    expect(highCell.querySelector('.warn')).toBeInTheDocument();
    expect(exactCell.querySelector('.warn')).toBeNull();
    expect(lowCell.querySelector('.warn')).toBeNull();
  });

  it.each([null, undefined, '', ' ', 'NaN', 'Infinity', Infinity])('占比 %s 缺值与真零区分，缺值排序在有效值之后', async (weight) => {
    const missing = row(0, { weight });
    const zero = row(1, { weight: '0' });
    const negative = row(2, { weight: '-1' });
    const noHolding = row(3, { holding: false });
    const table = renderWatch([missing, zero, negative, noHolding]);
    const missingCell = await cell(table, missing, 'weight');
    const negativeCell = await cell(table, negative, 'weight');
    expect(missingCell).toHaveTextContent(/^—$/);
    expect(await cell(table, noHolding, 'weight')).toHaveTextContent(/^—$/);
    expect(await cell(table, zero, 'weight')).toHaveTextContent(/^0(?:\.0{1,2})?%$/);
    const header = within(table).getByText('持仓占比');
    fireEvent.click(header);
    fireEvent.click(header);
    await waitFor(() => expect(rowIndex(negativeCell)).toBeLessThan(rowIndex(missingCell)));
  });

  it.each([
    ['120000000', '1.20亿元'], ['12000', '1.2万元'], ['1234', '1234元'], [null, '—'], ['0', '0元'],
  ])('成交额 %s 显示为 %s', async (amount, expected) => {
    const item = row(0, { amount });
    expect((await cell(renderWatch([item]), item, 'amount')).textContent).toBe(expected);
  });

  it('运行样式不对 row-stale 整行或整行单元格设置 0.42 透明度或灰度', () => {
    const wholeRowOrCells = /\.row-stale(?:\s+(?:td|\.ag-cell))?\s*\{([^}]*)\}/g;
    for (const [, declarations] of styles.matchAll(wholeRowOrCells)) {
      expect(declarations).not.toMatch(/opacity\s*:\s*0?\.42\b|grayscale\s*\(/i);
    }
  });

  it.each(['stale', 'fresh'] as const)('加载运行样式后过期行（行状态 %s）及其所有单元格保持正常透明度与色彩', async (status) => {
    // Vitest 禁用了 CSS 处理，将运行版原文挂入 jsdom 验证实际计算样式。
    const stylesheet = document.createElement('style');
    stylesheet.textContent = styles;
    document.head.append(stylesheet);
    try {
      const old = row(1, { status });
      old.quote = { ...old.quote!, t: oldTime };
      const table = renderWatch([old]);
      const price = await cell(table, old, 'price');
      const rowParts = table.querySelectorAll<HTMLElement>(`[row-id="${old.security_code}"]`);
      expect(price.closest('.row-stale')).toBeInTheDocument();
      for (const part of rowParts) {
        expect(part).toHaveClass('row-stale');
        for (const element of [part, ...part.querySelectorAll('[role="gridcell"]')]) {
          const { opacity, filter } = getComputedStyle(element);
          expect(opacity).toMatch(/^(?:1)?$/);
          expect(filter).not.toContain('grayscale');
        }
      }
    } finally {
      stylesheet.remove();
    }
  });

  it.each(['stale', 'fresh'] as const)('旧报价（行状态 %s）在现价列可见日期与过期标记', async (status) => {
    const fresh = row(0);
    const old = { ...row(1, { status }), quote: { ...row(1).quote!, t: oldTime } };
    const absent = row(2, { status: 'unavailable' });
    const table = renderWatch([fresh, old, absent]);
    const oldPrice = await cell(table, old, 'price');
    expect(within(oldPrice).getByText('12.34')).toBeVisible();
    expect(within(oldPrice).getByText('2026-10-30')).toBeVisible();
    expect(within(oldPrice).getByText('已过期 ·')).toBeVisible();
    expect(oldPrice).toHaveTextContent('2026-10-30');
    expect(oldPrice).toHaveTextContent('15:12:05');
    expect(oldPrice).toHaveTextContent('已过期');
    expect(oldPrice).not.toHaveTextContent('收盘价');
    expect(await cell(table, old, 'ds')).toHaveTextContent('已过期');
    expect(await cell(table, fresh, 'price')).toHaveTextContent(/^12\.34$/);
    expect(await cell(table, absent, 'price')).toHaveTextContent(/^—$/);
  });

  it('收盘回落保留收盘日期并在现价列标记已过期，表脚说明标记位置', async () => {
    const old = row(1, { status: 'stale' });
    old.quote = { ...old.quote!, t: '2026-10-30T15:00:00+08:00', formal_close_at: '2026-10-30T15:00:00+08:00' };
    const price = await cell(renderWatch([old]), old, 'price');
    expect(within(price).getByText('12.34')).toBeVisible();
    expect(within(price).getByTestId('quote-stale-tag')).toHaveTextContent('收盘价·10-30');
    expect(within(price).getByText('已过期 ·')).toBeVisible();
    expect(screen.getByText(/过期行情在现价列标记「已过期」/)).toBeVisible();
  });

  it('当天 fresh 收盘价在现价列显示收盘和交易日，数据列仍为最新', async () => {
    const item = row(0);
    const close = '2026-11-02T15:00:00+08:00';
    item.quote = { ...item.quote!, t: close, formal_close_at: close };
    const table = renderWatch([item], { serverTime: '2026-11-02T17:15:00+08:00', session: 'closed' });
    const price = await cell(table, item, 'price');
    expect(within(price).getByText('收盘·2026-11-02')).toBeVisible();
    expect(price).not.toHaveTextContent('已过期');
    expect(price.querySelector('.watch-quote-stale')).toBeNull();
    expect(await cell(table, item, 'ds')).toHaveTextContent('最新');
  });

  it.each([
    ['盘中', '2026-11-02T10:30:00+08:00', 18_000],
    ['收盘前一秒', '2026-11-02T14:59:59+08:00', 30],
    ['收盘后一秒', '2026-11-02T15:00:01+08:00', 30],
    ['收盘后亚毫秒', '2026-11-02T15:00:00.000001+08:00', 30],
  ] as const)('闭市后仍为最新的%s报价不显示收盘', async (_label, t, staleThresholdS) => {
    const item = row(0);
    item.quote = { ...item.quote!, t };
    const table = renderWatch([item], { serverTime: '2026-11-02T17:15:00+08:00', session: 'closed', staleThresholdS });
    const price = await cell(table, item, 'price');
    expect(price).not.toHaveTextContent(/收盘|已过期/);
    expect(await cell(table, item, 'ds')).toHaveTextContent('最新');
  });
});

describe('M1206-RT-02 r4 F1', () => {
  it('两行数据徽标取共同截至，现价保留各自的报价时点', async () => {
    const a = row(0, { status: 'stale' });
    const b = row(1, { status: 'stale' });
    b.quote = { ...b.quote!, t: freshTime };
    const table = renderWatch([a, b]);
    for (const item of [a, b]) expect(await cell(table, item, 'ds')).toHaveTextContent('数据时间 2026-10-30 15:12');
    expect(await cell(table, a, 'price')).toHaveTextContent('15:12:05');
    expect(await cell(table, b, 'price')).toHaveTextContent('10:30:45');
  });

  it('只有建议时点、null 和垃圾串分别显示在真实数据单元格', async () => {
    const suggestion: TerminalRow['suggestion'] = {
      id: 'synthetic', created_at: freshTime, status: 'active', consensus: 'none', actions: [],
      executability_status: 'not_applicable', divergent_dimensions: [], top_score: null,
    };
    const only = { ...row(0), quote: null, suggestion, data_as_of: freshTime };
    const absent = { ...row(1), data_as_of: null };
    const invalid = { ...row(2), data_as_of: 'invalid' };
    const table = renderWatch([only, absent, invalid]);
    expect(await cell(table, only, 'ds')).toHaveTextContent('数据时间 2026-11-02 10:30');
    expect(await cell(table, absent, 'ds')).not.toHaveTextContent('数据时间');
    expect(await cell(table, invalid, 'ds')).toHaveTextContent('数据时间未知');
  });

  it('待日线终值的价格与数据单元格保留盘后文案', async () => {
    const close = '2026-11-02T15:00:00+08:00';
    const item = row(0);
    item.quote = { ...item.quote!, t: close, closing_snapshot_at: close };
    const table = renderWatch([item], { serverTime: '2026-11-02T16:10:00+08:00', session: 'closed' });
    expect(await cell(table, item, 'price')).toHaveTextContent('盘后报价／待日线终值');
    expect(await cell(table, item, 'ds')).toHaveTextContent(/^盘后报价$/);
  });
});
