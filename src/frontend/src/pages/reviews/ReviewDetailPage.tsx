import { Button, Input, Select, Tag } from 'antd';
import { ArrowLeftOutlined } from '@ant-design/icons';
import { hashKey, useQueryClient } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router';
import { useMe } from '../../api/queries';
import { useReviewTrades, type TradePick } from './ReviewTrades';
import { reviewKeys, useCreateReviewVersion, useReview, useReviewVersions } from '../../api/reviewQueries';
import type { DataStatus } from '../../api/enums';
import type { Evidence, Gap, ReviewDetail, ReviewJudgement, ReviewVersion } from '../../api/types';
import { ApiError } from '../../api/client';
import { DataStatusTag, ErrorBox, Loading } from '../../components/common';
import { EvidenceChips } from '../../components/EvidenceChips';
import { isNotApplicable } from '../../lib/dataGaps';
import { labelOf } from '../../lib/explanations';
import { fmtTime } from '../../lib/format';
import { formatReviewGapClauses, metricLabel, metricValueText, REVIEW_BENCHMARK_NOTE, REVIEW_METRIC_KEYS } from '../../lib/reviewMetrics';
import { ReviewJudgementFields } from './ReviewJudgementFields';
import {
  emptyJudgement, incompleteJudgements, judgementCountHint, judgementDraft, judgementLimitError,
  judgementStatus, judgementsForRevision, lessonsLimitError, loneSurrogateError, maxJudgements, readJudgementRows, sameJudgements,
} from './reviewJudgement';

const TIMELINE_LABELS = { review_version: '复盘版本', plan_version: '计划版本', trade: '成交' } as const;
const NOTE_STATUS: readonly DataStatus[] = ['stale', 'partial', 'unavailable'];
const UNKNOWN_JUDGEMENTS = '判断标注未知（响应缺失或格式异常）。';

function ReviewGapNote({ status, gaps, asOf, testId = 'gap-note' }: { status: DataStatus; gaps: Gap[]; asOf?: string | null; testId?: string }) {
  if (!gaps.length && !NOTE_STATUS.includes(status)) return null;
  if (isNotApplicable(gaps)) {
    return (
      <div className="gap-note na small" role="note" aria-label="数据状态说明" data-testid={testId} data-status="not_applicable">
        <b>不适用</b>：该证券类型没有此类数据{gaps[0].message ? `（${gaps[0].message}）` : ''}
      </div>
    );
  }
  const licence = gaps.some((gap) => gap.reason === 'data_licence_unavailable');
  const onlySuspended = gaps.length > 0 && gaps.every((gap) => gap.reason === 'suspended');
  const head = onlySuspended && status !== 'stale' ? '停牌说明'
    : status === 'unavailable' ? '数据暂不可用' : status === 'stale' ? `数据已过期${asOf ? `（截至 ${fmtTime(asOf)}）` : ''}` : status === 'partial' ? '部分数据缺失' : '数据提示';
  const clauses = formatReviewGapClauses(gaps);
  return (
    <div className="gap-note small" role="note" aria-label="数据状态说明" data-testid={testId} data-status={status}>
      <b>{head}</b>
      {clauses.length ? '：' : null}
      {clauses.map((clause, index) => <span key={`${clause}-${index}`}>{index ? '；' : ''}{clause}</span>)}
      {licence ? <> <Link to="/settings/data-licence" data-testid="gap-licence-link">去设置数据证书 ›</Link></> : null}
    </div>
  );
}

function MetricBlock({ version }: { version: ReviewVersion }) {
  const metricGap = version.gaps.find((gap) => gap.key.startsWith('outcome_metrics.'));
  const outcomeMetrics = version.outcome_metrics && typeof version.outcome_metrics === 'object' ? version.outcome_metrics : null;
  return (
    <section className="panel" data-testid="review-metrics">
      <div className="panel-head"><span className="panel-title">实际成交复盘结果指标</span><span className="muted small" data-testid="review-benchmark">{REVIEW_BENCHMARK_NOTE}</span></div>
      <div className="muted small">指标缺口：{metricGap ? (metricGap.message || '未知') : '无'} · 数据截至：{version.data_as_of ? fmtTime(version.data_as_of) : '未知'}</div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, minmax(100px, 1fr))', gap: 8, marginTop: 8 }}>
        {REVIEW_METRIC_KEYS.map((key) => <div key={key}><div className="muted small">{metricLabel(key) ?? '未知指标'}</div><b data-testid={`metric-${key}`}>{metricValueText(outcomeMetrics && Object.hasOwn(outcomeMetrics, key) ? outcomeMetrics[key] : null)}</b></div>)}
      </div>
      <ReviewGapNote status={version.data_status} gaps={version.gaps} asOf={version.data_as_of} testId="review-metric-gap" />
    </section>
  );
}

