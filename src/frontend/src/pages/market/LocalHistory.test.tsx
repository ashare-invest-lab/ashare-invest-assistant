import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { LocalHistory } from './LocalHistory';
import { findCode, parsePrices, readFile } from './localPrices';

const old = [0, 700, 900, 600, 750];
const last = [1, 701, 910, 610, 780];
const fixture = {
  schema: 'tdx-price-v1', usage: 'historical_reference_only',
  source: 'tdx_local', adjustment: 'raw', snapshot_sha256: '1'.repeat(64),
  dates: ['2026-12-01', '2026-12-02'],
  symbols: { '999991.SH': [old], '999992.SZ': [old, last] },
};
afterEach(cleanup);

describe('本机历史行情', () => {
  it('校验原始来源、日期、整数分和日内价格顺序', () => {
    for (const change of [
      { usage: 'latest' }, { source: 'mairui' }, { adjustment: 'qfq' },
      { dates: ['2026-02-30'] }, { dates: [...fixture.dates].reverse() }, { dates: [] },
      { snapshot_sha256: '456' }, { symbols: {} }, { symbols: { '999991.BJ': [old] } },
      ...[[old, old], [last, old], [[2, 7, 8, 6, 7]], [[1, 7, 8, 9, 7]], [[1, 1, 1, 0, 1]],
        [[1, 6, 9, 5, 7.1]], [[0, 5, 8, 6, 7]], [[0, 7, 7, 7, null]],
      ].map(rows => ({ symbols: { '999991.SH': rows } })),
    ]) expect(() => parsePrices({ ...fixture, ...change })).toThrow();
  });
  it('同号双市场不替用户选择', () => {
    const data = parsePrices({ ...fixture, symbols: { '999991.SH': [old], '999991.SZ': [last] } });
    expect(findCode(data, '999991')).toBeUndefined();
    expect(findCode(data, '999991.sz')).toBe('999991.SZ');
  });
  it('缺日与空代码不搬前日价或上只证券价格', () => {
    const back = vi.fn();
    render(<LocalHistory initialBook={parsePrices(fixture)} back={back} />);
    expect(screen.getAllByText('—')).toHaveLength(4);
    fireEvent.click(screen.getByText('上一日'));
    expect(screen.getByText('7.50')).toBeTruthy();
    fireEvent.click(screen.getByText('下一日'));
    expect(screen.queryByText('7.50')).toBeNull();
    const input = screen.getByLabelText('证券代码');
    fireEvent.change(input, { target: { value: '999992' } });
    expect(screen.getByText('7.80')).toBeTruthy();
    fireEvent.change(input, { target: { value: '' } });
    expect(screen.queryByText('7.80')).toBeNull();
    fireEvent.click(screen.getByText('返回市场概览'));
    expect(back).toHaveBeenCalledOnce();
  });
  it('无有效文件名先拒绝，不留上一份价格', async () => {
    const file = new File(['x'], 'unknown.json.gz');
    await expect(readFile(file)).rejects.toThrow();
    render(<LocalHistory />);
    fireEvent.change(screen.getByLabelText('打开本机价格包'), { target: { files: [file] } });
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.queryByText('开盘（元）')).toBeNull();
  });
});
