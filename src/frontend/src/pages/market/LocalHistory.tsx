import { useMemo, useState } from 'react';
import { findCode, readFile, startDay, type Bar, type PriceBook } from './localPrices';
import './localHistory.css';

const price = (n?: number) => n === undefined ? '—' : (n / 100).toFixed(2);

export function LocalHistory({ initialBook, back }: {
  initialBook?: PriceBook; back?: () => void;
}) {
  const [book, setBook] = useState(initialBook);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  async function choose(file?: File) {
    if (!file || busy) return;
    setBook(undefined);
    setBusy(true);
    setFailed(false);
    try { setBook(await readFile(file)); }
    catch { setFailed(true); }
    finally { setBusy(false); }
  }

  return <section className="local-hist" aria-label="本机历史行情">
    <header>
      <div><span className="lh-brand">交易助手</span><h1>本机历史行情</h1></div>
      {back && <button type="button" onClick={back}>返回市场概览</button>}
    </header>
    {!initialBook && <div className="lh-file">
      <label>打开本机价格包
        <input type="file" accept=".gz" disabled={busy} onChange={e => {
          const file = e.currentTarget.files?.[0];
          e.currentTarget.value = '';
          void choose(file);
        }} />
      </label>
      <p>选择清洗工具导出的 .json.gz 文件，保留原文件名。价格仅在浏览器中读取，不上传。</p>
    </div>}
    {busy && <p role="status">正在核对文件摘要和逐日价格…</p>}
    {failed && <p role="alert">无法读取价格包。请使用完整原文件和支持本机解压的新版浏览器。</p>}
    {book && <Explore book={book} offline={!!initialBook} />}
  </section>;
}

function Explore({ book, offline }: { book: PriceBook; offline: boolean }) {
  const { dates, symbols } = book;
  const [input, setInput] = useState(symbols.keys().next().value ?? '');
  const [day, setDay] = useState(() => startDay(dates, offline ? window.location : undefined));
  const [range, setRange] = useState(day < dates.length - 20);
  const [cursor, setCursor] = useState<number | null>(null);
  const counts = useMemo(() => {
    const byDay = dates.map(() => ({ SH: 0, SZ: 0, BJ: 0 }));
    for (const [symbol, bars] of symbols) {
      const exchange = symbol.endsWith('.SH') ? 'SH' : symbol.endsWith('.SZ') ? 'SZ' : 'BJ';
      for (const [index] of bars) byDay[index][exchange]++;
    }
    return byDay;
  }, [dates, symbols])[day];
  const code = findCode(book, input);
  const bjSource = book.bj?.files.get(code ?? '');
  const rows = new Map((symbols.get(code ?? '') ?? []).map(bar => [bar[0], bar]));
  const selected = cursor ?? day;
  const bar = rows.get(selected);
  const visible = dates.map((_, i) => i).slice(range ? 0 : -20);
  function jump(i: number) {
    if (!visible.includes(i)) setRange(true);
    setCursor(null);
    setDay(i);
  }
  return <>
    <div className="lh-summary">
      <b>通达信 · {book.bj ? '沪深京' : '沪深'}日线 · 未复权</b><span>{dates[0]} 至 {dates.at(-1)}</span>
      <span>{book.bj ? '整包有价证券' : '整包收录证券'} {symbols.size.toLocaleString()} 只</span>
    </div>
    <section className="lh-coverage" aria-label="所选交易日的本地参考">
      <h2>{dates[day]} 包内有价 <strong>{(counts.SH + counts.SZ + counts.BJ).toLocaleString()}</strong> 只</h2>
      <ul>
        <li>沪市 {counts.SH.toLocaleString()} 只</li>
        <li>深市 {counts.SZ.toLocaleString()} 只</li>
        <li>{book.bj ? `北交所 ${counts.BJ.toLocaleString()} 只` : '北交所未收录'}</li>
      </ul>
      <p>按所选日期统计包内有通达信原始日线的证券。此包用于本地参考，正式日线另计。缺少完整上市名单，无法计算上市池覆盖率。</p>
    </section>
    <div className="lh-query">
      <label>证券代码
        <input value={input} placeholder="输入六位代码" autoComplete="off"
          onFocus={e => e.target.select()} onChange={e => {
            setCursor(null); setInput(e.target.value);
          }} />
      </label>
      <label>交易日
        <select value={day} onChange={e => jump(Number(e.target.value))}>
          {dates.map((d, i) => <option value={i} key={d}>{d}</option>).reverse()}
        </select>
      </label>
      <div>
        <button disabled={!day} type="button" onClick={() => jump(day - 1)}>上一日</button>
        <button disabled={day === dates.length - 1} type="button" onClick={() => jump(day + 1)}>下一日</button>
      </div>
    </div>
    {!code ? <p role="status">{book.bj
      ? '请核对六位代码。同号请加 .SH、.SZ 或 .BJ。北交所仅查名单内的 920 开头代码。'
      : '请核对沪深六位代码，可带 .SH 或 .SZ。北交所暂未收录。'}</p>
      : <article>
        <div className="lh-picked">
          <strong>{code}</strong><span>{dates[selected]}</span>
          {!bar && <b>{bjSource && !bjSource.days.has(selected)
            ? '当日不在北交所本地名单内'
            : bjSource && !rows.size ? '该证券在本次价格包中没有通过校验的记录' : '当日缺少有效价格'}</b>}
        </div>
        <dl aria-live={cursor === null ? 'polite' : 'off'}>
          {['收盘', '开盘', '最高', '最低'].map((title, k) =>
            <div key={title}><dt>{title}（元）</dt><dd>{price(bar?.[[4, 1, 2, 3][k]])}</dd></div>)}
        </dl>
        <div className="lh-legend">
          <section aria-label="图例" className="lh-key">
            <span>红 ↑ 收高于开</span><span>绿 ↓ 收低于开</span><span>灰 = 持平</span><span>空白 = 缺价</span>
          </section>
          <div>
            <button type="button" aria-pressed={!range} onClick={() => {
              setRange(false); setCursor(null);
              if (day < dates.length - 20) setDay(dates.length - 1);
            }}>近 20 日</button>
            <button type="button" aria-pressed={range} onClick={() => setRange(true)}>全部</button>
          </div>
        </div>
        <Candles {...{ dates, rows, visible, selected, jump, setCursor }} />
        <div className="lh-bottom">
          <span>日线记录 {rows.size} / {dates.length} 日</span>
          <span>点击图中日期查看，或用上方日期选择器逐日查看。</span>
        </div>
      </article>}
    <footer>
      <b>仅供历史查询</b>　缺价留空，不推定停牌。本地价格不参与账户估值、已归档日报或策略信号。
      <details><summary>数据来源与校验</summary>
        <p>文件共 {book.count.toLocaleString()} 条日线记录，证券数量与当日上市池可能不同。
          价格采用通达信原始日线，不从分钟线推算收盘价。此处不展示未核实的量额。</p>
        <p>{book.bj && '沪深'}日线快照 SHA-256 <code>{book.digest}</code>。摘要用于核对副本，历史可见时点未知。</p>
        {book.bj && <>
          <p>北交所按本地名单逐日收录，不换算旧代码。量额仅作一致性检查，单位未核实。</p>
          <p>原沪深价格包 SHA-256 <code>{book.bj.base}</code></p>
          <p>北交所逐日名单 SHA-256 <code>{book.bj.whitelist}</code></p>
          {bjSource && <p>{code} 日线文件 SHA-256 <code>{bjSource.digest}</code></p>}
        </>}
      </details>
    </footer>
  </>;
}