function EvidenceBlock({ evidence }: { evidence: Evidence[] }) {
  return (
    <section className="panel" data-testid="review-evidence">
      <div className="panel-head"><span className="panel-title">证据</span></div>
      {evidence.length ? evidence.map((item) => (
        <div key={item.id} className="small" style={{ marginBottom: 4 }}>
          <span className="mono">{item.key}</span> = {item.value === null ? '—' : String(item.value)}{item.unit ?? ''}
        </div>
      )) : <span className="muted small">暂无证据</span>}
    </section>
  );
}

function JudgementBlock({ version }: { version: ReviewVersion }) {
  const rows = readJudgementRows(version.attribution?.judgement);
  return (
    <section className="panel" data-testid="review-judgement">
      <div className="panel-head"><span className="panel-title">判断标注</span></div>
      {rows?.length ? rows.map(({ condition_text, fulfilled, note }, index) => (
        <div key={index} className="small" style={{ marginBottom: 4 }}>
          <b>{condition_text ?? '未知'}</b> · {judgementStatus(fulfilled)}{note === undefined ? ' · 未知' : note ? ` · ${note}` : ''}
        </div>
      )) : <span className="muted small">{rows === null ? UNKNOWN_JUDGEMENTS : '暂无判断标注。'}</span>}
    </section>
  );
}

const normalizeLessons = (value: string | null) => value?.trim() ? value : null;
const parseTags = (value: string) => [...new Set(value.split(/[,，、]/).map((tag) => tag.trim()).filter(Boolean))];
const sameTags = (left: string[], right: string[]) => left.length === right.length && left.every((tag, i) => tag === right[i]);
const isVersionConflict = (error: unknown): error is ApiError =>
  error instanceof ApiError && error.status === 409 && error.code === 'VERSION_CONFLICT';

type ReviewVersionDraft = {
  baseVersionNo: number;
  baseLessons: string | null;
  baseTradeIds: string[];
  picks: TradePick[];
  baseTags: string[];
  baseTagsText: string;
  baseJudgement: ReviewJudgement[];
  lessons: string;
  tags: string;
  judgement: ReviewJudgement[];
  judgementNeedsConfirmation: boolean;
  hasRebased: boolean;
  confirmedJudgementSnapshot: string | null;
  retainedTags?: string[];
  rebaseNotes: string[];
};

function rebaseFieldHint(versionNo: number, draftChanged: boolean, latestChanged: boolean) {
  if (!draftChanged) return `将采用第 ${versionNo} 版`;
  if (latestChanged) return `你和第 ${versionNo} 版都改了，改底后保留你的草稿`;
  return '保留你的草稿';
}

