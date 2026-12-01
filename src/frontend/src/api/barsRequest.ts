import { apiGet, request } from './client';
import type { BarAdjust, BarFreq } from './enums';
import type { BarsResponse } from './types';

export type VolumeUnit = '股' | '单位待核';

export function parseVolumeUnit(header: string | null): VolumeUnit {
  return header?.trim().toLowerCase() === 'share' ? '股' : '单位待核';
}

export async function requestBars(
  code: string, freq: BarFreq, adjust: BarAdjust, limit: number, signal: AbortSignal,
): Promise<BarsResponse & { volumeUnit?: VolumeUnit }> {
  const path = `/securities/${encodeURIComponent(code)}/bars`;
  const params = { freq, adjust, limit };
  if (freq !== '1m') return apiGet<BarsResponse>(path, params, signal);

  let volumeUnit: VolumeUnit = '单位待核';
  const bars = await request<BarsResponse>('GET', path, {
    params,
    signal,
    onResponse: (res) => {
      volumeUnit = parseVolumeUnit(res.headers.get('X-Volume-Unit'));
    },
  });
  // 304 复用缓存的响应体，单位取本次响应头。
  return { ...bars, volumeUnit };
}
