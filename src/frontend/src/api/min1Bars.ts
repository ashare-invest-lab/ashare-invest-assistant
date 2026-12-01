import { fmtTime } from '../lib/format';
import { dayMinutes } from '../lib/market';
import { apiGet } from './client';
import { ENUMS } from './enums';
import type { Bar, BarsResponse, Gap } from './types';

// 后端 1m 读取接口合入并可用后只需改成 true，ChartPanel 和其它调用方无需改动。
export const USE_MIN1_API: boolean = false;
// 未验证：1m 专用刷新频率尚未裁定，沿用 useBarsOf 的 60 秒，仅 HTTP 模式启用。
export const MIN1_POLL_MS = 60_000;

const params = { freq: '1m', adjust: 'none', limit: 240 } as const;
const decimalPattern = /^-?\d+(?:\.\d+)?$/;
const timestampPattern = /^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$/;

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

function timestamp(value: unknown, field: string) {
  const text = string(value, field);
  if (!timestampPattern.test(text) || !Number.isFinite(Date.parse(text))) invalid(field);
  // Date.parse 可能把无效日（例如 2 月 30 日）滚到下个月。
  const date = text.slice(0, 10);
  if (new Date(date).toISOString().slice(0, 10) !== date) invalid(field);
  return text;
}

function enumValue<T extends string>(value: unknown, values: readonly T[], field: string): T {
  return values.find((candidate) => candidate === value) ?? invalid(field);
}

function adaptBar(value: unknown): Bar {
  const bar = object(value, 'items[]');
  const t = timestamp(bar.t, 't');
  // 未验证：上游原始标签和时区。暂按带偏移的 END-stamped 整分钟解析，
  // 统一交给现有北京时钟绘图；继续使用现有的 240 根时间轴，竞价独立分钟是否纳入未验证。
  const clock = fmtTime(t);
  const hasFractionalSeconds = /T\d{2}:\d{2}:00\.\d*[1-9]/.test(t);
  if (hasFractionalSeconds || !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(clock)) invalid('t');
  // 未验证：是否返回进行中的 bar；暂保留服务端 is_final，不从时钟推断。
  if (typeof bar.is_final !== 'boolean') invalid('is_final');
  return {
    t: `${clock.replace(' ', 'T')}:00+08:00`,
    open: decimal(bar.open, 'open'),
    high: decimal(bar.high, 'high'),
    low: decimal(bar.low, 'low'),
    close: decimal(bar.close, 'close'),
    pre_close: bar.pre_close === null ? null : decimal(bar.pre_close, 'items[].pre_close'),
    // 未验证：上游量额字段、单位及瞬时/累计语义。暂按前端约定接收股和元，原样保留精度。
    volume: decimal(bar.volume, 'volume'),
    amount: decimal(bar.amount, 'amount'),
    avg_price: bar.avg_price === null ? null : decimal(bar.avg_price, 'avg_price'),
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

// 未验证：专用 1m 响应字段、可空性、状态/缺口及空态文案、时效与分页边界。
// 暂复用 BarsResponse，沿用现有缺口标签和 message；不从缺失字段推断停牌或补行情。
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
    pre_close: payload.pre_close === null ? null : decimal(payload.pre_close, 'pre_close'),
    items: list(payload.items, 'items').map(adaptBar),
    next_before: payload.next_before === null ? null : string(payload.next_before, 'next_before'),
    adjust_as_of: null,
    data_status: enumValue(payload.data_status, ENUMS.data_status, 'data_status'),
    data_as_of: payload.data_as_of === null ? null : timestamp(payload.data_as_of, 'data_as_of'),
    gaps: list(payload.gaps, 'gaps').map(adaptGap),
  };
}

function mockMin1Bars(code: string): BarsResponse {
  const bars: BarsResponse = {
    security_code: code, name: '', freq: params.freq, adjust: params.adjust,
    pre_close: null, items: [], next_before: null, adjust_as_of: null,
    data_status: 'unavailable', data_as_of: null,
    gaps: [{ key: 'bars', reason: 'no_source', message: '此证券没有分时演示数据' }],
  };
  if (code === '999994.SH') {
    return { ...bars, name: '虚构股票乙', gaps: [{ key: 'bars', reason: 'not_yet_published', message: '虚构分时数据尚未发布' }] };
  }
  if (code !== '999993.SH') return bars;

  const preClose = '9.90';
  const clocks = dayMinutes('2026-12-01').slice(0, 3);
  let totalVolume = 0;
  let totalAmount = 0;
  const items: Bar[] = clocks.map((t, index) => {
    const close = 10 + index;
    const volume = 100 * (index + 1);
    const amount = close * volume;
    totalVolume += volume;
    totalAmount += amount;
    return {
      t, open: String(close), high: String(close), low: String(close), close: String(close),
      pre_close: preClose, volume: String(volume), amount: String(amount),
      // 未验证：沿用累计成交额 / 累计成交量的展示口径，仅计算虚构数据。
      avg_price: (totalAmount / totalVolume).toFixed(3),
      is_final: index < clocks.length - 1,
    };
  });
  return {
    ...bars, name: '虚构股票甲', pre_close: preClose, items,
    data_status: 'fresh', data_as_of: items[1].t, gaps: [],
  };
}

export async function readMin1Bars(code: string, signal?: AbortSignal, useApi = USE_MIN1_API): Promise<BarsResponse> {
  const payload = useApi
    ? await apiGet<unknown>(`/securities/${encodeURIComponent(code)}/bars`, params, signal)
    : mockMin1Bars(code);
  return adaptMin1Bars(payload);
}
