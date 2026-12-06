import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { http, HttpResponse } from 'msw';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { routes } from '../../app/routes';
import { preloadRoutes } from '../../test/preloadRoutes';
import { server } from '../../mocks/server';
import type { ReviewCreate, ReviewDetail, ReviewJudgement, ReviewVersion, ReviewVersionCreate } from '../../api/types';

const API = '/api/v1';
const REVIEW_ID = 'review-m1206-rv-02-fictional';
const DETAIL_PATH = `/reviews/${REVIEW_ID}`;
const NOW = '2026-11-20T16:30:00+08:00';
const subject = { plan_id: null, security_code: '999992.SH', period_start: '2026-11-01', period_end: '2026-11-20' };
const stat = (value: string | null) => ({
  value, n: value === null ? 0 : 3, window: `${subject.period_start}/${subject.period_end}`, small_sample: true,
});
const v1Judgement: ReviewJudgement = { condition_text: '首版虚构判断', fulfilled: true, note: '首版备注' };
const latestJudgement: ReviewJudgement = { condition_text: '并发版虚构判断', fulfilled: null, note: '并发版备注' };

const version = (versionNo: number, judgement: ReviewJudgement[], lessons: string | null = null): ReviewVersion => ({
  id: `${REVIEW_ID}-v${versionNo}`, version_no: versionNo, plan_version_ids: [], trade_ids: [],
  snapshot_id: null, lessons, tags: [], attribution: { judgement, execution: [], market: [] },
  outcome_metrics: { holding_return: stat(null), benchmark_return: stat(null), excess_return: stat(null), max_drawdown: stat(null) },
  created_at: NOW, data_status: 'partial', data_as_of: null, gaps: [],
});

function detail(current: ReviewVersion): ReviewDetail {
  return {
    ...subject, id: REVIEW_ID, name: '虚构证券', current_version_no: current.version_no,
    created_at: NOW, data_status: current.data_status, data_as_of: current.data_as_of, gaps: current.gaps,
    current_version: current, evidence: [], timeline: [],
  };
}

function mockReviews(initial?: ReviewVersion, concurrent?: ReviewVersion) {
  let versions = initial ? [initial] : [];
  const creations: ReviewCreate[] = [];
  const revisions: ReviewVersionCreate[] = [];
  server.use(
    http.get(`${API}/accounts`, () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(`${API}/reviews`, () => HttpResponse.json({ items: versions.length ? [detail(versions[0])] : [], next_cursor: null })),
    http.get(`${API}${DETAIL_PATH}`, () => HttpResponse.json(detail(versions[0]))),
    http.get(`${API}${DETAIL_PATH}/versions`, () => HttpResponse.json({ items: versions, next_cursor: null })),
    http.post(`${API}/reviews`, async ({ request }) => {
      const body = await request.json() as ReviewCreate;
      creations.push(body);
      versions = [version(1, body.judgement, body.lessons)];
      return HttpResponse.json(detail(versions[0]), { status: 201 });
    }),
    http.post(`${API}${DETAIL_PATH}/versions`, async ({ request }) => {
      const body = await request.json() as ReviewVersionCreate;
      revisions.push(body);
      if (concurrent && revisions.length === 1) versions = [concurrent, ...versions];
      if (body.base_version_no !== versions[0].version_no) {
        return HttpResponse.json({
          error: {
            code: 'VERSION_CONFLICT', message: '版本号已变化', details: { current_version_no: versions[0].version_no },
            request_id: 'm1206-rv-02-fictional-conflict',
          },
        }, { status: 409 });
      }
      versions = [version(body.base_version_no + 1, body.judgement, body.lessons), ...versions];
      return HttpResponse.json(detail(versions[0]), { status: 201 });
    }),
  );
  return { creations, revisions };
}

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
  return router;
}

