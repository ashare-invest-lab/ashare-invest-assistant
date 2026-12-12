import { ResearchNotice } from '../../pages/signals/LifecycleBadge';
import { labelOf, tagOf } from '../../lib/explanations';
import { RiskFlagView } from '../../components/RiskFlagView';
import { Button, Tag, Tooltip } from 'antd';
import { Link, useNavigate } from 'react-router';
import { useCandidateSignals, useSuggestionReasons } from '../../api/queries';
import type { CachedTerminalRow, CandidateSignal, Suggestion } from '../../api/types';
import { ActionBadge, ConfidenceTag, ErrorBox, Loading } from '../../components/common';
import { CardDisclaimer } from '../../components/RiskDisclosure';
import { ACTION_FULL, ACTION_SHORT, HORIZON, REASON_CODE, SIGNAL_STATE } from '../../i18n/labels';

import { INPUT_GAP, INSTANCE_LIST_INCOMPLETE, INSTANCE_READ_ERROR, NO_SIGNAL_YET, type InstanceSummary } from '../../lib/signalEmptyState';

const shortAction = (a: keyof typeof ACTION_FULL) => (labelOf(ACTION_FULL, a) ?? '未知').replace(/^规则信号：|（候选）$/g, '');

export function SuggestionPanel({
  row, suggestion, loading, error, terminalError, instanceError, instanceSummary, inputGapDate,
}: {
  row: CachedTerminalRow | undefined;
  suggestion: Suggestion | undefined;
  loading: boolean;
  error: unknown;
  terminalError?: boolean;
  instanceError?: boolean;
  instanceSummary?: InstanceSummary;
  inputGapDate?: string;
}) {
  const navigate = useNavigate();
  const cs = useCandidateSignals(row?.security_code);
  const reasons = useSuggestionReasons(suggestion?.id);
  const signalOf = (id: string | null): CandidateSignal | undefined => (id ? cs.data?.items.find((c) => c.id === id) : undefined);

  const head = (
    <div className="panel-head">
      <span className="panel-title">候选信号卡{row ? ` · ${row.name}` : ''}</span>
      {suggestion ? <a onClick={() => navigate(`/suggestions/${suggestion.id}`)}>完整详情 ›</a> : null}
    </div>
  );
  if (!row?.suggestion && terminalError) {
    return <>{head}<div className="loading-box">终端数据加载失败，无法读取候选信号卡</div></>;
  }
  if (!row) return head;
  if (!row.suggestion) {
    if (instanceError) return <>{head}<div className="loading-box">{INSTANCE_READ_ERROR}</div></>;
    if (!instanceSummary) return <>{head}<div className="loading-box">正在核对策略实例状态…</div></>;
    if (instanceSummary.confirmedZeroActive) {
      return <>{head}<div className="loading-box" data-testid="suggestion-empty-no-instance">
        <p>当前没有运行中的策略实例，尚未生成候选信号
          {instanceSummary.pausedOrProposedCount > 0 ? `（另有 ${instanceSummary.pausedOrProposedCount} 个已暂停或待确认实例）` : ''}
        </p>
        {instanceSummary.pausedOrProposedCount > 0 ? <><Link to="/strategy-instances">查看我的策略实例 ›</Link>{' '}</> : null}
        <Link to="/strategies">去策略库 ›</Link>{' '}
        <Link to="/strategy-cards">阅读策略知识卡 ›</Link>
      </div></>;
    }
    if (instanceSummary.activeCount > 0) {
      return <>{head}<div className="loading-box" data-testid="suggestion-empty-no-hit">
        <p>已有 {instanceSummary.activeCount}{instanceSummary.truncated ? '+' : ''} 个运行中的策略实例，本股暂无候选信号卡</p>
        <p>{inputGapDate ? <>{INPUT_GAP} <Link to={`/daily-reports/${inputGapDate}`}>查看当日日报缺口 ›</Link></> : NO_SIGNAL_YET}</p>
      </div></>;
    }
    return <>{head}<div className="loading-box">
      {INSTANCE_LIST_INCOMPLETE} <Link to="/strategy-instances">查看我的策略实例 ›</Link>
    </div></>;
  }
  if (error) return <>{head}<ErrorBox error={error} prefix="候选信号卡加载失败" /></>;
  if (loading || !suggestion) return <>{head}<Loading /></>;
  const sg = suggestion;
  return (
    <>
      {head}
      <div className={`consensus-bar ${sg.consensus.status}`} data-testid="consensus-bar">
        {sg.consensus.status === 'divergent'
          ? `存在分歧（${sg.strategies.length} 个策略：${sg.strategies.map((s) => (labelOf(ACTION_SHORT, s.action) ?? '未知')).join(' / ')}）· 并列展示，不合并`
          : sg.consensus.status === 'unanimous'
            ? (sg.strategies[0] ? `各策略一致：${shortAction(sg.strategies[0].action)}` : "各策略一致")
            : sg.consensus.status === 'single' ? '本卡有 1 项策略结论' : '本卡暂无策略结论'}
      </div>
      <div className="right-scroll">
        {sg.strategies.map((s) => {
          const sig = signalOf(s.candidate_signal_id);
          const rs = (reasons.data?.items ?? []).filter((r) => r.signal_id === s.candidate_signal_id && r.status === 'active');
          return (
            <div key={s.strategy_version_id} className="strat-mini">
        <ResearchNotice item={{ ...s, data_as_of: sg.data_as_of }} />
              <div className="sm-head">
                <ActionBadge action={s.action} tLeg={s.t_leg} lifecycle={s.lifecycle} size="lg" />
                <span className="sm-name">{s.strategy_name}</span>
                <span className="muted small">{(labelOf(HORIZON, s.horizon) ?? '未知')} · v{s.version_no}</span>
              </div>
              <div className="sm-row">
                <span>满足度 <b className="mono">{s.score ?? '—'}</b></span>
                <ConfidenceTag c={s.confidence} />
                {s.priority_downweighted ? <Tooltip title="因近期模拟跟踪表现降低排序优先级，不改变动作"><Tag>权重 {s.priority_weight}</Tag></Tooltip> : null}
              </div>
              <div className="sm-row mono small">
                止损 <b className="down">{s.stops.stop_loss ?? '—'}</b>　止盈 <b className="up">{s.stops.take_profit ?? '—'}</b>
                {sig ? <Tag color={tagOf(SIGNAL_STATE, sig.state).color} style={{ marginLeft: 'auto' }}>{tagOf(SIGNAL_STATE, sig.state).text}</Tag> : <span className="muted" style={{ marginLeft: 'auto' }}>不生成候选信号</span>}
              </div>
              <div className="sm-reason small">理由：{s.reasons[0]?.text ?? '—'}</div>
              <div className="sm-counter small">反证：{s.counter_evidence[0]?.text ?? '—'}</div>
              <div className="small muted">失效：{s.invalidation[0]?.text ?? '—'}</div>
              {rs.map((r) => (
                <div key={r.id} className="sm-block small">
                  不可执行：{(labelOf(REASON_CODE, r.code) ?? '未知')}<span className="muted">（解除条件：{r.release_condition.human_text}）</span>
                </div>
              ))}
            </div>
          );
        })}
        {sg.risk_flags.length ? (
          <div className="risk-mini">
            {sg.risk_flags.map((f, i) => (
              <RiskFlagView key={i} flag={f} evidence={sg.evidence} />
            ))}
          </div>
        ) : null}
        {sg.gaps.length ? <div className="gap-mini small">数据缺口：{sg.gaps.map((g) => g.message).join('；')}</div> : null}
        <CardDisclaimer />
      </div>
      <div className="right-actions">
        <Button size="small" onClick={() => navigate(`/suggestions/${sg.id}`)}>维度 × 策略矩阵</Button>
        {/* T-F18：草案按单个候选信号拟定（各策略不合并），这里转到该证券的候选信号列表去选 */}
        <Tooltip title="计划草案按单个候选信号拟定；到候选信号列表选择一条后点“拟定计划草案”">
          <Button size="small" type="primary" onClick={() => navigate(`/candidate-signals?security_code=${encodeURIComponent(sg.security_code)}`)} data-testid="to-signals-for-draft">去候选信号拟定草案</Button>
        </Tooltip>
      </div>
    </>
  );
}