function ReviewVersionEditor({ review, shownVersionNo, selectVersion }: { review: ReviewDetail; shownVersionNo: number | null; selectVersion: (versionNo: number) => void }) {
  const [draft, setDraft] = useState<ReviewVersionDraft | null>(null);
  const queryClient = useQueryClient();
  const saveVersion = useCreateReviewVersion(review.id);
  const { current_version: current, current_version_no: currentNo } = review;
  const currentRows = readJudgementRows(current?.attribution?.judgement);
  const { items: latestJudgement, hasMalformed } = judgementDraft(currentRows);
  const trades = useReviewTrades(draft ? review : null, draft?.picks ?? [], (picks) => {
    if (draft) setDraft({ ...draft, picks });
  }, saveVersion.isPending);
  const openDraft = () => {
    trades.reset();
    if (!current || currentNo === null) return;
    saveVersion.reset();
    const tagsText = current.tags.join(', ');
    setDraft({
      baseVersionNo: currentNo,
      baseTradeIds: current.trade_ids,
      picks: [...new Set(current.trade_ids)].map((id) => ({ id })),
      baseLessons: normalizeLessons(current.lessons),
      baseTags: current.tags,
      baseTagsText: tagsText,
      baseJudgement: latestJudgement,
      lessons: current.lessons ?? '',
      tags: tagsText,
      judgement: latestJudgement.length ? latestJudgement : [emptyJudgement],
      judgementNeedsConfirmation: hasMalformed,
      hasRebased: false,
      confirmedJudgementSnapshot: null,
      rebaseNotes: [],
    });
  };

  if (!draft) return <Button size="small" onClick={openDraft} disabled={!trades.owner || !current || currentNo === null} data-testid="review-edit-version">修订当前版</Button>;

  const lessons = normalizeLessons(draft.lessons);
  const lessonsError = lessonsLimitError(lessons);
  // A rebase resets the text baseline while keeping any outstanding draft tag edits.
  const editedTags = draft.tags === draft.baseTagsText ? draft.retainedTags : parseTags(draft.tags);
  const currentTags = current?.tags ?? draft.baseTags;
  const currentLessons = normalizeLessons(current?.lessons ?? null);
  const currentJudgement = current ? latestJudgement : draft.baseJudgement;
  const judgement = judgementsForRevision(draft.judgement);
  const incomplete = incompleteJudgements(draft.judgement);
  const judgementError = judgementLimitError(judgement, incomplete);
  const judgementNeedsConfirmation = draft.judgementNeedsConfirmation || (current !== null && hasMalformed);
  const draftJudgementChanged = !sameJudgements(judgement, judgementsForRevision(draft.baseJudgement))
    || !sameJudgements(incomplete, incompleteJudgements(draft.baseJudgement));
  const latestJudgementChanged = !sameJudgements(currentJudgement, draft.baseJudgement);
  const tags = editedTags ?? currentTags;
  const latestIds = current?.trade_ids ?? draft.baseTradeIds;
  const tradesChanged = !sameTags(trades.ids, draft.baseTradeIds);
  const draftLessonsChanged = lessons !== draft.baseLessons;
  const draftTagsChanged = editedTags !== undefined && !sameTags(editedTags, draft.baseTags);
  const latestLessonsChanged = currentLessons !== draft.baseLessons;
  const latestTagsChanged = !sameTags(currentTags, draft.baseTags);
  const tooManyTags = tags.length > 50;
  const tagsUnicodeError = loneSurrogateError(tags.join(','));
  const tagsDescription = [tagsUnicodeError && 'review-version-tags-unicode', tooManyTags && 'review-version-tags-limit']
    .filter(Boolean).join(' ') || undefined;
  // A background refetch can advance the current version while the draft is open.
  const baseChanged = draft.baseVersionNo !== currentNo;
  const judgementClearNeedsConfirmation = draft.hasRebased && !baseChanged && !judgementNeedsConfirmation
    && judgement.length === 0 && currentJudgement.length > 0;
  // Preserve raw malformed values and row order while ignoring JSON object key order.
  const confirmationSnapshot = judgementNeedsConfirmation
    ? hashKey(['replace', currentNo, { judgement: current?.attribution?.judgement }])
    : judgementClearNeedsConfirmation ? hashKey(['clear', currentNo, currentJudgement]) : null;
  const judgementConfirmed = confirmationSnapshot !== null && draft.confirmedJudgementSnapshot === confirmationSnapshot;
  if (draft.confirmedJudgementSnapshot !== null && !judgementConfirmed) {
    setDraft({ ...draft, confirmedJudgementSnapshot: null });
  }
  const confirmJudgement = (checked: boolean) => setDraft({ ...draft, confirmedJudgementSnapshot: checked ? confirmationSnapshot : null });
  const changed = tradesChanged || lessons !== currentLessons || !sameTags(tags, currentTags)
    || !sameJudgements(judgement, currentJudgement) || (hasMalformed && judgementConfirmed);
  const saveError = saveVersion.error;
  const versionConflict = isVersionConflict(saveError);
  const reportedVersion = versionConflict ? saveError.details?.current_version_no : null;
  // Refetched data may already be newer than the version reported by the 409.
  const conflictVersion = typeof reportedVersion === 'number' ? (currentNo !== null && currentNo > reportedVersion ? currentNo : reportedVersion)
    : baseChanged && !saveVersion.isPending ? currentNo : null;
  const canRebase = conflictVersion !== null && current?.version_no === conflictVersion && currentNo === conflictVersion;
  const canSubmit = current && currentNo !== null && !baseChanged && !versionConflict && changed
    && !trades.blocked && !tooManyTags && !tagsUnicodeError && !judgementError && !lessonsError && !saveVersion.isPending
    && (confirmationSnapshot === null || judgementConfirmed);
  const latestLessonsText = currentLessons ?? '暂无笔记';
  const latestTagsText = currentTags.length ? currentTags.join('、') : '（无）';
  const latestJudgementText = currentRows?.map(({ condition_text, fulfilled, note }) => (
    `${condition_text ?? '未知'} · ${judgementStatus(fulfilled)}${note === undefined ? ' · 未知' : note ? ` · ${note}` : ''}`
  )).join('\n') || (currentRows === null ? UNKNOWN_JUDGEMENTS : '暂无判断标注');
  const rebase = () => {
    if (!canRebase) return;
    const tagsText = draftTagsChanged ? draft.tags : current.tags.join(', ');
    const rebasedJudgement = draftJudgementChanged ? draft.judgement : currentJudgement;
    const rebaseNotes: string[] = [];
    if (draftLessonsChanged && latestLessonsChanged) {
      rebaseNotes.push(`笔记：你和第 ${conflictVersion} 版都改了，已保留你的草稿；第 ${conflictVersion} 版的笔记是「${latestLessonsText}」，提交将覆盖它，请核对。`);
    }
    if (draftTagsChanged && latestTagsChanged) {
      rebaseNotes.push(`标签：你和第 ${conflictVersion} 版都改了，已保留你的草稿；第 ${conflictVersion} 版的标签是「${latestTagsText}」，提交将覆盖它，请核对。`);
    }
    if (draftJudgementChanged && latestJudgementChanged) {
      rebaseNotes.push(`判断标注：你和第 ${conflictVersion} 版都改了，已保留你的草稿。请核对第 ${conflictVersion} 版的判断后再提交。\n${latestJudgementText}`);
    }
    // Reapply only explicit additions/removals. Preserve concurrent additions
    // and don't resurrect a reference the newer version removed.
    const removed = draft.baseTradeIds.filter((id) => !trades.ids.includes(id));
    const added = draft.picks.filter((p) => !draft.baseTradeIds.includes(p.id) && !latestIds.includes(p.id));
    const picks = [...new Set(latestIds)].filter((id) => !removed.includes(id)).map((id) => ({ id }));
    if (tradesChanged && !sameTags(latestIds, draft.baseTradeIds)) {
      rebaseNotes.push('成交引用已按最新版本和你的增删合并。请核对已选明细后再保存。');
    }
    setDraft({
      baseVersionNo: conflictVersion,
      baseTradeIds: latestIds,
      picks: [...picks, ...added],
      baseLessons: currentLessons,
      baseTags: current.tags,
      baseTagsText: tagsText,
      baseJudgement: currentJudgement,
      lessons: draftLessonsChanged ? draft.lessons : current.lessons ?? '',
      tags: tagsText,
      judgement: rebasedJudgement,
      judgementNeedsConfirmation: hasMalformed || (draftJudgementChanged && draft.judgementNeedsConfirmation),
      hasRebased: true,
      confirmedJudgementSnapshot: null,
      retainedTags: draftTagsChanged && !sameTags(tags, currentTags) ? tags : undefined,
      rebaseNotes,
    });
    saveVersion.reset();
    selectVersion(conflictVersion);
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const owner = trades.owner;
    if (!canSubmit || !owner) return;
    saveVersion.mutate({
      base_version_no: currentNo,
      plan_id: review.plan_id,
      security_code: review.security_code,
      period_start: review.period_start,
      period_end: review.period_end,
      plan_version_ids: current.plan_version_ids,
      trade_ids: trades.ids,
      judgement,
      lessons,
      tags,
    }, {
      onError: (error) => {
        if (isVersionConflict(error)) {
          void queryClient.invalidateQueries({ queryKey: reviewKeys.one(review.id) });
          void queryClient.invalidateQueries({ queryKey: reviewKeys.versions(review.id) });
        }
      },
      onSuccess: (updated) => {
        queryClient.setQueryData(reviewKeys.detail(review.id, owner), updated);
        setDraft(null);
        if (updated.current_version_no !== null) selectVersion(updated.current_version_no);
      },
    });
  };

  return (
    <form onSubmit={submit} data-testid="review-version-draft" style={{ display: 'grid', gap: 8, maxWidth: 620, marginTop: 12 }}>
      <div className="small muted" data-testid="review-version-draft-base">
        将以当前第 {draft.baseVersionNo} 版为底修订{shownVersionNo !== null && shownVersionNo !== draft.baseVersionNo ? `（你正在看第 ${shownVersionNo} 版，历史版不会被修改）` : ''}
      </div>
      <label>
        复盘笔记
        <Input.TextArea aria-label="复盘笔记" rows={4} value={draft.lessons} disabled={saveVersion.isPending}
          status={lessonsError ? 'error' : undefined} aria-invalid={!!lessonsError}
          aria-describedby={lessonsError ? 'review-version-lessons-limit' : undefined}
          onChange={(event) => setDraft({ ...draft, lessons: event.target.value })} />
      </label>
      {lessonsError ? <div id="review-version-lessons-limit" className="small error-box" role="alert">{lessonsError}</div> : null}
      <label>
        标签
        <Input aria-label="标签" placeholder="用逗号分隔" value={draft.tags} status={tagsDescription ? 'error' : undefined}
          aria-invalid={!!tagsDescription} aria-describedby={tagsDescription} disabled={saveVersion.isPending}
          onChange={(event) => setDraft({ ...draft, tags: event.target.value })} />
      </label>
      <fieldset style={{ minWidth: 0, margin: 0, padding: 10, display: 'grid', gap: 10 }}>
        <legend>判断标注</legend>
        {draft.judgement.map((item, index) => (
          <div key={index} style={{ display: 'grid', gap: 6 }}>
            <ReviewJudgementFields value={item} disabled={saveVersion.isPending} testIdPrefix="review-draft-judgement"
              testIdSuffix={index === 0 ? '' : `-${index + 1}`}
              onChange={(value) => setDraft({ ...draft, judgement: draft.judgement.map((entry, i) => i === index ? value : entry) })} />
            <div>
              <Button size="small" disabled={saveVersion.isPending} aria-label={`移除第 ${index + 1} 条判断`}
                onClick={() => setDraft({ ...draft, judgement: draft.judgement.filter((_, i) => i !== index) })}>移除判断</Button>
            </div>
          </div>
        ))}
        <div>
          <Button size="small" disabled={saveVersion.isPending || draft.judgement.length >= maxJudgements}
            onClick={() => setDraft({ ...draft, judgement: [...draft.judgement, emptyJudgement] })}>添加判断</Button>
          {draft.judgement.length === maxJudgements ? <span className="small muted"> {judgementCountHint}</span> : null}
        </div>
        {judgementError ? <div className="small error-box" role="alert">{judgementError}</div> : null}
        {judgementNeedsConfirmation ? (
          <div className="small error-box">
            <p>响应中的判断标注缺失或格式异常。请核对草稿。异常状态和备注已留空，空条件的条目会在保存时省略。</p>
            <label>
              <input type="checkbox" checked={judgementConfirmed} disabled={saveVersion.isPending}
                onChange={(event) => confirmJudgement(event.target.checked)} />{' '}
              我已核对异常判断并确认替换
            </label>
          </div>
        ) : null}
        {judgementClearNeedsConfirmation ? (
          <div className="small error-box">
            <label>
              <input type="checkbox" checked={judgementConfirmed} disabled={saveVersion.isPending}
                onChange={(event) => confirmJudgement(event.target.checked)} />{' '}
              提交将清空第 {draft.baseVersionNo} 版已有的 {currentJudgement.length} 条判断，我已核对并确认
            </label>
          </div>
        ) : null}
      </fieldset>
      {trades.field}
      {tagsUnicodeError ? <div id="review-version-tags-unicode" className="small error-box" role="alert">{tagsUnicodeError}</div> : null}
      {tooManyTags ? <div id="review-version-tags-limit" className="small error-box" role="alert">标签最多 50 个。</div> : null}
      {conflictVersion !== null ? (
        <div className="small error-box" role="alert" data-testid="review-version-save-error">
          <div>保存失败：当前已是第 {conflictVersion} 版。你的草稿已保留，可改以第 {conflictVersion} 版为底后再提交。</div>
          {canRebase ? (
            <div data-testid="review-version-conflict-latest" style={{ whiteSpace: 'pre-wrap' }}>
              <div>第 {conflictVersion} 版笔记：{latestLessonsText}（{rebaseFieldHint(conflictVersion, draftLessonsChanged, latestLessonsChanged)}）</div>
              <div>第 {conflictVersion} 版关联 {latestIds.length} 笔成交，改底后保留你的增删。</div>
              <div>第 {conflictVersion} 版标签：{latestTagsText}（{rebaseFieldHint(conflictVersion, draftTagsChanged, latestTagsChanged)}）</div>
              <div>第 {conflictVersion} 版判断标注（{rebaseFieldHint(conflictVersion, draftJudgementChanged, latestJudgementChanged)}）</div>
              <div>{latestJudgementText}</div>
            </div>
          ) : null}
          <Button size="small" data-testid="review-version-rebase" disabled={!canRebase} onClick={rebase}>
            {canRebase ? `改以第 ${conflictVersion} 版为底` : `正在获取第 ${conflictVersion} 版…`}
          </Button>
        </div>
      ) : saveError ? <ErrorBox error={saveError} prefix="保存新版本失败" /> : null}
      {draft.rebaseNotes.length ? (
        <div className="small gap-note" role="note" data-testid="review-version-rebase-note" style={{ whiteSpace: 'pre-wrap' }}>
          {draft.rebaseNotes.map((note) => <div key={note}>{note}</div>)}
        </div>
      ) : null}
      <div style={{ display: 'flex', gap: 8 }}>
        <Button type="primary" htmlType="submit" loading={saveVersion.isPending} disabled={!canSubmit} data-testid="review-version-submit">提交新版本</Button>
        <Button onClick={() => setDraft(null)} disabled={saveVersion.isPending} data-testid="review-version-cancel">取消</Button>
      </div>
    </form>
  );
}

