import { apiGet, request } from './client';
import type { BarAdjust, BarFreq } from './enums';
import type { BarsResponse } from './types';

export async function requestBars(
  code: string, freq: BarFreq, adjust: BarAdjust, limit: number, signal: AbortSignal,
): Promise<BarsResponse & { volumeUnit?: '股' }> {
  const path = `/securities/${encodeURIComponent(code)}/bars`;
  const params = { freq, adjust, limit };
  if (freq !== '1m') return apiGet<BarsResponse>(path, params, signal);

  let volumeUnit: '股' | undefined;
  const bars = await request<BarsResponse>('GET', path, {
    params,
    signal,
    onResponse: (res) => {
      if (res.headers.get('X-Volume-Unit')?.toLowerCase() === 'share') volumeUnit = '股';
    },
  });
  // 304 复用缓存的响应体，单位取本次响应头。缺省由标题按 #602 的股口径显示。
  return { ...bars, volumeUnit };
}
