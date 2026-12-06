import { Button } from 'antd';
import { useEffect, useEffectEvent, useId, useState } from 'react';
import { instantKey } from '../../lib/instant';
import { apiGet } from '../../api/client';
import type { DailyReport } from '../../api/types';
import { fmtTime } from '../../lib/format';

const fields = [
  ['zmbtdcje', '主买特大单'], ['zmbddcje', '主买大单'],
  ['zmstdcje', '主卖特大单'], ['zmsddcje', '主卖大单'],
] as const;
const barLabels = { valid: '有效日线', suspended: '日线标记停牌', disputed: '停牌标记与成交记录冲突', unknown: '日线待核' };
const empty = {
  no_licence: '本人行情许可当前不可用。', no_window: '无法确认本期的 20 个开市日。',
  no_receipt: '本股本期尚无同许可的资金流原件。', unqualified: '本股本期的原件或请求回执待核。',
};
type Result = {
  security_code: string; status: 'received' | keyof typeof empty;
  source: null | { endpoint: string; requested_at: string; received_at: string; sha256: string };
  complete_valid_days: number; traded_days_missing_flow: number;
  days: { market_date: string; values: Record<string, string | null>; duplicate: boolean; bar: keyof typeof barLabels }[];
};

export function FundFlowObservation({ report, owner }: { report: DailyReport; owner: string }) {
  const stocks = report.stocks.filter(s => s.change_from_previous !== 'removed' && /\.(SH|SZ)$/.test(s.security_code));
  const [code, setCode] = useState('');
  const id = useId();
  if (!stocks.length) return null;
  return <div className="panel" style={{ padding: 12, marginBottom: 12, minWidth: 0 }}>
    <Button aria-expanded={!!code} aria-controls={id} onClick={() => setCode(code ? '' : stocks[0].security_code)}>
      {code ? '收起个股资金流原件' : '查看个股资金流原件'}
    </Button>
    <div id={id}>{code && <section aria-label="个股资金流原件" style={{ overflowWrap: 'anywhere' }}>
      <p><label>证券 <select value={code} onChange={e => setCode(e.target.value)}>
        {stocks.map(s => <option key={s.security_code} value={s.security_code}>{s.name} {s.security_code}</option>)}
      </select></label></p>
      <Window key={code} code={code} report={report} owner={owner} />
    </section>}</div>
  </div>;
}

function Window({ report, owner, code }: { report: DailyReport; owner: string; code: string }) {
  const [result, setResult] = useState<Result | 'error'>();
  const [date, setDate] = useState(report.date);
  const { date: reportDate, account_id } = report;
  const version = instantKey(report.generated_at);
  const generatedAt = useEffectEvent(() => report.generated_at);
  useEffect(() => {
    const ctrl = new AbortController();
    apiGet<Result>(`/daily-reports/${reportDate}/fund-flow-observation`, {
      code, viewer_id: owner, generated_at: generatedAt(), account_id,
    }, ctrl.signal).then(r => { if (!ctrl.signal.aborted) setResult(r); })
      .catch(() => { if (!ctrl.signal.aborted) setResult('error'); });
    return () => ctrl.abort();
  }, [owner, reportDate, account_id, report.stocks, version, code]);
  if (!result) return <p role="status">正在读取已收原件…</p>;
  if (result === 'error' || result.security_code !== code) return <p role="alert">无法核对本期资金流原件，请刷新重试。</p>;
  if (result.status !== 'received') return <p>{empty[result.status]}</p>;
  const row = result.days.find(d => d.market_date === date);
  if (!result.source || !row) return <p role="alert">原件缺少本期所需的日期或收件依据。</p>;
  const src = result.source;
  return <>
    <p><b>麦蕊个股历史资金流</b> · {result.days[0].market_date} 至 {result.days[result.days.length - 1].market_date}</p>
    <p>请求 {fmtTime(src.requested_at)}，收到 {fmtTime(src.received_at)}（北京时间）。</p>
    <p>20 个开市日中，有效日线且四项齐全 {result.complete_valid_days} 日，门槛为 15 日。
      {result.traded_days_missing_flow > 0 && `已知成交但缺完整资金流 ${result.traded_days_missing_flow} 日，整项缺失。`}</p>
    <p>金额单位、正负号含义、大单字段口径及盘后定稿时点待核。正式 F21 暂缺。</p>
    <label>市场日 <select value={date} onChange={e => setDate(e.target.value)}>
      {[...result.days].reverse().map(d => <option key={d.market_date}>{d.market_date}</option>)}
    </select></label> · {barLabels[row.bar]}
    {row.duplicate && <p>该日存在多条原件记录，四项待核。</p>}
    <table style={{ width: '100%', textAlign: 'left' }}>
      <caption>供应商原始字段</caption>
      <thead><tr><th scope="col">字段与申报含义</th><th scope="col">原值（单位待核）</th></tr></thead>
      <tbody>{fields.map(([key, label]) => <tr key={key}><th scope="row">{label}<br /><code>{key}</code></th>
        <td>{row.values[key] ?? '缺失'}</td></tr>)}</tbody>
    </table>
    <details><summary>核对原件来源</summary>
      <p>接口 <code>{src.endpoint}</code></p><p>原件 SHA-256 <code>{src.sha256}</code></p>
      <p>供应商签名待核。</p>
    </details>
  </>;
}
