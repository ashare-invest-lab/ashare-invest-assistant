import { Button } from 'antd';
import { useEffect, useEffectEvent, useId, useState } from 'react';
import { instantKey } from '../../lib/instant';
import { apiGet } from '../../api/client';
import type { DailyReport } from '../../api/types';
import { fmtPrice, fmtTime } from '../../lib/format';

interface VerifiedAmount {
  security_code: string;
  amount: string;
  unit: 'CNY';
  unit_source: 'tdx_daily_crosscheck';
  source: 'mairui';
  endpoint: string;
  fetched_at: string;
  verified_at: string;
}

interface Result {
  amount_items?: VerifiedAmount[];
  checked_at: string;
  licence_available: boolean;
  items: { security_code: string; close: string; fetched_at: string; amount?: string | null }[];
}

export function LateCloses({ report, owner }: { report: DailyReport; owner: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const targets = report.stocks.filter(s => s.close === null && s.change_from_previous !== 'removed');
  const hasPendingAmounts = report.stocks.some(s => s.change_from_previous !== 'removed'
    && s.dimensions?.some(d => d.gaps.some(g => g.key === 'f.amount')));
  if (!targets.length && !hasPendingAmounts) return null;
  const title = targets.length ? '定稿后正式收盘价' : '定稿后成交额核对';
  return <div className="panel" style={{ padding: 12, marginBottom: 12, minWidth: 0 }}>
    <Button aria-controls={id} aria-expanded={open} onClick={() => setOpen(!open)}>
      {(open ? '收起' : '查看') + title}
    </Button>
    <div id={id}>{open && <Prices report={report} owner={owner} targets={targets} />}</div>
  </div>;
}

function Prices({ report, owner, targets }: {
  report: DailyReport; owner: string; targets: DailyReport['stocks'];
}) {
  const [result, setResult] = useState<Result | 'error'>();
  const { date: reportDate, account_id } = report;
  const version = instantKey(report.generated_at);
  const generatedAt = useEffectEvent(() => report.generated_at);
  useEffect(() => {
    const controller = new AbortController();
    apiGet<Result>(`/daily-reports/${reportDate}/late-closes`, {
      viewer_id: owner, generated_at: generatedAt(), account_id,
    }, controller.signal).then(data => {
      if (!controller.signal.aborted) setResult(data);
    }).catch(() => { if (!controller.signal.aborted) setResult('error'); });
    return () => controller.abort();
  }, [owner, reportDate, account_id, report.stocks, version]);
  if (!result) return <p role="status">正在核对定稿后收到的正式日线…</p>;
  if (result === 'error') return <p role="alert">无法核对本期日报，请刷新页面后重试。</p>;
  const byCode = new Map(result.items.map(item => [item.security_code, item]));
  const amounts = result.amount_items ?? [];
  const verifiedCodes = new Set(amounts.map(item => item.security_code));
  const names = new Map(report.stocks.map(stock => [stock.security_code, stock.name]));
  return <section className="small" aria-label={targets.length ? "定稿后正式收盘价" : "定稿后成交额核对"} style={{ overflowWrap: 'anywhere' }}>
    {targets.length > 0 && <p><b>{report.date} · 麦蕊正式收盘价（未复权）</b></p>}
    <p>截至 {fmtTime(result.checked_at)}（北京时间），日报缺口与盈亏沿用定稿值。</p>
    {!result.licence_available ? <p>本人行情许可当前不可用，暂时无法核对。</p> :
      !byCode.size ? targets.length > 0 && <p>尚未查到定稿后首次可见的当日正式收盘价。</p> :
      <><p>价格与可见成交额取自定稿后首次可见的同一条正式日线，同一批次共用最后一页的收齐时间。</p>
      <table aria-label="定稿后正式价格对照" style={{ width: '100%', tableLayout: 'fixed', textAlign: 'left' }}>
        <thead><tr>
          <th scope="col">证券</th><th scope="col">收盘价（元）</th>
          <th scope="col">成交额（单位待核）</th><th scope="col">本批收齐时间（北京）</th>
        </tr></thead>
        <tbody>{targets.map(stock => {
          const item = byCode.get(stock.security_code);
          return <tr key={stock.security_code}>
            <th scope="row">{stock.name}<br />{stock.security_code}</th>
            <td>{item ? fmtPrice(item.close) : '无定稿后新价'}</td>
            <td>{verifiedCodes.has(stock.security_code) ? '见成交额核对' : item?.amount ?? '—'}</td>
            <td>{item ? fmtTime(item.fetched_at) : '—'}</td>
          </tr>;
        })}</tbody>
      </table></>}
    {amounts.length > 0 ? <>
      <p><b>定稿后成交额核对</b> · 麦蕊沪深不复权历史日线，单位经通达信日线样本核实。</p>
      <div style={{ overflowX: 'auto' }}>
        <table aria-label="定稿后成交额核对" style={{ width: '100%', minWidth: 420, textAlign: 'left' }}>
          <thead><tr>
            <th scope="col">证券</th><th scope="col">成交额（元）</th>
            <th scope="col">日线收齐（北京）</th><th scope="col">单位核实（北京）</th>
          </tr></thead>
          <tbody>{amounts.map(item => <tr key={item.security_code}>
            <th scope="row">{names.get(item.security_code) ?? item.security_code}</th>
            <td>{item.amount}</td>
            <td>{fmtTime(item.fetched_at)}</td>
            <td>{fmtTime(item.verified_at)}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </> : result.licence_available && targets.length === 0 && <p>暂无定稿后核实单位的成交额。</p>}
  </section>;
}
