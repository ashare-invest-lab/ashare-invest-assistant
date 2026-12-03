import type { Bar } from '../../api/types';
import { fmtClock, fmtPrice } from '../../lib/format';
import { isIntradayUnitPending, type IntradayUnitStatus } from './intradayUnitStatus';

type CaptionBar = Pick<Bar, 't' | 'close' | 'volume' | 'avg_price' | 'amount'>;

export function IntradayChartCaption({ bars, securityType, unitStatus }: {
  bars: readonly CaptionBar[];
  securityType?: string | null;
  unitStatus: IntradayUnitStatus;
}) {
  // 契约的 t 统一带 +08:00，可直接按字符串取最新 bar。
  const last = bars.reduce<CaptionBar | undefined>((latest, bar) => !latest || bar.t >= latest.t ? bar : latest, undefined);
  if (!last) return null;
  const clock = fmtClock(last.t);
  const unitPending = isIntradayUnitPending(unitStatus, last.t);
  const volume = last.volume?.trim() ?? '';
  return (
    <div className="chart-title">
      交易日 <span data-testid="intraday-trade-date">{last.t.slice(0, 10)}</span>
      {' · 末价 '}<span data-testid="intraday-last-close">{fmtPrice(last.close, securityType)}</span>
      {' · 北京时间 '}<time data-testid="intraday-last-time" dateTime={last.t} title={clock.title}>{clock.text}</time>
      {' · 成交量 '}{unitPending ? (
        <span data-testid="intraday-last-volume"><span data-testid="intraday-volume-unit">单位待核</span></span>
      ) : (
        <><span data-testid="intraday-last-volume">{/^-?0+(?:\.0+)?$/.test(volume) ? '0' : volume}</span>{' '}<span data-testid="intraday-volume-unit">股</span></>
      )}
      {' · 均价 '}<span data-testid="intraday-last-avg">{unitPending ? '单位待核' : last.avg_price?.trim() || '—'}</span>
      {' · 成交额 '}<span data-testid="intraday-last-amount">{last.amount?.trim() ? last.amount : '—'}</span> 元
    </div>
  );
}
