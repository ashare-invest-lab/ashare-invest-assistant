import { createHash, webcrypto } from 'node:crypto';
import { Blob as NodeBlob } from 'node:buffer';
import { gzipSync } from 'node:zlib';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { LocalHistory } from './LocalHistory';
import { readNotices } from './localNotices';
import { parsePrices } from './localPrices';

const trusted = vi.hoisted(() => new Set<string>());
vi.mock('./reviewedNoticeDigests', () => ({ reviewedNoticeDigests: trusted }));
const source = { publisher: 'exchange', title: '虚构测试公告', sha256: 'c'.repeat(64),
  url: 'https://www.sse.com.cn/fixture/test.pdf', published: '2025-06-06' };
const day = '2025-06-06';
const entry = { code: '999991.SH', day, status: 'full_day_suspended', sources: [source] };
const resume = { day: '2025-06-09', at: 'open', confirmed: false };
const prices = { schema: 'tdx-price-v1', source: 'tdx_local', usage: 'historical_reference_only',
  adjustment: 'raw', snapshot_sha256: '1'.repeat(64), dates: ['2025-06-05', day],
  symbols: {'999992.SH': [[1, 200, 200, 200, 200]]} };
function file(bytes: Uint8Array, name: string) {
  const copy = Uint8Array.from(bytes);
  return Object.assign(new File([copy.buffer], name), { arrayBuffer: async () => copy.buffer });
}
function supplement(rows: unknown[], options: {trust?: boolean; time?: string} = {}) {
  const raw = new TextEncoder().encode(JSON.stringify({schema:'exchange-reference-v1',
    reviewedAt: options.time ?? '2025-06-07T09:00:00+08:00', entries:rows}));
  const h = createHash('sha256').update(raw).digest('hex');
  if(options.trust!==false) trusted.add(h);
  return file(raw,h+'.notices.json');
}
function select(label: string, ...files: File[]) {
  fireEvent.change(screen.getByLabelText(label), {target:{files}});
}
beforeEach(() => { trusted.clear(); vi.stubGlobal('crypto',webcrypto); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('一次打开原价包和可信清单，整包无此代码仍可查看，覆盖与四价各自保持', async()=>{
  vi.stubGlobal('Blob',NodeBlob);
  const bytes=gzipSync(JSON.stringify(prices));
  const p=file(bytes,createHash('sha256').update(bytes).digest('hex')+'.json.gz');
  const fetchSpy=vi.fn(); vi.stubGlobal('fetch',fetchSpy);
  render(<LocalHistory/>);
  select('打开本机价格包',supplement([{...entry,resume}]),p);
  const button=await screen.findByRole('button',{name:'999991.SH · 全天停牌',hidden:true});
  fireEvent.click(button);
  const notice=screen.getByRole('region',{name:'当日公告旁证'});
  expect(within(notice).getByText('交易所已证全天停牌')).toBeTruthy();
  expect(notice.textContent).toContain('2025-06-09 开市起');expect(notice.textContent).toContain('实际恢复待核');
  expect(notice.textContent).toContain('事后核实');expect(notice.textContent).toContain('时刻未载');
  const link=notice.querySelector('a')!;
  expect(link.href).toBe(source.url);expect(link.getAttribute('referrerpolicy')).toBe('no-referrer');
  expect([...document.querySelectorAll('dd')].map(el=>el.textContent)).toEqual(['—','—','—','—']);
  expect(screen.getByLabelText('所选交易日的本地参考').textContent).toContain('沪市 1 只');
  fireEvent.click(screen.getByRole('button',{name:'上一日'}));
  expect(screen.queryByLabelText('当日公告旁证')).toBeNull();
  expect(fetchSpy).not.toHaveBeenCalled();
});
it('有价与全天停牌旁证并列展示，坏清单清除前一份旁证并保留真实价格',async()=>{
  render(<LocalHistory initialBook={parsePrices(prices)}/>);
  select('打开本机公告清单',supplement([{...entry,code:'999992.SH'}]));
  expect(await screen.findByText(/公告状态与本地有价记录并存/)).toBeTruthy();
  expect(document.querySelector('dd')?.textContent).toBe('2.00');
  select('打开本机公告清单',supplement([{...entry,code:'999992.SH',status:'resumed'}],{trust:false}));
  expect(await screen.findByRole('alert')).toHaveTextContent('公告清单未通过');
  expect(screen.queryByLabelText('当日公告旁证')).toBeNull();
  expect(document.querySelector('dd')?.textContent).toBe('2.00');
});
it('盘中、实际复牌和退市相关说明各自独立，未核摘牌日不作定论',async()=>{
  const cases=[['intraday_halt','停牌限于盘中'],['resumed','已复牌'],
    ['delisting_no_normal_trade','未核实摘牌日期'],['planned_resumption','公告安排复牌']];
  for(const [status,label] of cases){
    render(<LocalHistory initialBook={parsePrices(prices)}/>);
    select('打开本机公告清单',supplement([{...entry,code:'999992.SH',status}]));
    const notice=await screen.findByLabelText('当日公告旁证');
    expect(notice.textContent).toContain(label);
    expect(notice.textContent).not.toContain('全天停牌');cleanup();
  }
});
it('未来披露、盘中未收盘与异交易所链接不能产生全天状态；日后披露标为事后',async()=>{
  const late={...source,published:'2025-06-08'};
  expect((await readNotices(supplement([{...entry,sources:[late]}]))).entries).toHaveLength(0);
  expect((await readNotices(supplement([entry],{time:'2025-06-06T11:00:00+08:00'}))).entries).toHaveLength(0);
  for(const url of ['https://www.szse.cn/example','https://www.sse.com.cn.example.org/example',
    'javascript:alert(1)','https://x@www.sse.com.cn/example']){
    await expect(readNotices(supplement([{...entry,sources:[{...source,url}]}]))).rejects.toThrow();
  }
  render(<LocalHistory initialBook={parsePrices(prices)}/>);
  select('打开本机公告清单',supplement([{...entry,code:'999992.SH',sources:[{...source,published:'2025-06-07'}]}]));
  expect((await screen.findByLabelText('当日公告旁证')).textContent).toContain('交易日后披露');
});
it('按代码后缀消歧；公告不会让旧沪深包可查询未收录的北证价格',async()=>{
  render(<LocalHistory initialBook={parsePrices(prices)}/>);
  select('打开本机公告清单',supplement([{...entry,code:'999992.SZ',sources:[{...source,url:'https://www.szse.cn/fixture'}]},
    {...entry,code:'920998.BJ',sources:[{...source,url:'https://www.bse.cn/fixture'}]}]));
  await screen.findByRole('button',{name:'999992.SZ · 全天停牌',hidden:true});
  const input=screen.getByLabelText('证券代码');
  for(const code of ['999992','920998.BJ']){
    fireEvent.change(input,{target:{value:code}});expect(document.querySelector('article')).toBeNull();
  }
  fireEvent.change(input,{target:{value:'999992.SZ'}});
  expect(screen.getByLabelText('当日公告旁证')).toBeTruthy();
});
it('未知缺价保留价格字段，不能仅靠摘要文件名或标题冒充已核',async()=>{
  const ok=supplement([entry]);
  await expect(readNotices(file(new TextEncoder().encode('{}'),ok.name))).rejects.toThrow();
  await expect(readNotices(supplement([{...entry,sources:[{title:'全天停牌'}]}]))).rejects.toThrow();
  await expect(readNotices(supplement([entry,entry]))).rejects.toThrow();
});
