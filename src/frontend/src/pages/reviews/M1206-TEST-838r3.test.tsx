import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import type { ReviewCreate, ReviewDetail, ReviewJudgement, ReviewVersion, ReviewVersionCreate } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { routes } from '../../app/routes';
import { server } from '../../mocks/server';
import { preloadRoutes } from '../../test/preloadRoutes';

const reviewId = 'fictional-m1206-test-838r3';
const reviewPath = `/reviews/${reviewId}`;
const instant = '2026-12-06T08:00:00Z';
const subject = {
  plan_id: null, security_code: '999995.SH', period_start: '2026-11-01', period_end: '2026-11-20',
};
const entry: ReviewJudgement = { condition_text: '虚构判断', fulfilled: null, note: null };
const stat = { value: null, n: 0, window: '2026-11-01/2026-11-20', small_sample: true };

function makeVersion(versionNo: number, judgement: ReviewJudgement[], createdAt = instant): ReviewVersion {
  return {
    id: `${reviewId}-${versionNo}`, version_no: versionNo, plan_version_ids: [], trade_ids: [],
    excluded_trade_ids: [], snapshot_id: null, lessons: null, tags: [],
    attribution: { judgement, execution: [], market: [] },
    outcome_metrics: { holding_return: stat, benchmark_return: stat, excess_return: stat, max_drawdown: stat },
    created_at: createdAt, data_status: 'partial', data_as_of: null, gaps: [],
  };
}

function makeDetail(version: ReviewVersion): ReviewDetail {
  return {
    ...subject, id: reviewId, name: '虚构证券', current_version_no: version.version_no,
    current_version: version, created_at: instant, data_status: 'partial', data_as_of: null,
    gaps: [], evidence: [], timeline: [],
  };
}

