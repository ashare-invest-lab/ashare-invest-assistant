import { Link } from 'react-router';
import { labelOf } from '../../lib/explanations';
import { Tag, Tooltip } from 'antd';
import type { Lifecycle } from '../../api/enums';
import { LIFECYCLE } from '../../i18n/labels';
import { LIFECYCLE_BADGE } from '../../i18n/signalLabels';

/** “模拟中 / 观察中”等非正式生命周期的徽标；已发布不显示 */
export function LifecycleBadge({ lifecycle }: { lifecycle: Lifecycle }) {
  const b = labelOf(LIFECYCLE_BADGE, lifecycle);
  if (!b) return labelOf(LIFECYCLE, lifecycle) ? null : <Tag data-testid="lifecycle-badge">未知</Tag>;
  const base = labelOf(LIFECYCLE, lifecycle) ?? '未知';
  return (
    <Tooltip title={b.tip}>
      <Tag color={b.color} data-testid="lifecycle-badge">{base}</Tag>
    </Tooltip>
  );
}

type ResearchRow = {
  shadow_research?: boolean;
  strategy_name: string;
  strategy_key: string;
  lifecycle: Lifecycle;
  data_as_of?: string | null;
  as_of_date?: string;
};

export function ResearchNotice({ item, security }: { item: ResearchRow; security?: string }) {
  if (!item.shadow_research) return null;
  const day = item.as_of_date ?? item.data_as_of?.slice(0, 10);
  return (
    <span data-testid="shadow-research" style={{ display: 'block', whiteSpace: 'normal', lineHeight: 1.5 }}>
      <strong style={{ background: '#ffe7ba', color: '#613400' }}>影子/研究｜研究用、未经实盘验证</strong>{' '}
      <LifecycleBadge lifecycle={item.lifecycle} />
      {security}{' '}<Link to={`/strategies#shadow-${encodeURIComponent(item.strategy_key)}`}>{item.strategy_name} · {item.strategy_key}</Link>{' '}
      数据日期 {day ?? '未知'}{item.as_of_date ? '（实例状态）' : ''}
    </span>
  );
}
