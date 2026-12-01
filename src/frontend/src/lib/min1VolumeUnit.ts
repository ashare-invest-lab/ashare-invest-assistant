export type VolumeUnit = 'share' | 'unverified';

export const VOLUME_UNIT_PENDING = '单位待核';

// 后端 #602 在读取边界确认并投影为股后才提供 share。
export function parseVolumeUnit(header: string | null | undefined): VolumeUnit {
  return header?.trim().toLowerCase() === 'share' ? 'share' : 'unverified';
}

function parseDecimal(value: string | null | undefined) {
  const match = value?.trim().match(/^([+-]?)(\d+)(?:\.(\d+))?$/);
  if (!match) return null;
  const fraction = match[3] ?? '';
  return {
    coefficient: BigInt(match[1] + match[2] + fraction),
    scale: 10n ** BigInt(fraction.length),
  };
}

/** 用整数余数判断舍入中点，ROUND_HALF_UP 的中点远离零。 */
function divideHalfUp(numerator: bigint, denominator: bigint, places: number): string {
  const negative = (numerator < 0n) !== (denominator < 0n);
  const dividend = (numerator < 0n ? -numerator : numerator) * 10n ** BigInt(places);
  const divisor = denominator < 0n ? -denominator : denominator;
  let rounded = dividend / divisor;
  if (2n * (dividend % divisor) >= divisor) rounded += 1n;

  const digits = rounded.toString().padStart(places + 1, '0');
  const sign = negative && rounded !== 0n ? '-' : '';
  return `${sign}${digits.slice(0, -places)}.${digits.slice(-places)}`;
}

/** 传入累计量额，按日内分时契约 §3.7 计算元/股并保留两位。 */
export function computeVwap(
  volume: string | null | undefined,
  amount: string | null | undefined,
  unit: VolumeUnit,
): string | null {
  if (unit !== 'share') return null;
  const quantity = parseDecimal(volume);
  const turnover = parseDecimal(amount);
  if (!quantity || !turnover || quantity.coefficient === 0n) return null;

  return divideHalfUp(turnover.coefficient * quantity.scale, quantity.coefficient * turnover.scale, 2);
}

/** 日内分时契约 §3.7 的偏离值为百分数，保留四位。 */
export function computeDevPct(close: string | null | undefined, vwap: string | null | undefined): string | null {
  const price = parseDecimal(close);
  const average = parseDecimal(vwap);
  if (!price || !average || average.coefficient === 0n) return null;

  const scaledAverage = average.coefficient * price.scale;
  const difference = price.coefficient * average.scale - scaledAverage;
  return divideHalfUp(difference * 100n, scaledAverage, 4);
}
