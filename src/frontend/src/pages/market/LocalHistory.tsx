import { useMemo, useState } from 'react';
import { fmtTime } from '../../lib/format';
import { findCode, readHistoryFile, startDay, type Bar, type HistoryBook } from './localPrices';
import { chinaDate, readNotices, statusLabel, type Notice, type NoticeBook } from './localNotices';
import './localHistory.css';

const price = (n?: number) => n === undefined ? '—' : (n / 100).toFixed(2);

export function LocalHistory({ initialBook, back }: {
  initialBook?: HistoryBook; back?: () => void;
}) {
  const [book, setBook] = useState(initialBook);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notices, setNotices] = useState<NoticeBook>();

  async function choose(files: File[]) {
    if (!files.length || busy) return;
    const supplements = files.filter(f => f.name.endsWith('.notices.json'));
    const prices = files.filter(f => !f.name.endsWith('.notices.json'));
    setBusy(true);
    setError('');
    setNotices(undefined);
    if (prices.length) setBook(undefined);
    try {
      if (prices.length > 1 || (initialBook && prices.length)) throw new Error();
      const next = prices.length ? await readHistoryFile(prices[0]) : book;
      if (prices.length) setBook(next);
      if (supplements.length) {
        if (!next) {
          setError('请先选择本机价格包，或同时选择价格包与公告清单。');
        } else if (next.index) {
          setError('公告清单仅适用于股票价格包。');
        } else {
          try {
            if (supplements.length !== 1) throw new Error();
            setNotices(await readNotices(supplements[0]));
          } catch { setError('公告清单未通过本版本核验，仅显示价格包。'); }
        }
      }
    } catch { setError('无法读取价格包。请使用完整原文件和支持本机解压的新版浏览器。'); }
    finally { setBusy(false); }
  }
  return <section className="local-hist" aria-label="本机历史行情">
    <header>
      <div><span className="lh-brand">交易助手</span><h1>本机历史行情</h1></div>
      {back && <button type="button" onClick={back}>返回市场概览</button>}
    </header>
    {!initialBook?.index && <div className="lh-file">
      <label>{initialBook ? '打开本机公告清单' : '打开本机价格包'}
        <input type="file" accept={initialBook ? '.json' : '.gz,.json'} multiple={!initialBook} disabled={busy} onChange={e => {
          const files = Array.from(e.currentTarget.files ?? []);
          e.currentTarget.value = '';
          void choose(files);
        }} />
      </label>
      <p>{initialBook ? '可选已核 .notices.json 清单，查看价格之外的公告依据。'
        : '选择股票或沪深300的 .json.gz 价格包。股票可另加 .notices.json 公告清单。文件仅在本机读取。'}</p>
    </div>}
    {busy && <p role="status">正在核对本机文件…</p>}
    {error && <p role="alert">{error}</p>}
    {book && <Explore key={book.digest + (book.index ? ':index' : '')} book={book} offline={!!initialBook} notices={notices} />}
  </section>;
}

