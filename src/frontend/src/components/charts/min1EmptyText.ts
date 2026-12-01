import type { Gap } from '../../api/types';

export function min1EmptyText(gap?: Pick<Gap, 'reason' | 'message'>): string {
  switch (gap?.reason) {
    case 'data_licence_unavailable': return '无授权';
    case 'no_source': return gap.message?.includes('非交易日') ? '非交易日' : '未采集';
    case 'not_yet_published': return '未开盘';
    case 'suspended': return '停牌';
    case 'upstream_error': return '采集异常';
    default: return '未采集';
  }
}
