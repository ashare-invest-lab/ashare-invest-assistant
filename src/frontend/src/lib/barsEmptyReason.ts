import type { BarFreq } from '../api/enums';
import type { Gap } from '../api/types';

const UNCOLLECTED_TEXT: Record<BarFreq, string> = {
  '1m': '暂无分时数据（未采集）',
  d: '暂无日 K 数据（未采集）',
  w: '暂无周 K 数据（未采集）',
};

export function barsEmptyReason(gaps: readonly Gap[] | undefined, freq: BarFreq): string {
  if (gaps?.some((gap) => gap.reason === 'suspended')) return '停牌：当日无行情';
  if (gaps?.some((gap) => gap.reason === 'data_licence_unavailable')) return '你的数据证书不可用';
  if (gaps?.some((gap) => gap.reason === 'not_yet_published')) return '尚未开盘';
  if (gaps?.some((gap) => gap.reason === 'no_source' && gap.message.includes('非交易日'))) return '非交易日';
  if (gaps?.some((gap) => gap.reason === 'no_source' && gap.key === 'bars')) {
    return freq === '1m' ? '数据尚未接入' : '前复权/周 K 数据尚未接入';
  }
  if (gaps?.some((gap) => gap.reason === 'upstream_error')) return '采集异常';
  return UNCOLLECTED_TEXT[freq];
}
