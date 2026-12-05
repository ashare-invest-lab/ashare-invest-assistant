import { useEffect, useRef, useState, type FormEvent } from 'react';
import { apiGet } from '../../api/client';
import { fmtTime } from '../../lib/format';
import './publicDailyReference.css';

interface DayReference {
  code: string;
  trade_date: string;
  reference: {
    source: 'tdx_local' | 'mairui';
    adj_type: 'none';
    first_registered_at: string;
    open: string;
    high: string;
    low: string;
    close: string;
  } | null;
}

export function PublicDailyReference({ back }: { back: () => void }) {
  const [code, setCode] = useState('');
  const [market, setMarket] = useState('SH');
  const [day, setDay] = useState('');
  const [result, setResult] = useState<DayReference>();
  const [phase, setPhase] = useState<'idle' | 'loading' | 'error'>('idle');
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  function reset() {
    active.current?.abort();
    setResult(undefined);
    setPhase('idle');
  }

  async function search(event: FormEvent) {
    event.preventDefault();
    reset();
    const request = new AbortController();
    active.current = request;
    setPhase('loading');
    try {
      const data = await apiGet<DayReference>('/market/local-daily-reference',
        { code: `${code}.${market}`, day }, request.signal);
      if (!request.signal.aborted) {
        setResult(data);
        setPhase('idle');
      }
    } catch {
      if (!request.signal.aborted) setPhase('error');
    }
  }

  const prices = result?.reference;
  return <section className="local-hist public-day" aria-labelledby="public-day-title">
    <header><h1 id="public-day-title">已登记日线</h1>
      <button type="button" onClick={back}>返回市场概览</button></header>
    <p>查询本机已登记的未复权日线。沪深读取公共通达信记录，北交所仅查询当前本人许可下的麦蕊记录。首次登记前的历史可用时点未知。四价仅供回顾，正式估值和日报按各自口径取数。</p>
    <form onSubmit={search} onChange={reset}>
      <label>市场<select value={market} onChange={e => setMarket(e.target.value)}>
        <option value="SH">上海</option><option value="SZ">深圳</option><option value="BJ">北京</option></select></label>
      <label>证券代码<input required pattern="[0-9]{6}" maxLength={6} inputMode="numeric"
        placeholder="六位代码" value={code} onChange={e => setCode(e.target.value)} /></label>
      <label>交易日<input required type="date" value={day} onChange={e => setDay(e.target.value)} /></label>
      <button type="submit" disabled={phase === 'loading'}>查询日线</button>
    </form>
    {phase === 'loading' && <p role="status">正在读取已登记日线…</p>}
    {phase === 'error' && <p role="alert">查询失败，请重试。</p>}
    {result && <div role="status">
      <h2>{result.code} · {result.trade_date}</h2>
      {prices ? <>
        <p>来源：{prices.source === 'mairui' ? '本人许可麦蕊' : '本机通达信'} · 未复权 · 元/股</p>
        <dl>{([['开盘', prices.open], ['最高', prices.high], ['最低', prices.low], ['收盘', prices.close]]).map(([label, value]) =>
          <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
        <p>首次登记（北京时间） <time dateTime={prices.first_registered_at}>{fmtTime(prices.first_registered_at)}</time></p>
      </> : <p>该证券在所选交易日没有可核的{result.code.endsWith('.BJ') ? '本人许可麦蕊' : '公共通达信'}日线。</p>}
    </div>}
  </section>;
}
