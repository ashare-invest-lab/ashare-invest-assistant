import { IS_MOCK } from '../lib/env';
import { fmtTime } from '../lib/format';
import { dayMinutes } from '../lib/market';
import { parseVolumeUnit, type VolumeUnit } from './barsRequest';
import { request } from './client';
import { ENUMS } from './enums';
import type { Bar, BarsResponse, Gap } from './types';

const isProduction = import.meta.env.MODE === 'production';
const isTest = import.meta.env.MODE === 'test';
export const USE_MIN1_API: boolean = isProduction
  || !(IS_MOCK || (isTest && import.meta.env.VITE_USE_MOCK !== 'false'));
export function min1PollInterval(session: string | undefined, useApi: boolean): number | false {
  return useApi && (session === 'morning' || session === 'afternoon' || session === 'closing_auction') ? 60_000 : false;
}

const params = { freq: '1m', adjust: 'none', limit: 240 } as const;
const decimalPattern = /^-?\d+(?:\.\d+)?$/;
const timestampPattern = /^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:00(?:Z|[+-]\d{2}:\d{2})$/;

function invalid(field: string): never {
  throw new Error(`分时响应字段无效：${field}`);
}

function object(value: unknown, field: string): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) invalid(field);
  return value as Record<string, unknown>;
}

function list(value: unknown, field: string): unknown[] {
  if (!Array.isArray(value)) invalid(field);
  return value;
}

function string(value: unknown, field: string): string {
  if (typeof value !== 'string') invalid(field);
  return value;
}

function decimal(value: unknown, field: string) {
  const text = string(value, field);
  if (!decimalPattern.test(text) || !Number.isFinite(Number(text))) invalid(field);
  return text;
}

function nullableDecimal(value: unknown, field: string) {
  return value === null ? null : decimal(value, field);
}

function timestamp(value: unknown, field: string) {
  const text = string(value, field);
  if (!timestampPattern.test(text) || !Number.isFinite(Date.parse(text))) invalid(field);
  // Date.parse 可能把无效日（例如 2 月 30 日）滚到下个月。
  const date = text.slice(0, 10);
  if (new Date(date).toISOString().slice(0, 10) !== date) invalid(field);
  return `${fmtTime(text).replace(' ', 'T')}:00+08:00`;
}

function enumValue<T extends string>(value: unknown, values: readonly T[], field: string): T {
  return values.find((candidate) => candidate === value) ?? invalid(field);
}

function adaptBar(value: unknown): Bar {
  const bar = object(value, 'items[]');
  if (typeof bar.is_final !== 'boolean') invalid('is_final');
  return {
    t: timestamp(bar.t, 't'),
    open: decimal(bar.open, 'open'),
    high: decimal(bar.high, 'high'),
    low: decimal(bar.low, 'low'),
    close: decimal(bar.close, 'close'),
    pre_close: null,
    volume: nullableDecimal(bar.volume, 'volume'),
    amount: nullableDecimal(bar.amount, 'amount'),
    avg_price: nullableDecimal(bar.avg_price, 'avg_price'),
    is_final: bar.is_final,
  };
}

function adaptGap(value: unknown): Gap {
  const gap = object(value, 'gaps[]');
  return {
    key: string(gap.key, 'gaps[].key'),
    reason: enumValue(gap.reason, ENUMS.gap_reason, 'gaps[].reason'),
    message: string(gap.message, 'gaps[].message'),
  };
}

function adaptMin1Bars(value: unknown): BarsResponse {
  const payload = object(value, 'BarsResponse');
  if (payload.freq !== params.freq) invalid('freq');
  if (payload.adjust !== params.adjust) invalid('adjust');
  if (payload.adjust_as_of !== null) invalid('adjust_as_of');
  return {
    security_code: string(payload.security_code, 'security_code'),
    name: string(payload.name, 'name'),
    freq: params.freq,
    adjust: params.adjust,
    pre_close: nullableDecimal(payload.pre_close, 'pre_close'),
    items: list(payload.items, 'items').map(adaptBar).sort((a, b) => a.t.localeCompare(b.t)),
    next_before: payload.next_before === null ? null : timestamp(payload.next_before, 'next_before'),
    adjust_as_of: null,
    data_status: enumValue(payload.data_status, ENUMS.data_status, 'data_status'),
    data_as_of: payload.data_as_of === null ? null : timestamp(payload.data_as_of, 'data_as_of'),
    gaps: list(payload.gaps, 'gaps').map(adaptGap),
  };
}

