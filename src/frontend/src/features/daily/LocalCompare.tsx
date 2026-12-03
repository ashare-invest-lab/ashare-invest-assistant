import { Button } from 'antd';
import { useEffect, useId, useRef, useState } from 'react';
import type { DailyReport } from '../../api/types';
import { readFile, type PriceBook } from '../../pages/market/localPrices';

type Match = { close: string } | { reason: string };

function lookup(book: PriceBook, day: number, code: string): Match {
  if (day < 0) return { reason: '价格包没有这个交易日' };
  // Require the report's exact market-qualified identity. Never try another suffix.
  const origin = book.bj?.files.get(code);
  if (origin && !origin.days.has(day)) return { reason: '当日不在北交所本地名单内' };
  const rows = book.symbols.get(code);
  if (!rows && !origin) return { reason: '价格包未收录该证券代码' };
  if (!rows?.length) return { reason: '该证券在本次价格包中没有通过校验的记录' };
  const bar = rows.find(row => row[0] === day);
  return bar ? { close: (bar[4] / 100).toFixed(2) } : { reason: '当日缺少有效价格' };
}

function compare(report: DailyReport, book: PriceBook, codes: string[]) {
  const day = book.dates.indexOf(report.date);
  const stops = new Set(report.gaps.filter(g => g.reason === 'suspended').map(g => g.key));
  const known = new Set(report.stocks.map(s => 'stocks.' + s.security_code + '.bars'));
  const unclear = [...stops].some(key => !known.has(key));
  return codes.map((code): Match => {
    if (stops.has('stocks.' + code + '.bars')) return { reason: '日报已确认当日停牌' };
    if (unclear) return { reason: '日报有停牌说明，适用范围待核' };
    return lookup(book, day, code);
  });
}

type Result = 'loading' | 'failed' | { hash: string; rows: Match[] };

export function LocalCompare({ report }: { report: DailyReport }) {
  const [opened, setOpened] = useState<DailyReport>();
  const expanded = opened === report;
  const id = useId();
  const targets = report.stocks.filter(s => s.close === null && s.change_from_previous !== 'removed');
  if (!targets.length) return null;
  return <div className="panel" style={{ padding: 12, marginBottom: 12, minWidth: 0 }}>
    <Button aria-expanded={expanded} aria-controls={id} onClick={() => setOpened(expanded ? undefined : report)}>
      {expanded ? '收起并清空本机参考价' : '核对本机参考价'}
    </Button>
    <div id={id}>
      {expanded && <Reader report={report} targets={targets} />}
    </div>
  </div>;
}

function Reader({ report, targets }: { report: DailyReport; targets: DailyReport['stocks'] }) {
  const [result, setResult] = useState<Result>();
  const latest = useRef(0);
  useEffect(() => () => { latest.current++; }, []);

  async function choose(file: File) {
    const request = ++latest.current;
    setResult('loading');
    try {
      const book = await readFile(file);
      if (request !== latest.current) return;
      const rows = compare(report, book, targets.map(s => s.security_code));
      setResult({ hash: file.name.slice(0, 64), rows });
    } catch {
      if (request === latest.current) setResult('failed');
    }
  }

  return <section className="small" aria-label="本机参考价对照" style={{ overflowWrap: 'anywhere' }}>
    <p><b>{report.date} · 本机通达信收盘参考价（未复权）</b>　核对本期全部 {targets.length} 张缺价卡，不含已移出证券。</p>
    <p>归档收盘价仍缺。无法确认当时是否可见，不补旧档、不计入日报，也不用于估值或策略。缺价不推定停牌。</p>
    <label>选择本机价格包
      <input type="file" accept=".gz" style={{ display: 'block', maxWidth: '100%' }}
        onChange={e => {
          const file = e.currentTarget.files?.[0];
          e.currentTarget.value = '';
          if (file) void choose(file);
        }} />
    </label>
    <p className="muted">选择有权使用的沪深或沪深京 .json.gz 原文件，保留原文件名。仅在浏览器读取，不上传。</p>
    {result === 'loading' && <p role="status">正在核对文件摘要和价格…</p>}
    {result === 'failed' && <p role="alert">无法核对价格包。请使用完整原文件和支持本机解压的新版浏览器。</p>}
    {typeof result === 'object' && <>
      <table aria-label="缺价卡对照" style={{ width: '100%', textAlign: 'left', tableLayout: 'fixed' }}>
        <thead><tr><th scope="col">证券</th><th scope="col">归档收盘价</th><th scope="col">本机参考价（元）</th></tr></thead>
        <tbody>{targets.map((s, i) => {
          const match = result.rows[i];
          return <tr key={s.security_code}>
            <th scope="row">{s.name}<br /><span className="mono">{s.security_code}</span></th>
            <td>—（缺数据）</td>
            <td>{'close' in match ? <b className="mono">{match.close}</b> : '—　' + match.reason}</td>
          </tr>;
        })}</tbody>
      </table>
      <details><summary>价格包校验</summary>SHA-256 <code>{result.hash}</code> 仅用于核对副本。</details>
    </>}
  </section>;
}
