import { ResearchNotice } from './signals/LifecycleBadge';
import { tagOf } from '../lib/explanations';
import { Link, useSearchParams } from 'react-router';
import { Alert, Input, Select, Table, Tag } from 'antd';
import { useStrategyInstances } from '../api/strategyQueries';
import { useSuggestionPages } from '../api/suggestionQueries';
import { ENUMS } from '../api/enums';
import type { SuggestionListItem } from '../api/types';
import { ActionBadge, ConsensusBadge, EmptyState, ErrorBox, Loading } from '../components/common';
import { CursorPager } from '../components/CursorPager';
import { EXECUTABILITY, SUGGESTION_STATUS } from '../i18n/labels';
import { fmtTime } from '../lib/format';
import {
  INSTANCE_LIST_INCOMPLETE, INSTANCE_READ_ERROR, NO_SIGNAL_YET, summarizeInstances,
} from '../lib/signalEmptyState';

/** 当前卡与历史卡都读真实接口；不再跳首张或用占位页吞掉筛选参数。 */
export function SuggestionIndex() {
  const [params, setParams] = useSearchParams();
  const status = params.get('status') ?? 'active';
  const securityCode = params.get('security_code') ?? '';
  const valid = (ENUMS.suggestion_status as readonly string[]).includes(status) && (!securityCode || /^(?:\d{6}\.(?:SH|SZ|BJ))$/.test(securityCode));
  const q = useSuggestionPages(status, securityCode, valid);
  const rows = q.data?.pages.flatMap((p) => p.items) ?? [];
  const hasFilter = status !== 'active' || Boolean(securityCode.trim());
  const iq = useStrategyInstances(valid && !hasFilter && q.isSuccess && rows.length === 0);
  const change = (key: string, value: string) => { const next = new URLSearchParams(params); if (value) next.set(key, value); else next.delete(key); setParams(next); };
  const emptyText = (() => {
    if (hasFilter) {
      return <EmptyState title="当前筛选没有候选信号卡" description="可调整卡片状态或证券代码筛选；空列表不代表没有风险或已有模拟结果。" />;
    }
    if (iq.isError) {
      return <EmptyState title={INSTANCE_READ_ERROR} description="请稍后刷新重试；空列表不代表没有风险或未启用策略。" />;
    }
    if (iq.isPending || !iq.isSuccess || !iq.data) {
      return <EmptyState title="正在核对策略实例状态…" description="请稍候，正在确认是否有运行中的策略实例。" />;
    }
    const s = summarizeInstances(iq.data);
    if (s.confirmedZeroActive) {
      return (
        <EmptyState
          title="当前没有运行中的策略实例，尚未生成候选信号卡"
          description={<>
            {s.pausedOrProposedCount > 0 ? `另有 ${s.pausedOrProposedCount} 个已暂停或待确认实例；` : null}
            <Link to="/strategies">去策略库 ›</Link> · <Link to="/strategy-cards">阅读策略知识卡 ›</Link>
            {s.pausedOrProposedCount > 0 ? <> · <Link to="/strategy-instances">查看我的策略实例 ›</Link></> : null}
          </>}
        />
      );
    }
    if (s.activeCount > 0) {
      return (
        <EmptyState
          title={`已有 ${s.activeCount}${s.truncated ? '+' : ''} 个运行中的策略实例，当前暂无生效的候选信号卡`}
          description={`${NO_SIGNAL_YET}；空列表不代表没有风险或已有模拟结果。`}
        />
      );
    }
    return (
      <EmptyState
        title={INSTANCE_LIST_INCOMPLETE}
        description={<><Link to="/strategy-instances">查看我的策略实例 ›</Link></>}
      />
    );
  })();
  return <div className="page-scroll"><div className="page" data-testid="suggestions-page">
    <h2 className="page-title">候选信号卡列表</h2>
    <p className="muted">各策略并列展示，证据链与风控提示见详情；动作需结合您的计划条件判断。</p>
    <div style={{ display: 'flex', gap: 12, marginBottom: 12 }}>
      <Select aria-label="卡片状态" value={status} style={{ width: 160 }} onChange={(v) => change('status', v)} options={ENUMS.suggestion_status.map((value) => ({ value, label: tagOf(SUGGESTION_STATUS, value).text }))} />
      <Input.Search key={securityCode} aria-label="证券代码筛选" defaultValue={securityCode} placeholder="证券代码，如 600000.SH" allowClear style={{ width: 300 }} onSearch={(value) => change('security_code', value.trim().toUpperCase())} />
    </div>
    {!valid ? <Alert type="warning" title="筛选参数格式不正确" /> : q.isPending ? <Loading /> : q.isError ? <ErrorBox error={q.error} /> : <>
      <Table<SuggestionListItem> size="small" rowKey="id" pagination={false} dataSource={rows} columns={[
        { title: '证券 / 详情', key: 'security', render: (_, s) => <Link to={`/suggestions/${s.id}`}>{s.name} <span className="mono">{s.security_code}</span></Link> },
        { title: '生成时间', key: 'at', render: (_, s) => fmtTime(s.created_at) },
        { title: '状态', key: 'status', render: (_, s) => <Tag color={tagOf(SUGGESTION_STATUS, s.status).color}>{tagOf(SUGGESTION_STATUS, s.status).text}</Tag> },
        { title: '各策略候选信号', key: 'actions', render: (_, s) => <div className="badges">{s.actions.map((a) => <span key={a.strategy_key}><ResearchNotice item={a} /><ActionBadge action={a.action} strategyName={a.strategy_name} tLeg={a.t_leg} lifecycle={a.lifecycle} /></span>)}</div> },
        { title: '共识', key: 'consensus', render: (_, s) => <ConsensusBadge status={s.consensus} /> },
        { title: '满足度', key: 'score', render: (_, s) => s.top_score ?? '—' },
        { title: '可执行性', key: 'executability', render: (_, s) => tagOf(EXECUTABILITY, s.executability_status).text },
      ]} locale={{ emptyText }} />
      <CursorPager query={q} loaded={rows.length} />
    </>}
  </div></div>;
}