async function openCreate(user: ReturnType<typeof userEvent.setup>) {
  expect(await screen.findByText('暂无复盘记录')).toBeVisible();
  await user.click(screen.getByRole('button', { name: '新建复盘' }));
  const form = within(screen.getByTestId('review-create-form'));
  await user.type(form.getByLabelText('证券代码'), subject.security_code);
  await user.type(form.getByLabelText('起始日期'), subject.period_start);
  await user.type(form.getByLabelText('结束日期'), subject.period_end);
  return form;
}

async function openDraft(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: '修订当前版' }));
  return within(screen.getByTestId('review-version-draft'));
}

beforeAll(() => preloadRoutes(routes), 30_000);

describe('复盘判断标注', () => {
  it.each([
    { status: '已满足', fulfilled: true },
    { status: '未满足', fulfilled: false },
    { status: '未知', fulfilled: null },
  ])('M1206-RV-02 从空列表新建并保存 $status 判断', async ({ status, fulfilled }) => {
    const user = userEvent.setup();
    const { creations } = mockReviews();
    const router = renderAt('/reviews');
    const form = await openCreate(user);
    const annotation = { condition_text: '虚构入场条件', fulfilled, note: '用户核对备注' };
    await user.type(form.getByTestId('review-create-judgement-condition'), ` ${annotation.condition_text} `);
    await user.selectOptions(form.getByTestId('review-create-judgement-fulfilled'), status);
    await user.type(form.getByTestId('review-create-judgement-note'), ` ${annotation.note} `);
    await user.click(form.getByTestId('submit-review'));

    const judgement = await screen.findByTestId('review-judgement');
    expect(router.state.location.pathname).toBe(DETAIL_PATH);
    expect(screen.getByTestId('review-notes')).toHaveTextContent('第 1 版笔记');
    expect(judgement).toHaveTextContent(`${annotation.condition_text} · ${status} · ${annotation.note}`);
    expect(creations).toEqual([expect.objectContaining({ ...subject, judgement: [annotation] })]);
    expect(creations[0]).not.toHaveProperty('outcome_metrics');
  });

  it.each([
    { scenario: '未填写判断', condition: '' },
    { scenario: '判断文字只有空白', condition: '   ' },
  ])('M1206-RV-02 $scenario 时保留原新建流程', async ({ condition }) => {
    const user = userEvent.setup();
    const { creations } = mockReviews();
    renderAt('/reviews');
    const form = await openCreate(user);
    await user.type(form.getByLabelText('复盘笔记'), '仅保存复盘笔记');
    await user.type(form.getByLabelText('标签'), '执行纪律');
    if (condition) {
      await user.type(form.getByTestId('review-create-judgement-condition'), condition);
      await user.selectOptions(form.getByTestId('review-create-judgement-fulfilled'), '未满足');
      await user.type(form.getByTestId('review-create-judgement-note'), '无条件原文的备注');
    }
    await user.click(form.getByTestId('submit-review'));

    expect(await screen.findByTestId('review-judgement')).toHaveTextContent('暂无判断标注');
    expect(creations).toEqual([expect.objectContaining({ ...subject, judgement: [], lessons: '仅保存复盘笔记', tags: ['执行纪律'] })]);
  });

  it('M1206-RV-02 仅修改判断即可提交，切回首版仍显示冻结原文', async () => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1, [v1Judgement, { condition_text: '首版另一条判断', fulfilled: null, note: null }]));
    const router = renderAt(DETAIL_PATH);
    const form = await openDraft(user);
    const submit = form.getByTestId('review-version-submit');
    const condition = form.getByTestId('review-draft-judgement-condition');
    const status = form.getByTestId('review-draft-judgement-fulfilled');
    const note = form.getByTestId('review-draft-judgement-note');
    expect(submit).toBeDisabled();
    expect(condition).toHaveValue(v1Judgement.condition_text);
    expect(status).toHaveDisplayValue('已满足');
    expect(note).toHaveValue(v1Judgement.note);

    await user.clear(condition);
    await user.type(condition, '第二版虚构判断');
    await user.selectOptions(status, '未满足');
    await user.clear(note);
    await user.click(form.getByRole('button', { name: '移除第 2 条判断' }));
    await user.click(form.getByRole('button', { name: '添加判断' }));
    await user.type(form.getByTestId('review-draft-judgement-condition-2'), '第二版新增判断');
    await user.click(submit);

    await waitFor(() => expect(router.state.location.search).toBe('?version=2'));
    expect(revisions).toEqual([expect.objectContaining({ base_version_no: 1, judgement: [
      { condition_text: '第二版虚构判断', fulfilled: false, note: null },
      { condition_text: '第二版新增判断', fulfilled: null, note: null },
    ] })]);
    const judgement = screen.getByTestId('review-judgement');
    expect(judgement).toHaveTextContent('第二版虚构判断 · 未满足');
    expect(judgement).toHaveTextContent('第二版新增判断 · 未知');
    expect(judgement).not.toHaveTextContent(v1Judgement.condition_text);

    await user.click(screen.getByTestId('review-version-1'));
    expect(judgement).toHaveTextContent('首版虚构判断 · 已满足 · 首版备注');
    expect(judgement).toHaveTextContent('首版另一条判断 · 未知');
    expect(judgement).not.toHaveTextContent('第二版');
  });

  it('M1206-RV-02 409 保留判断草稿，核对并改底后才可重试', async () => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1, [v1Judgement]), version(2, [latestJudgement]));
    renderAt(DETAIL_PATH);
    const form = await openDraft(user);
    const annotation = { condition_text: '草稿虚构判断', fulfilled: false, note: '草稿备注' };
    const condition = form.getByTestId('review-draft-judgement-condition');
    const status = form.getByTestId('review-draft-judgement-fulfilled');
    const note = form.getByTestId('review-draft-judgement-note');
    const submit = form.getByTestId('review-version-submit');
    await user.clear(condition);
    await user.type(condition, annotation.condition_text);
    await user.selectOptions(status, '未满足');
    await user.clear(note);
    await user.type(note, annotation.note);
    await user.click(submit);

    expect(await form.findByTestId('review-version-save-error')).toHaveTextContent('当前已是第 2 版');
    const latest = await form.findByTestId('review-version-conflict-latest');
    expect(latest).toHaveTextContent('并发版虚构判断 · 未知 · 并发版备注');
    expect(condition).toHaveValue(annotation.condition_text);
    expect(status).toHaveDisplayValue('未满足');
    expect(note).toHaveValue(annotation.note);
    expect(submit).toBeDisabled();
    await user.click(submit);
    expect(revisions).toHaveLength(1);

    await user.click(form.getByRole('button', { name: '改以第 2 版为底' }));
    expect(form.getByTestId('review-version-draft-base')).toHaveTextContent('将以当前第 2 版为底修订');
    const rebaseNote = form.getByTestId('review-version-rebase-note');
    expect(rebaseNote).toHaveTextContent('请核对第 2 版的判断后再提交');
    expect(rebaseNote).toHaveTextContent('并发版虚构判断 · 未知 · 并发版备注');
    expect(condition).toHaveValue(annotation.condition_text);
    expect(status).toHaveDisplayValue('未满足');
    expect(note).toHaveValue(annotation.note);
    await user.click(submit);
    await waitFor(() => expect(revisions).toEqual([
      expect.objectContaining({ base_version_no: 1, judgement: [annotation] }),
      expect.objectContaining({ base_version_no: 2, judgement: [annotation] }),
    ]));
    expect(await within(screen.getByTestId('review-judgement')).findByText(annotation.condition_text)).toBeVisible();
  });

  it('M1206-RV-02 改底时采用自己未编辑的最新版判断', async () => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1, [v1Judgement]), version(2, [latestJudgement]));
    renderAt(DETAIL_PATH);
    const form = await openDraft(user);
    const submit = form.getByTestId('review-version-submit');
    await user.type(form.getByLabelText('复盘笔记'), '并发时只修改笔记');
    await user.click(submit);
    await user.click(await form.findByRole('button', { name: '改以第 2 版为底' }));
    expect(form.getByTestId('review-draft-judgement-condition')).toHaveValue(latestJudgement.condition_text);
    expect(form.getByTestId('review-draft-judgement-fulfilled')).toHaveDisplayValue('未知');
    expect(form.getByTestId('review-draft-judgement-note')).toHaveValue(latestJudgement.note);
    await user.click(submit);

    await waitFor(() => expect(revisions).toEqual([
      expect.objectContaining({ base_version_no: 1, judgement: [v1Judgement] }),
      expect.objectContaining({ base_version_no: 2, judgement: [latestJudgement], lessons: '并发时只修改笔记' }),
    ]));
  });

  it('M1206-RV-02 非空结果指标下，已有未知和新增未选状态都保存为 null', async () => {
    const user = userEvent.setup();
    const annotation = { condition_text: '尚未核对的虚构条件', fulfilled: null, note: null };
    const withMetrics = {
      ...version(1, [annotation]),
      outcome_metrics: { holding_return: stat('18.5'), benchmark_return: stat('2.5'), excess_return: stat('16'), max_drawdown: stat('-3') },
    };
    const { revisions } = mockReviews(withMetrics);
    renderAt(DETAIL_PATH);
    expect(await screen.findByTestId('review-judgement')).toHaveTextContent('尚未核对的虚构条件 · 未知');
    expect(screen.getByTestId('metric-holding_return')).toHaveTextContent('18.5');
    expect(screen.getByTestId('metric-max_drawdown')).toHaveTextContent('-3');
    const form = await openDraft(user);
    expect(form.getByTestId('review-draft-judgement-fulfilled')).toHaveDisplayValue('未知');
    await user.click(form.getByRole('button', { name: '添加判断' }));
    const newCondition = '另一条未核对的虚构条件';
    await user.type(form.getByTestId('review-draft-judgement-condition-2'), newCondition);
    expect(form.getByTestId('review-draft-judgement-fulfilled-2')).toHaveDisplayValue('未知');
    expect(screen.getByTestId('review-detail')).not.toHaveTextContent(/按收益|根据收益|自动判定/);
    await user.click(form.getByTestId('review-version-submit'));

    await waitFor(() => expect(revisions).toEqual([expect.objectContaining({ judgement: [
      annotation, { condition_text: newCondition, fulfilled: null, note: null },
    ] })]));
    expect(revisions[0]).not.toHaveProperty('outcome_metrics');
    expect(await within(screen.getByTestId('review-judgement')).findByText(newCondition)).toBeVisible();
    expect(screen.getByTestId('review-judgement')).toHaveTextContent(`${newCondition} · 未知`);
  });

  it('M1206-RV-02 r2 移除唯一一条纯空白判断后可提交空数组', async () => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1, [{ condition_text: '   ', fulfilled: null, note: null }]));
    renderAt(DETAIL_PATH);
    const form = await openDraft(user);
    const submit = form.getByTestId('review-version-submit');
    expect(form.getByTestId('review-draft-judgement-condition')).toHaveValue('   ');
    expect(submit).toBeDisabled();

    await user.click(form.getByRole('button', { name: '移除第 1 条判断' }));
    expect(submit).toBeEnabled();
    await user.click(submit);

    await waitFor(() => expect(revisions).toEqual([expect.objectContaining({ base_version_no: 1, judgement: [] })]));
  });

  it('M1206-RV-02 r2 仅修改判断状态时逐字段保留原文和未编辑的纯空白条目', async () => {
    const user = userEvent.setup();
    const first = { condition_text: '  带空白的条件  ', fulfilled: true, note: '  原备注  ' };
    const whitespace = { condition_text: '   ', fulfilled: null, note: '  ' };
    const { revisions } = mockReviews(version(1, [first, whitespace]));
    renderAt(DETAIL_PATH);
    const form = await openDraft(user);
    expect(form.getByTestId('review-draft-judgement-condition-2')).toHaveValue(whitespace.condition_text);

    await user.selectOptions(form.getByTestId('review-draft-judgement-fulfilled'), '未满足');
    await user.click(form.getByTestId('review-version-submit'));

    await waitFor(() => expect(revisions).toEqual([expect.objectContaining({
      base_version_no: 1, judgement: [{ ...first, fulfilled: false }, whitespace],
    })]));
  });

  it('M1206-RV-02 r2 修订保留输入空白，未填写条件的新增占位行不提交', async () => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1, [v1Judgement]));
    renderAt(DETAIL_PATH);
    const form = await openDraft(user);
    const submit = form.getByTestId('review-version-submit');
    await user.click(form.getByRole('button', { name: '添加判断' }));
    await user.type(form.getByTestId('review-draft-judgement-note-2'), '占位行备注');
    expect(form.getByTestId('review-draft-judgement-condition-2')).toHaveValue('');
    expect(submit).toBeDisabled();

    const annotation = { ...v1Judgement, condition_text: '  修订条件  ', note: '  修订备注  ' };
    const condition = form.getByTestId('review-draft-judgement-condition');
    const note = form.getByTestId('review-draft-judgement-note');
    await user.clear(condition);
    await user.type(condition, annotation.condition_text);
    await user.clear(note);
    await user.type(note, annotation.note);
    await user.click(submit);

    await waitFor(() => expect(revisions).toEqual([expect.objectContaining({
      base_version_no: 1, judgement: [annotation],
    })]));
  });

  it('M1206-RV-02 r2 改底时保留移除纯空白判断的草稿并展示并发版原文', async () => {
    const user = userEvent.setup();
    const base = { condition_text: '   ', fulfilled: null, note: '  并发备注  ' };
    const latest = { ...base, condition_text: '    ' };
    const latestText = `${latest.condition_text} · 未知 · ${latest.note}`;
    const { revisions } = mockReviews(version(1, [base]), version(2, [latest]));
    renderAt(DETAIL_PATH);
    const form = await openDraft(user);
    const submit = form.getByTestId('review-version-submit');
    await user.click(form.getByRole('button', { name: '移除第 1 条判断' }));
    await user.type(form.getByLabelText('复盘笔记'), '核对并发判断');
    await user.click(submit);

    expect(await form.findByTestId('review-version-save-error')).toHaveTextContent('当前已是第 2 版');
    const conflict = await form.findByTestId('review-version-conflict-latest');
    expect(conflict.textContent).toContain(latestText);
    expect(form.queryByTestId('review-draft-judgement-condition')).not.toBeInTheDocument();
    expect(submit).toBeDisabled();
    await user.click(submit);
    expect(revisions).toEqual([expect.objectContaining({ base_version_no: 1, judgement: [] })]);

    await user.click(form.getByRole('button', { name: '改以第 2 版为底' }));
    const rebaseNote = form.getByTestId('review-version-rebase-note');
    expect(rebaseNote).toHaveTextContent('请核对第 2 版的判断后再提交');
    expect(rebaseNote.textContent).toContain(latestText);
    expect(form.queryByTestId('review-draft-judgement-condition')).not.toBeInTheDocument();
    await user.click(form.getByRole('checkbox', { name: '提交将清空第 2 版已有的 1 条判断，我已核对并确认' }));
    expect(submit).toBeEnabled();
    await user.click(submit);

    await waitFor(() => expect(revisions).toEqual([
      expect.objectContaining({ base_version_no: 1, judgement: [] }),
      expect.objectContaining({ base_version_no: 2, judgement: [] }),
    ]));
  });
});
