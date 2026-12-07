import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { delay, http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import type { ReviewCreate, ReviewDetail, ReviewVersionCreate } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { errorBody } from '../../mocks/handlerUtils';
import { server } from '../../mocks/server';
import { ReviewDetailPage } from './ReviewDetailPage';
import { ReviewsPage } from './ReviewsPage';

const id = 'fictional-review-independent-858';
const listPath = '/reviews';
const detailPath = `/reviews/${id}`;
const subject = { security_code: '999993.SH', plan_id: null, period_start: '2026-12-01', period_end: '2026-12-06' };
const utc = '2026-12-06T17:05:00Z';

function detail(no: number, lessons: string | null, createdAt: string): ReviewDetail {
  const status = { data_status: 'partial' as const, gaps: [], data_as_of: null, created_at: createdAt };
  const stat = { value: null, n: 0, window: '2026-12-01/2026-12-06', small_sample: true };
  return {
    ...subject, ...status, id, name: '虚构证券', current_version_no: no, timeline: [], evidence: [],
    current_version: {
      ...status, id: `${id}-v${no}`, version_no: no, lessons, tags: [], snapshot_id: null, trade_ids: [], plan_version_ids: [],
      attribution: { judgement: [], market: [], execution: [] },
      outcome_metrics: { holding_return: stat, benchmark_return: stat, excess_return: stat, max_drawdown: stat },
    },
  };
}

type Post = { key: string | null; body: ReviewCreate & Partial<Pick<ReviewVersionCreate, 'base_version_no'>> };
type Failure = 400 | 409 | 422 | 503 | 'network';

function recordPosts({ failure, firstResponse }: {
  failure?: Failure; firstResponse?: Promise<void>;
} = {}) {
  const posts: Post[] = [];
  let review = detail(1, null, utc);
  const page = (items: unknown[]) => HttpResponse.json({ items, next_cursor: null });
  const receive = async ({ request }: { request: Request }) => {
    const body = await request.json() as Post['body'];
    posts.push({ key: request.headers.get('Idempotency-Key'), body });
    const first = posts.length === 1;
    await delay(50);
    if (first) {
      await firstResponse;
      if (failure === 'network') return HttpResponse.error();
      if (failure === 409) {
        review = detail(2, '他端笔记', utc);
        review.current_version?.attribution.judgement.push({
          condition_text: '虚构他端新增判断', fulfilled: true, note: null,
        });
        return HttpResponse.json(errorBody('VERSION_CONFLICT', '版本已变化', { current_version_no: 2 }), { status: 409 });
      }
      if (failure) {
        return HttpResponse.json(errorBody(failure === 503 ? 'UPSTREAM_ERROR' : 'VALIDATION_ERROR', '虚构请求失败'), { status: failure });
      }
    }
    review = detail((body.base_version_no ?? 0) + 1, body.lessons, utc);
    return HttpResponse.json(review, { status: 201 });
  };
  server.use(
    http.get('/api/v1/accounts', () => page([])),
    http.get('/api/v1/reviews', () => page([])),
    http.get(`/api/v1${detailPath}`, () => HttpResponse.json(review)),
    http.get(`/api/v1${detailPath}/versions`, () => page([review.current_version])),
    http.post('/api/v1/reviews', receive),
    http.post(`/api/v1${detailPath}/versions`, receive),
  );
  return posts;
}

function holdResponse() {
  let release!: () => void;
  const firstResponse = new Promise<void>((resolve) => { release = resolve; });
  return { firstResponse, release };
}

function renderPage(path = listPath) {
  const client = makeQueryClient(true);
  const router = createMemoryRouter([
    { path: listPath, Component: ReviewsPage },
    { path: '/reviews/:id', Component: ReviewDetailPage },
  ], { initialEntries: [path] });
  render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
}

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label, { exact: true }), { target: { value } });
}

async function openCreate() {
  const open = await screen.findByTestId('new-review');
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  change('证券代码', subject.security_code);
  change('起始日期', subject.period_start);
  change('结束日期', subject.period_end);
  return screen.getByTestId('submit-review');
}