export function ReviewDetailPage() {
  const me = useMe();
  if (me.isPending) return <Loading />;
  if (!me.isSuccess || !me.data.id) return <ErrorBox error={me.error} />;
  return <OwnedDetail key={me.data.id} owner={me.data.id} />;
}

function versionSortRank(versionNo: number) {
  return Number.isInteger(versionNo) && versionNo > 0 ? versionNo : 0;
}

function OwnedDetail({ owner }: { owner: string }) {
  const { id = '' } = useParams();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const review = useReview(id, owner);
  const versions = useReviewVersions(id, owner);
  if (review.isPending) return <div className="page-scroll page" data-testid="review-detail"><Loading /></div>;
  const errorStatus = review.error instanceof ApiError ? review.error.status : null;
  if (!review.data || errorStatus === 401 || errorStatus === 403 || errorStatus === 404) {
    const notFound = errorStatus === 404;
    return <div className="page-scroll page" data-testid="review-detail">{notFound ? <div data-testid="review-not-found">复盘不存在或不属于你。<Link to="/reviews">返回复盘</Link></div> : <ErrorBox error={review.error} />}</div>;
  }
  const r = review.data;
  const evidence = r.evidence ?? [];
  const currentVersion = r.current_version;
  const versionsByNo = new Map(versions.items.map((item) => [item.version_no, item]));
  if (currentVersion) versionsByNo.set(currentVersion.version_no, currentVersion);
  const allVersions = [...versionsByNo.values()].sort((left, right) => versionSortRank(right.version_no) - versionSortRank(left.version_no));
  const defaultNo = currentVersion?.version_no ?? allVersions[0]?.version_no ?? null;
  const requestedNo = Number(searchParams.get('version'));
  const queryNo = Number.isInteger(requestedNo) && requestedNo > 0 ? requestedNo : null;
  const version = allVersions.find((v) => v.version_no === (queryNo ?? defaultNo)) ?? currentVersion;
  const shownNo = version?.version_no ?? null;
  const selectVersion = (versionNo: number) => {
    const next = new URLSearchParams(searchParams);
    next.set('version', String(versionNo));
    setSearchParams(next, { replace: true });
  };
  const planVersionId = version?.plan_version_ids[0];
  const planHref = r.plan_id ? `/plans/${encodeURIComponent(r.plan_id)}${planVersionId ? `?plan_version_id=${encodeURIComponent(planVersionId)}` : ''}` : null;
  return (
    <div className="page-scroll page" data-testid="review-detail">
      <div className="detail-head"><Button size="small" icon={<ArrowLeftOutlined />} onClick={() => navigate('/reviews')}>复盘列表</Button><h2 className="page-title" style={{ margin: 0 }}>{r.name ?? '复盘详情'}</h2><DataStatusTag status={r.data_status} asOf={r.data_as_of} gaps={r.gaps} /></div>
      {review.isRefetchError ? <ErrorBox error={review.error} /> : null}
      <div className="muted small" style={{ margin: '6px 0 10px' }}>{r.security_code ? `证券 ${r.security_code}` : '未填证券'}{planHref ? <> · 计划 <Link to={planHref} data-testid="review-plan-link">{r.plan_id}</Link></> : null} · {r.period_start} ～ {r.period_end} · 创建于 {fmtTime(r.created_at)}</div>
      <ReviewGapNote status={r.data_status} gaps={r.gaps} asOf={r.data_as_of} testId="review-gap" />
      {version ? <>
        <section className="panel" data-testid="review-notes">
          <div className="panel-head"><span className="panel-title">第 {version.version_no} 版笔记</span>{version.tags.map((tag) => <Tag key={tag}>{tag}</Tag>)}</div>
          <p style={{ whiteSpace: 'pre-wrap' }}>{version.lessons || '暂无笔记。'}</p>
          <DataStatusTag status={version.data_status} asOf={version.data_as_of} gaps={version.gaps} />
          <div className="small muted" style={{ marginTop: 6 }}>版本创建于 {fmtTime(version.created_at)}</div>
          {version.excluded_trade_ids?.length ? <div className="small gap-note">有 {version.excluded_trade_ids.length} 笔成交未计入本版。</div> : null}
          {version.trade_ids.length ? <div className="small" style={{ marginTop: 6, overflowWrap: 'anywhere' }}>成交引用：{version.trade_ids.map((tradeId) => <Link key={tradeId} to={`/portfolio?tab=trades&trade_id=${encodeURIComponent(tradeId)}`} data-testid={`review-trade-link-${tradeId}`}>{tradeId}{version.evidence?.some((e) => e.key === 'trade' && e.value === tradeId) ? '（本版有证据）' : '（本版未见成交证据）'} </Link>)}</div> : null}
        </section>
        <JudgementBlock version={version} />
        <MetricBlock version={version} />
      </> : <div className="panel">暂无版本内容。</div>}
      <EvidenceBlock evidence={evidence} />
      <section className="panel" data-testid="review-versions">
        <div className="panel-head"><span className="panel-title">版本</span><Select aria-label="复盘版本" value={shownNo ?? undefined} placeholder="选择版本" loading={versions.isPending} style={{ width: 140 }} options={allVersions.map((v) => ({ value: v.version_no, label: `第 ${v.version_no} 版` }))} onChange={(v: number) => selectVersion(v)} /></div>
        {allVersions.map((v) => <Button key={v.id} size="small" type={v.version_no === shownNo ? 'primary' : 'default'} onClick={() => selectVersion(v.version_no)} data-testid={`review-version-${v.version_no}`}>第 {v.version_no} 版 · {fmtTime(v.created_at)}</Button>)}
        <ReviewVersionEditor key={r.id} review={r} shownVersionNo={shownNo} selectVersion={selectVersion} />
      </section>
      <section className="panel" data-testid="review-timeline"><div className="panel-head"><span className="panel-title">时间线</span></div>{r.timeline.length ? r.timeline.map((item, i) => { const label = labelOf(TIMELINE_LABELS, item.kind); return <div key={`${item.at}-${i}`} className="small"><span className={label ? undefined : 'muted'}>{label ?? '未知'}</span> · {fmtTime(item.at)}{item.version_no ? ` · 第 ${item.version_no} 版` : ''}{item.evidence_ids.length ? <> · <EvidenceChips ids={item.evidence_ids} evidence={evidence} /></> : null}</div>; }) : <span className="muted small">暂无时间线。</span>}</section>
    </div>
  );
}