function Candles({ dates, rows, visible, selected, jump, setCursor }: {
  dates: string[]; rows: Map<number, Bar>; visible: number[]; selected: number;
  jump: (i: number) => void; setCursor: (i: number | null) => void;
}) {
  const present = visible.flatMap(i => rows.has(i) ? [rows.get(i)!] : []);
  if (!present.length) return <p>这段时间没有可用日线。</p>;
  const low = Math.min(...present.map(b => b[3]));
  const high = Math.max(...present.map(b => b[2]));
  const step = Math.max(1, Math.ceil((high - low) / 4.5));
  const base = Math.max(0, low - Math.floor((5 * step - (high - low)) / 2));
  const top = base + step * 5;
  const y = (n: number) => 100 * (top - n) / (top - base);
  return <>
    <div className="lh-chart" aria-hidden="true" onPointerLeave={() => setCursor(null)}>
      {Array.from({ length: 6 }, (_, i) => <div key={i} className="lh-grid" style={{ top: i * 20 + '%' }}>
        <span>{price(top - step * i)}</span></div>)}
      {visible.map(i => {
        const b = rows.get(i);
        const up = b && b[4] > b[1];
        const down = b && b[4] < b[1];
        return <div key={i} onClick={() => jump(i)}
          onPointerEnter={e => { if (e.pointerType === 'mouse') setCursor(i); }}
          className={'lh-candle' + (selected === i ? ' active' : '') + (up ? ' up' : down ? ' down' : '')}>
          {b && <>
            <i style={{ top: y(b[2]) + '%', height: y(b[3]) - y(b[2]) + '%' }} />
            <b style={{ top: Math.min(y(b[1]), y(b[4])) + '%', height: Math.abs(y(b[1]) - y(b[4])) + '%' }} />
          </>}
        </div>;
      })}
    </div>
    <div className="lh-dates"><span>{dates[visible[0]]}</span><span>{dates[visible.at(-1)!]}</span></div>
  </>;
}