function serveReviews(current?: ReviewVersion, history: ReviewVersion[] = [], pending?: Promise<void>) {
  const posts: Array<ReviewCreate | ReviewVersionCreate> = [];
  async function save(request: Request, versionNo: number) {
    const body = await request.json() as ReviewCreate;
    posts.push(body);
    await pending;
    current = {
      ...makeVersion(versionNo, body.judgement), lessons: body.lessons,
    };
    return HttpResponse.json(makeDetail(current), { status: 201 });
  }

  server.use(
    http.get('/api/v1/accounts', () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get('/api/v1/reviews', () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(`/api/v1${reviewPath}`, () => current
      ? HttpResponse.json(makeDetail(current))
      : HttpResponse.json(null, { status: 404 })),
    http.get(`/api/v1${reviewPath}/versions`, () => HttpResponse.json({ items: history, next_cursor: null })),
    http.post('/api/v1/reviews', ({ request }) => save(request, 1)),
    http.post(`/api/v1${reviewPath}/versions`, ({ request }) => save(request, (current?.version_no ?? 0) + 1)),
  );
  return posts;
}

function renderReview(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
}

type User = ReturnType<typeof userEvent.setup>;

function input(element: HTMLElement, value: string) {
  fireEvent.change(element, { target: { value } });
}

async function openCreate(user: User) {
  await screen.findByText('暂无复盘记录');
  await user.click(screen.getByTestId('new-review'));
  const form = within(screen.getByTestId('review-create-form'));
  input(form.getByLabelText('证券代码'), subject.security_code);
  input(form.getByLabelText('起始日期'), subject.period_start);
  input(form.getByLabelText('结束日期'), subject.period_end);
  return form;
}

async function openRevision(user: User) {
  const edit = await screen.findByTestId('review-edit-version');
  await waitFor(() => expect(edit).toBeEnabled());
  await user.click(edit);
  return within(screen.getByTestId('review-version-draft'));
}

beforeAll(() => preloadRoutes(routes), 30_000);

describe('M1206-TEST-838r3 独立补测', () => {
  it.each(['', ' \t　 '])('新建的空白条件 %j 提交空判断数组', async (condition) => {
    const user = userEvent.setup();
    const posts = serveReviews();
    renderReview('/reviews');
    const form = await openCreate(user);
    input(form.getByLabelText('判断文字'), condition);
    input(form.getByLabelText('备注'), ' \t ');
    await user.click(form.getByTestId('submit-review'));
    await screen.findByTestId('review-notes');
    expect(posts).toEqual([{ ...subject, plan_version_ids: [], trade_ids: [], lessons: null, tags: [], judgement: [] }]);
  });

  it('修订对合法 null 和纯空格原样往返，清除空占位并保留完整键', async () => {
    const user = userEvent.setup();
    const whitespace = { ...entry, condition_text: '　 ', note: '  ' };
    const posts = serveReviews(makeVersion(1, [entry, whitespace]));
    renderReview(reviewPath);
    const form = await openRevision(user);
    expect(form.getByTestId('review-draft-judgement-fulfilled')).toHaveDisplayValue('未知');
    expect(form.queryByRole('checkbox', { name: /确认替换/ })).not.toBeInTheDocument();
    await user.click(form.getByRole('button', { name: '添加判断' }));
    input(form.getByLabelText('复盘笔记'), '仅改虚构笔记');
    await user.click(form.getByTestId('review-version-submit'));
    await screen.findByText('第 2 版笔记');
    expect(posts).toEqual([{
      ...subject, base_version_no: 1, plan_version_ids: [], trade_ids: [],
      lessons: '仅改虚构笔记', tags: [], judgement: [entry, whitespace],
    }]);
  });

  it.each([false, true])('混合汉字、emoji 与组合字符按码点校验及双击去重（修订 %s）', async (revision) => {
    const user = userEvent.setup();
    let reply: () => void = () => {};
    const pending = new Promise<void>((resolve) => { reply = resolve; });
    const posts = serveReviews(revision ? makeVersion(1, [entry]) : undefined, [], pending);
    renderReview(revision ? reviewPath : '/reviews');
    const form = revision ? await openRevision(user) : await openCreate(user);
    const condition = form.getByLabelText('判断文字');
    const note = form.getByLabelText('备注');
    const button = form.getByTestId(revision ? 'review-version-submit' : 'submit-review');
    const cluster = '汉😀e\u0301';
    const exactCondition = cluster.repeat(125);
    const exactNote = cluster.repeat(250);

    try {
      input(condition, cluster.repeat(2_000));
      expect(form.getByText('判断文字最多 500 个字符。')).toBeVisible();
      expect(button).toBeDisabled();
      input(condition, exactCondition);
      input(note, `${exactNote}😀`);
      expect(form.getByText('备注最多 1000 个字符。')).toBeVisible();
      expect(button).toBeDisabled();
      expect(posts).toHaveLength(0);

      input(note, exactNote);
      expect(button).toBeEnabled();
      await user.dblClick(button);
      await waitFor(() => expect(posts).toHaveLength(1));
      expect(posts).toEqual([{
        ...subject, ...(revision ? { base_version_no: 1 } : {}), plan_version_ids: [], trade_ids: [],
        lessons: null, tags: [], judgement: [{ ...entry, condition_text: exactCondition, note: exactNote }],
      }]);
    } finally {
      reply();
    }
    await screen.findByText(revision ? '第 2 版笔记' : '第 1 版笔记');
    expect(posts).toHaveLength(1);
  });

  it('保留接口返回的版本倒序，UTC 与北京时间偏移表示同一时刻', async () => {
    const current = makeVersion(3, []);
    serveReviews(current, [current, makeVersion(2, [entry], '2026-12-06T16:00:00+08:00'), makeVersion(1, [])]);
    renderReview(reviewPath);
    await screen.findByTestId('review-version-2');
    const buttons = within(screen.getByTestId('review-versions')).getAllByRole('button', { name: /^第 \d+ 版 · / });
    expect(buttons.map((button) => button.textContent)).toEqual([
      '第 3 版 · 2026-12-06 16:00', '第 2 版 · 2026-12-06 16:00', '第 1 版 · 2026-12-06 16:00',
    ]);
    const user = userEvent.setup();
    await user.click(buttons[1]);
    expect(screen.getByTestId('review-notes')).toHaveTextContent('版本创建于 2026-12-06 16:00');
    await user.click(buttons[2]);
    expect(screen.getByTestId('review-notes')).toHaveTextContent('版本创建于 2026-12-06 16:00');
    expect(screen.getByTestId('review-judgement')).toHaveTextContent('暂无判断标注');
  });

  it('单个 null 条目保留未知占位，与合法的空状态判断同时显示', async () => {
    const current = makeVersion(1, [entry]);
    current.attribution.judgement.unshift(null as unknown as ReviewJudgement);
    serveReviews(current);
    renderReview(reviewPath);
    const judgement = within(await screen.findByTestId('review-judgement'));
    expect(judgement.getByText('未知', { selector: 'b', exact: true })).toBeVisible();
    expect(judgement.getByText(entry.condition_text, { selector: 'b', exact: true })).toBeVisible();
    const form = await openRevision(userEvent.setup());
    expect(form.getByRole('checkbox', { name: /确认替换/ })).not.toBeChecked();
    expect(form.getByTestId('review-draft-judgement-condition')).toHaveValue('');
    expect(form.getByTestId('review-draft-judgement-condition-2')).toHaveValue(entry.condition_text);
  });
});