async function openDraft(lessons = '本地笔记') {
  const open = await screen.findByTestId('review-edit-version');
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  change('复盘笔记', lessons);
  return screen.getByTestId('review-version-submit');
}

const saved = (no: number) => screen.findByText(`第 ${no} 版笔记`);

describe.each([
  { mode: '新建', path: listPath, open: openCreate, formId: 'review-create-form', next: 1 },
  { mode: '修订', path: detailPath, open: openDraft, formId: 'review-version-draft', next: 2 },
])('$mode', ({ path, open, formId, next }) => {
  it.each([2, 3])('同一批事件中点击 %i 次再触发 submit 只发送一次', async (count) => {
    const { firstResponse, release } = holdResponse();
    const posts = recordPosts({ firstResponse });
    renderPage(path);
    const submit = await open();
    const form = screen.getByTestId(formId);
    expect(submit).toBeEnabled();
    try {
      act(() => {
        for (let click = 0; click < count; click++) fireEvent.click(submit);
        fireEvent.submit(form);
      });
      await waitFor(() => expect(posts.length).toBeGreaterThan(0));
      change('复盘笔记', '飞行中修改的虚构正文');
      await act(async () => { fireEvent.submit(form); });
    } finally {
      release();
    }
    await saved(next);
    expect(posts).toHaveLength(1);
    expect(posts[0].key).toBeTruthy();
    expect(posts[0].body.lessons).not.toBe('飞行中修改的虚构正文');
  });
});

it.each([400, 422, 503, 'network'] as const)('修订收到 %s 后重新提交，按失败类别处理幂等键', async (failure) => {
  const posts = recordPosts({ failure });
  renderPage(detailPath);
  const submit = await openDraft();
  const form = screen.getByTestId('review-version-draft');
  fireEvent.click(submit);
  await within(form).findByRole('alert');
  const correctBody = failure === 400 || failure === 422;
  if (correctBody) change('复盘笔记', '修正后的虚构正文');
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
  await saved(2);
  expect(posts).toHaveLength(2);
  const [initial, retry] = posts;
  expect(initial.key).toBeTruthy();
  expect(retry.key).toBeTruthy();
  expect(retry.body).toEqual(correctBody ? { ...initial.body, lessons: '修正后的虚构正文' } : initial.body);
  expect(retry.key === initial.key).toBe(!correctBody);
});

it('改底后空条件的 1000 码点备注在确认清空后仍可提交', async () => {
  const posts = recordPosts({ failure: 409 });
  const user = userEvent.setup();
  renderPage(detailPath);
  const submit = await openDraft();
  const form = within(screen.getByTestId('review-version-draft'));
  change('备注', '虚构草稿');
  await user.click(submit);
  await user.click(await form.findByRole('button', { name: '改以第 2 版为底' }));
  const confirm = form.getByRole('checkbox', { name: '提交将清空第 2 版已有的 1 条判断，我已核对并确认' });
  const exact = '😀'.repeat(999) + ' ';
  change('备注', exact + ' ');
  await user.click(confirm);
  expect(form.getByText('备注最多 1000 个字符。')).toBeVisible();
  expect(submit).toBeDisabled();
  expect(posts).toHaveLength(1);

  change('备注', exact);
  expect(form.getByLabelText('备注')).toHaveValue(exact);
  expect(form.getByLabelText('判断文字')).toHaveValue('');
  expect(form.queryByText('备注最多 1000 个字符。')).not.toBeInTheDocument();
  if (!confirm.matches(':checked')) await user.click(confirm);
  expect(submit).toBeEnabled();
  await user.click(submit);
  await saved(3);
  expect(posts).toHaveLength(2);
  expect(posts[1].body).toMatchObject({ base_version_no: 2, judgement: [] });
});

it('新建保存后详情逐字显示提交的笔记', async () => {
  const posts = recordPosts();
  renderPage();
  const submit = await openCreate();
  change('复盘笔记', '虚构复盘笔记');
  fireEvent.click(submit);
  await saved(1);
  expect(posts).toHaveLength(1);
  expect(posts[0].body.lessons).toBe('虚构复盘笔记');
  expect(within(screen.getByTestId('review-notes')).getByText('虚构复盘笔记', { exact: true })).toBeVisible();
});
