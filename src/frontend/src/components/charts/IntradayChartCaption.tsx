import type { VolumeUnit } from '../../api/barsRequest';
import type { Bar } from '../../api/types';
import { fmtClock, fmtPrice } from '../../lib/format';

type CaptionBar = Pick<Bar, 't' | 'close'> & {
  volume: Bar['volume'] | null;
  amount: Bar['amount'] | null;
};

export function IntradayChartCaption({ bars, securityType, volumeUnit = '单位待核' }: {
  bars: readonly CaptionBar[];
  securityType?: string | null;
  volumeUnit?: VolumeUnit;
}) {
  // 契约的 t 统一带 +08:00，可直接按字符串取最新 bar。
  const last = bars.reduce<CaptionBar | undefined>((latest, bar) => !latest || bar.t >= latest.t ? bar : latest, undefined);
  if (!last) return null;
  const clock = fmtClock(last.t);
  return (
    <div className="chart-title">
      交易日 <span data-testid="intraday-trade-date">{last.t.slice(0, 10)}</span>
      {' · 末价 '}<span data-testid="intraday-last-close">{fmtPrice(last.close, securityType)}</span>
      {' · 北京时间 '}<time data-testid="intraday-last-time" dateTime={last.t} title={clock.title}>{clock.text}</time>
      {' · 成交量 '}<span data-testid="intraday-last-volume">{last.volume?.trim() ? last.volume : '—'}</span>
      {' '}<span data-testid="intraday-volume-unit">{volumeUnit}</span>
      {' · 成交额 '}<span data-testid="intraday-last-amount">{last.amount?.trim() ? last.amount : '—'}</span> 元
    </div>
  );
}
