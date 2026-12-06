import { Blob as NodeBlob, File as NodeFile } from 'node:buffer';
import { createHash, webcrypto } from 'node:crypto';
import { gzipSync } from 'node:zlib';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { LocalHistory } from './LocalHistory';
import { findCode, parseHistoryPrices, parsePrices, readFile, startDay } from './localPrices';

const old = [0, 700, 900, 600, 750];
const last = [1, 701, 910, 610, 780];
const fixture = {
  schema: 'tdx-price-v1', usage: 'historical_reference_only',
  source: 'tdx_local', adjustment: 'raw', snapshot_sha256: '1'.repeat(64),
  dates: ['2026-12-01', '2026-12-02'],
  symbols: { '999991.SH': [old], '999992.SZ': [old, last] },
};
const indexFixture = {
  schema: 'tdx-index-price-v1', usage: 'historical_reference_only',
  source: 'tdx_local', unit: 'points', code: '000300.SH',
  source_sha256: '2'.repeat(64), calendar_sha256: '3'.repeat(64),
  registered_at: '2026-12-05T12:34:56Z',
  dates: ['2026-12-03', '2026-12-04'],
  bars: [[0, 123400, 123800, 123300, 123456]],
};

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('本机历史行情', () => {
  it('仅离线页能用完整日期链接选择包内交易日', () => {
    const date = { protocol: 'file:', hash: '#day=2026-12-01' };
    expect(startDay(fixture.dates, date)).toBe(0);
    expect(startDay(fixture.dates, { ...date, protocol: 'https:' })).toBe(1);
    expect(startDay(fixture.dates)).toBe(1);
    for (const hash of ['#day=2026-11-30', '#day=2026-12-1', '#day=2026-12-01&x=y']) {
      expect(startDay(fixture.dates, { ...date, hash })).toBe(1);
    }
  });
  const hash = '2'.repeat(64);
  const origin = {
    base_sha256: hash, whitelist_sha256: hash, generator_sha256: hash, calendar_sha256: hash,
    reference_sha256: hash, decoder_sha256: hash, files: { '920999.BJ': { sha256: hash, days: [1] } },
  };
  const v2 = { ...fixture, schema: 'tdx-price-v2', bj: origin,
    symbols: { ...fixture.symbols, '920999.BJ': [last] } };
  it('分交易日统计包内有价证券，名单内缺价不计入北交所', () => {
    const files = { ...origin.files, '920998.BJ': { sha256: hash, days: [0, 1] } };
    render(<LocalHistory initialBook={parsePrices({ ...v2, bj: { ...origin, files } })} />);
    const section = screen.getByRole('region', { name: '所选交易日的本地参考' });
    expect(section.textContent).toContain('2026-12-02 包内有价 2 只');
    expect(section.textContent).toContain('沪市 0 只深市 1 只北交所 1 只');
    fireEvent.click(screen.getByText('上一日'));
    expect(section.textContent).toContain('2026-12-01 包内有价 2 只');
    expect(section.textContent).toContain('沪市 1 只深市 1 只北交所 0 只');
    expect(section.textContent).toContain('无法计算上市池覆盖率');
  });
  it('北交所只读名单内原价，同号跨市场要求后缀', () => {
    const book = parsePrices(v2);
    expect(findCode(book, '920999')).toBe('920999.BJ');
    const both = parsePrices({ ...v2, symbols: { ...v2.symbols, '920999.SH': [old] } });
    expect(findCode(both, '920999')).toBeUndefined();
    expect(findCode(both, '920999.bj')).toBe('920999.BJ');
    render(<LocalHistory initialBook={book} />);
    fireEvent.change(screen.getByLabelText('证券代码'), { target: { value: '920999' } });
    expect(screen.getByText('7.80')).toBeTruthy();
    fireEvent.click(screen.getByText('上一日'));
    expect(screen.getByText('当日不在北交所本地名单内')).toBeTruthy();
    expect(screen.getAllByText('—')).toHaveLength(4);
  });
  it('当天在名单内时区分整段无记录和个别日期缺价', () => {
    const files = {
      '920999.BJ': { sha256: hash, days: [0, 1] },
      '920998.BJ': { sha256: hash, days: [1] },
    };
    render(<LocalHistory initialBook={parsePrices({ ...v2, bj: { ...origin, files } })} />);
    const input = screen.getByLabelText('证券代码');
    fireEvent.change(input, { target: { value: '920998' } });
    expect(screen.getByText('该证券在本次价格包中没有通过校验的记录')).toBeTruthy();
    expect(screen.getAllByText('—')).toHaveLength(4);
    fireEvent.click(screen.getByText('上一日'));
    expect(screen.getByText('当日不在北交所本地名单内')).toBeTruthy();
    fireEvent.change(input, { target: { value: '920999' } });
    expect(screen.getByText('当日缺少有效价格')).toBeTruthy();
    expect(screen.getAllByText('—')).toHaveLength(4);
  });
  it('北交所拒绝未附来源、跨日、降版、旧代码或夹带量额', () => {
    for (const change of [
      { schema: fixture.schema }, { bj: null }, { bj: { ...origin, base_sha256: '' } },
      { bj: { ...origin, files: {} } }, { symbols: { ...v2.symbols, '999991.BJ': [last] } },
      ...[[0], [1, 1], [2]].map(days => ({
        bj: { ...origin, files: { '920999.BJ': { sha256: hash, days } } },
      })),
      { symbols: { ...v2.symbols, '920999.BJ': [[...last, 100, 780]] } },
    ]) expect(() => parsePrices({ ...v2, ...change })).toThrow();
  });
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
  it('指数包只接受独立来源口径和校验值，股票读取器继续拒收指数', () => {
    expect(() => parsePrices(indexFixture)).toThrow();
    for (const code of ['000300.SH', '399300.SZ']) {
      expect(() => parsePrices({ ...fixture, symbols: { [code]: [old] } })).toThrow();
    }
    for (const change of [
      { unit: 'yuan' }, { code: '399300.SZ' }, { source: 'mairui' }, { licence: 'synthetic' },
      { source_sha256: '0'.repeat(64) }, { calendar_sha256: 'bad' },
      { registered_at: '2026-11-31T12:34:56Z' }, { registered_at: '2026-12-02T12:34:56Z' },
      { bars: [] }, { bars: [indexFixture.bars[0], indexFixture.bars[0]] },
      { bars: [[0, 123400, 123800, 123300, 123456, 1000]] },
    ]) expect(() => parseHistoryPrices({ ...indexFixture, ...change })).toThrow();
  });
  it('通过同一个文件选择器查看指数点位、缺日，再切回股票元价', async () => {
    vi.stubGlobal('Blob', NodeBlob);
    vi.stubGlobal('crypto', webcrypto);
    render(<LocalHistory />);
    const pick = (data: unknown) => {
      const bytes = gzipSync(JSON.stringify(data));
      const name = createHash('sha256').update(bytes).digest('hex') + '.json.gz';
      fireEvent.change(screen.getByLabelText('打开本机价格包'), { target: { files: [new NodeFile([bytes], name)] } });
    };
    pick(indexFixture);
    expect(await screen.findByText('本机通达信 · 沪深300')).toBeTruthy();
    expect(screen.getByText('点位截至 2026-12-03')).toBeTruthy();
    expect(screen.getByText('2026-12-04 缺价')).toBeTruthy();
    expect(screen.getByText('2026-12-05 20:34:56（北京时间）')).toHaveAttribute('datetime', indexFixture.registered_at);
    expect(screen.getByText('收盘（点）')).toBeTruthy();
    expect(screen.getByText('1234.56')).toBeTruthy();
    expect(screen.queryByLabelText('证券代码')).toBeNull();
    fireEvent.click(screen.getByText('下一日'));
    expect(screen.getByText('当日缺少有效价格')).toBeTruthy();
    expect(screen.getAllByText('—')).toHaveLength(4);
    pick(fixture);
    expect(await screen.findByText('收盘（元）')).toBeTruthy();
    expect(screen.getByLabelText('证券代码')).toHaveValue('999991.SH');
    expect(screen.queryByText('收盘（点）')).toBeNull();
  });
});