// 本地编号对照 #586 契约：E1–E4 同号，E6 → E5，E7 → E6，E5/E8 → E7，E9 → E8。
export type Min1Scenario = 'E1' | 'E2' | 'E3' | 'E4' | 'E5' | 'E6' | 'E7' | 'E8' | 'E9';

const mockDate = '2041-05-07';
const mockNames = new Map([['999993.SH', '虚构股票甲'], ['999994.SH', '虚构股票乙']]);
let mockScenario: Min1Scenario | undefined;

/** 切换本地夹具。E3 模拟显式请求当天且 as_of 早于 09:31。 */
export function setMin1Scenario(scenario?: Min1Scenario) {
  mockScenario = scenario;
}

function mockMin1Bars(code: string, tradeDate?: string): BarsResponse {
  const scenario = mockScenario ?? (code === '999993.SH' ? 'E9' : 'E6');
  // 测试显式启用 E9 时可跟随终端夹具交易日，以便和既有盘中事件对齐。
  const date = isTest && mockScenario === 'E9' ? (tradeDate ?? mockDate) : mockDate;
  const name = mockNames.get(code) ?? (code ? '虚构证券' : '');
  const key = `bars.${code}.1m`;
  const empty: BarsResponse = {
    security_code: code, name, freq: params.freq, adjust: params.adjust,
    pre_close: null, items: [], next_before: null, adjust_as_of: null,
    data_status: 'unavailable', data_as_of: null, gaps: [],
  };
  switch (scenario) {
    case 'E1': return { ...empty, gaps: [{ key, reason: 'data_licence_unavailable', message: '无有效行情授权' }] };
    case 'E2': return { ...empty, gaps: [{ key, reason: 'no_source', message: '非交易日，无分钟线' }] };
    case 'E3': return { ...empty, gaps: [{ key, reason: 'not_yet_published', message: '今日尚未开盘' }] };
    case 'E4': return { ...empty, gaps: [{ key: `${key}.${date}`, reason: 'suspended', message: '当日停牌' }] };
    case 'E6': return { ...empty, gaps: [{ key, reason: 'no_source', message: '分钟线尚未采集' }] };
  }

  const partial = scenario === 'E7';
  const clocks = dayMinutes(date).slice(0, 61); // 09:31 至 10:31
  let totalVolume = 0;
  let totalAmount = 0;
  const items: Bar[] = [];
  let complete = true;
  for (const [index, t] of clocks.entries()) {
    if (partial && index >= 10 && index <= 14) {
      complete = false;
      continue;
    }
    const cents = 1000 + index % 8;
    const close = (cents / 100).toFixed(2);
    // 夹具量额已经是股和元。真实麦蕊 1m 的原始量额单位未验证。
    const shares = 100 * (1 + index % 5);
    const amount = cents * (shares / 100);
    const volume = scenario === 'E5' && index === 2 ? null : shares;
    if (volume === null) complete = false;
    else if (complete) {
      totalVolume += volume;
      totalAmount += amount;
    }
    items.push({
      t, open: close, high: close, low: close, close,
      pre_close: null, volume: volume === null ? null : String(volume), amount: String(amount),
      avg_price: complete ? (totalAmount / totalVolume).toFixed(3) : null,
      is_final: scenario !== 'E9' || index < clocks.length - 1,
    });
  }
  // E5 无显式采集失败记录。E8 模拟盘中 10:34:01，最新 10:31 已超过 180 秒。
  return {
    ...empty, pre_close: partial ? null : '9.90', items,
    data_status: partial ? 'partial' : scenario === 'E9' ? 'fresh' : 'stale',
    data_as_of: items.at(-1)?.t ?? null,
    gaps: partial ? [
      { key: `${key}.${date}T09:41/09:45`, reason: 'no_source', message: '缺 5 分钟' },
      { key: `${key}.pre_close`, reason: 'no_source', message: '上一交易日收盘价不可用' },
    ] : [],
  };
}

export async function readMin1Bars(
  code: string, signal?: AbortSignal, useApi = USE_MIN1_API, tradeDate?: string,
): Promise<BarsResponse & { volumeUnit: VolumeUnit }> {
  if (!isProduction && !useApi) {
    return { ...adaptMin1Bars(mockMin1Bars(code, tradeDate)), volumeUnit: '股' };
  }

  let volumeUnit: VolumeUnit = '单位待核';
  const payload = await request<unknown>('GET', `/securities/${encodeURIComponent(code)}/bars`, {
    params,
    signal,
    onResponse: (res) => {
      volumeUnit = parseVolumeUnit(res.headers.get('X-Volume-Unit'));
    },
  });
  return { ...adaptMin1Bars(payload), volumeUnit };
}
