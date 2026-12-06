import { useQuery } from '@tanstack/react-query';
import { apiGet } from '../../api/client';
import type { DailyReport } from '../../api/types';
import { instantKey } from '../../lib/instant';
import { fmtTime } from '../../lib/format';

interface Observation {
  trade_date: string; scope: string; first_quote_at: string; last_quote_at: string;
  fetched_at: string; finished_at: string; requested: number; observed: number; trading: number;
  up: number | null; flat: number | null; down: number | null;
}

export function LateMarketObservation({ report, owner }: { report: DailyReport; owner: string }) {
  const query = useQuery({
    queryKey: ['late-market-observation', owner, report.date, report.account_id, instantKey(report.generated_at)],
    queryFn: ({ signal }) => apiGet<Observation | null>(`/daily-reports/${report.date}/late-market-observation`, {
      viewer_id: owner, generated_at: report.generated_at, account_id: report.account_id,
    }, signal),
    retry: false, gcTime: 0,
  });
  if (query.isError) return <p className="muted small">暂时无法读取定稿后的市场观察。</p>;
  const o = query.data;
  if (!o) return null;
  const count = (n: number) => n.toLocaleString('zh-CN');
  return <section className="small" aria-label="定稿后核实的市场观察">
    <h3>定稿后核实的市场观察</h3>
    <p>{o.trade_date} · 麦蕊盘后报价 · {o.scope}。当批请求 {count(o.requested)} 只，取得有效报价 {count(o.observed)} 只。</p>
    {o.trading > 0 && <p>可核实成交方向 {count(o.trading)} 只，其中上涨 {o.up}、平盘 {o.flat}、下跌 {o.down}。</p>}
    <p>报价时段 {fmtTime(o.first_quote_at)} 至 {fmtTime(o.last_quote_at)}（北京时间）。</p>
    <p>收件于 {fmtTime(o.fetched_at)}，确证于 {fmtTime(o.finished_at)}（北京时间）。</p>
  </section>;
}
