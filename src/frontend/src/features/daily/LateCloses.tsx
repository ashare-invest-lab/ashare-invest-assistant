import { Button } from 'antd';
import { useEffect, useId, useState } from 'react';
import { apiGet } from '../../api/client';
import type { DailyReport } from '../../api/types';
import { fmtPrice, fmtTime } from '../../lib/format';

interface Result {
  checked_at: string;
  licence_available: boolean;
  items: { security_code: string; close: string; fetched_at: string; amount?: string | null }[];
}

export function LateCloses({ report, owner }: { report: DailyReport; owner: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const targets = report.stocks.filter(s => s.close === null && s.change_from_previous !== 'removed');
  if (!targets.length) return null;
  return <div className="panel" style={{ padding: 12, marginBottom: 12, minWidth: 0 }}>
    <Button aria-controls={id} aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? '收起定稿后正式收盘价' : '查看定稿后正式收盘价'}
    </Button>
    <div id={id}>{open && <Prices report={report} owner={owner} targets={targets} />}</div>
  </div>;
}

function Prices({ report, owner, targets }: {
  report: DailyReport; owner: string; targets: DailyReport['stocks'];
}) {
  const [result, setResult] = useState<Result | 'error'>();
  useEffect(() => {
    const controller = new AbortController();
    apiGet<Result>(`/daily-reports/${report.date}/late-closes`, {
      viewer_id: owner, generated_at: report.generated_at, account_id: report.account_id,
    }, controller.signal).then(data => {
      if (!controller.signal.aborted) setResult(data);
    }).catch(() => { if (!controller.signal.aborted) setResult('error'); });
    return () => controller.abort();
  }, [report, owner]);
  if (!result) return <p role="status">正在核对定稿后收到的正式日线…</p>;
  if (result === 'error') return <p role="alert">无法核对本期日报，请刷新页面后重试。</p>;
  const byCode = new Map(result.items.map(item => [item.security_code, item]));
  return <section className="small" aria-label="定稿后正式收盘价" style={{ overflowWrap: 'anywhere' }}>
    <p><b>{report.date} · 麦蕊正式收盘价（未复权）</b></p>
    <p>截至 {fmtTime(result.checked_at)}（北京时间），核对本期 {targets.length} 张缺价卡。补充价格仅供对照，日报缺口与盈亏沿用定稿值。</p>
    {!result.licence_available ? <p>本人行情许可当前不可用，暂时无法核对。</p> :
      !byCode.size ? <p>尚未查到定稿后首次可见的当日正式收盘价。</p> :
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
            <td>{item?.amount ?? '—'}</td>
            <td>{item ? fmtTime(item.fetched_at) : '—'}</td>
          </tr>;
        })}</tbody>
      </table></>}
  </section>;
}
