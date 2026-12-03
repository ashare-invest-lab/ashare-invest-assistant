import type { VolumeUnit } from '../../api/barsRequest';
import type { BarsResponse } from '../../api/types';

type IntradayResponse = Pick<BarsResponse, 'security_code' | 'items' | 'gaps'> & { volumeUnit?: VolumeUnit };

export type IntradayUnitStatus = {
  responsePending: boolean;
  pendingDates: ReadonlySet<string>;
};

export function getIntradayUnitStatus(response: IntradayResponse | undefined): IntradayUnitStatus {
  const pendingDates = new Set<string>();
  if (response?.volumeUnit !== '股') return { responsePending: true, pendingDates };

  const unitGapKeys = new Set(response.gaps.filter(({ message }) => message === '单位待核').map(({ key }) => key));
  for (const bar of response.items) {
    const date = bar.t.slice(0, 10);
    if (!bar.volume?.trim() || unitGapKeys.has(`bars.${response.security_code}.1m.${date}.unit`)) {
      pendingDates.add(date);
    }
  }
  return { responsePending: false, pendingDates };
}

export function isIntradayUnitPending(status: IntradayUnitStatus, t: string): boolean {
  return status.responsePending || status.pendingDates.has(t.slice(0, 10));
}