function Explore({ book, offline, notices }: { book: HistoryBook; offline: boolean; notices?: NoticeBook }) {
  const { dates, symbols, index } = book;
  const [input, setInput] = useState(symbols.keys().next().value ?? '');
  const [day, setDay] = useState(() => startDay(dates, offline ? window.location : undefined, index?.latestDay));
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
  const applicable = useMemo(() => {
    const included = new Set(dates);
    return notices?.entries.filter(n => included.has(n.day) && (!n.code.endsWith('.BJ') || book.bj?.files.has(n.code))) ?? [];
  }, [dates, book.bj, notices]);
  const evidenceCodes = useMemo(() => new Set(applicable.map(n => n.code)), [applicable]);
  const dayNotices = applicable.filter(n => n.day === dates[day]);
  const code = index ? index.code : findCode(book, input, evidenceCodes);
  const bjSource = book.bj?.files.get(code ?? '');
  const rows = new Map((symbols.get(code ?? '') ?? []).map(bar => [bar[0], bar]));
  const selected = cursor ?? day;
  const bar = rows.get(selected);
  const notice = applicable.find(n => n.code === code && n.day === dates[selected]);
  const visible = dates.map((_, i) => i).slice(range ? 0 : -20);
  const firstTrailingGap = index ? dates[index.latestDay + 1] : undefined;
  const lastDay = dates[dates.length - 1];
  function jump(i: number) {
    if (!visible.includes(i)) setRange(true);
    setCursor(null);
    setDay(i);
  }
  return <>
    {index ? <div className="lh-summary">
      <b>本机通达信 · 沪深300</b><span>点位截至 {dates[index.latestDay]}</span>
      {firstTrailingGap && <span>{firstTrailingGap === lastDay ? lastDay : `${firstTrailingGap} 至 ${lastDay}`} 缺价</span>}
      <span>离线登记 <time dateTime={index.registeredAt}>{fmtTime(index.registeredAt)}（北京时间）</time></span>
    </div> : <>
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
      {notices && <details><summary>所选日已核公告（{dayNotices.length} 只）</summary>
        <p>仅列本清单已核事项，不计入有价家数。清单核实于 {notices.reviewedAt.replace('T', ' ')}。</p>
        {dayNotices.map(n => <button key={n.code} type="button" onClick={() => { setInput(n.code); setCursor(null); }}>
          {n.code} · {statusLabel(n.status)}
        </button>)}
      </details>}
    </section>
    </>}
    <div className="lh-query">
      {!index && <label>证券代码
        <input value={input} placeholder="输入六位代码" autoComplete="off"
          onFocus={e => e.target.select()} onChange={e => {
            setCursor(null); setInput(e.target.value);
          }} />
      </label>}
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
    {!code ? <p role="status">{notices ? '本价格包和适用公告中未匹配到该证券，请核对六位代码及交易所后缀。' : book.bj
      ? '请核对六位代码。同号请加 .SH、.SZ 或 .BJ。北交所仅查名单内的 920 开头代码。'
      : '请核对沪深六位代码，可带 .SH 或 .SZ。北交所暂未收录。'}</p>
      : <article>
        <div className="lh-picked">
          <strong>{code}</strong><span>{dates[selected]}</span>
          {!bar && <b>{bjSource && !bjSource.days.has(selected)
            ? '当日不在北交所本地名单内'
            : bjSource && !rows.size ? '该证券在本次价格包中没有通过校验的记录' : '当日缺少有效价格'}</b>}
        </div>
        {notice && notices && <NoticeEvidence notice={notice} reviewedAt={notices.reviewedAt} hasPrice={!!bar} />}
        <dl aria-live={cursor === null ? 'polite' : 'off'}>
          {['收盘', '开盘', '最高', '最低'].map((title, k) =>
            <div key={title}><dt>{title}（{index ? '点' : '元'}）</dt><dd>{price(bar?.[[4, 1, 2, 3][k]])}</dd></div>)}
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
        {index ? <>
          <p>来源为通达信沪市指数日档，采用原始四价。离线登记是生成价格包的时间，历史可见时点未知。</p>
          <p>指数日线原文件 SHA-256 <code>{book.digest}</code></p>
          <p>交易日历 SHA-256 <code>{index.calendarDigest}</code></p>
        </> : <>
        <p>文件共 {book.count.toLocaleString()} 条日线记录，证券数量与当日上市池可能不同。
          价格采用通达信原始日线，不从分钟线推算收盘价。此处不展示未核实的量额。</p>
        <p>{book.bj && '沪深'}日线快照 SHA-256 <code>{book.digest}</code>。摘要用于核对副本，历史可见时点未知。</p>
        {book.bj && <>
          <p>北交所按本地名单逐日收录，不换算旧代码。量额仅作一致性检查，单位未核实。</p>
          <p>原沪深价格包 SHA-256 <code>{book.bj.base}</code></p>
          <p>北交所逐日名单 SHA-256 <code>{book.bj.whitelist}</code></p>
          {bjSource && <p>{code} 日线文件 SHA-256 <code>{bjSource.digest}</code></p>}
        </>}
        </>}
      </details>
    </footer>
  </>;
}

function NoticeEvidence({ notice: n, reviewedAt, hasPrice }: { notice: Notice; reviewedAt: string; hasPrice: boolean }) {
  const fromExchange = n.sources.some(s => s.publisher === 'exchange');
  const conflict = hasPrice && (n.status === 'full_day_suspended' || n.status === 'delisting_no_normal_trade');
  return <section className="lh-notice" aria-label="当日公告旁证">
    <b>{n.status === 'full_day_suspended'
      ? (fromExchange ? '交易所已证全天停牌' : '发行人公告明确全天停牌')
      : (fromExchange ? '交易所 · ' : '发行人公告 · ') + statusLabel(n.status)}</b>
    {n.status === 'delisting_no_normal_trade' && <p>未核实摘牌日期。</p>}
    {n.status === 'intraday_halt' && <p>停牌限于盘中，不能解释整日缺价。</p>}
    {n.resume && <p>{n.resume.confirmed ? '已复牌' : '公告安排复牌，实际恢复待核'} · {n.resume.day}
      {n.resume.at === 'open' ? ' 开市起' : n.resume.at === 'unknown' ? '（时刻未载）' : ' ' + n.resume.at}</p>}
    {conflict && <p>公告状态与本地有价记录并存，请核对原文及价格来源。</p>}
    {n.sources.some(s => s.published && (s.published.length === 10 ? s.published : chinaDate(s.published)) > n.day)
      && <p>有关原文在交易日后披露，仅用于事后解释。</p>}
    <p>核实于 {reviewedAt.replace('T', ' ')}。{chinaDate(reviewedAt) > n.day ? '事后核实，不证明交易当日已知。' : '历史回看，不能据此推断盘中已知。'}</p>
    <details><summary>公告原文及披露时间</summary>
      {n.sources.map(s => <div key={s.url + s.sha256}>
        <a href={s.url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{s.title}</a>
        <p>{s.publisher === 'exchange' ? '交易所' : '发行人'} · {s.published === null ? '披露时间未载'
          : s.published.length === 10 ? '披露日期 ' + s.published + '（时刻未载）' : '披露时间 ' + s.published.replace('T', ' ')}</p>
        <p>原件 SHA-256 <code>{s.sha256}</code></p>
      </div>)}
    </details>
  </section>;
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
