import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { delay, http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { useCreateReview } from '../../api/reviewQueries';
import type { ReviewCreate, ReviewDetail, ReviewVersionCreate } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { errorBody } from '../../mocks/handlerUtils';
import { server } from '../../mocks/server';
import { ReviewDetailPage } from './ReviewDetailPage';
import { ReviewsPage } from './ReviewsPage';

const id = 'fictional-review-b3';
const listPath = '/reviews';
const detailPath = `/reviews/${id}`;
const subject = { security_code: '999991.SH', plan_id: null, period_start: '2026-12-01', period_end: '2026-12-06' };
const initialBody: ReviewCreate = { ...subject, plan_version_ids: [], trade_ids: [], lessons: null, tags: [], judgement: [] };
const utc = '2026-12-06T17:05:00Z';
const shanghai = '2026-12-07T01:05:00+08:00';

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

function recordPosts({ failure, firstResponse, createdAt = utc }: {
  failure?: Failure; firstResponse?: Promise<void>; createdAt?: string;
} = {}) {
  const posts: Post[] = [];
  let review = detail(1, null, createdAt);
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
        review = detail(2, '他端笔记', createdAt);
        return HttpResponse.json(errorBody('VERSION_CONFLICT', '版本已变化', { current_version_no: 2 }), { status: 409 });
      }
      if (failure) {
        return HttpResponse.json(errorBody(failure === 503 ? 'UPSTREAM_ERROR' : 'VALIDATION_ERROR', '虚构请求失败'), { status: failure });
      }
    }
    review = detail((body.base_version_no ?? 0) + 1, body.lessons, createdAt);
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

function expectPosts(posts: Post[], count: number, uniqueKeys = count) {
  expect(posts).toHaveLength(count);
  for (const post of posts) expect(post.key).toEqual(expect.stringMatching(/\S/));
  expect(new Set(posts.map(({ key }) => key)).size).toBe(uniqueKeys);
}

function renderPage(path = listPath) {
  const client = makeQueryClient(true);
  const router = createMemoryRouter([
    { path: listPath, Component: ReviewsPage },
    { path: '/reviews/:id', Component: ReviewDetailPage },
    { path: '/away', element: <p>已离开复盘</p> },
  ], { initialEntries: [path] });
  render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
  return { client, router };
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

function clicks(button: HTMLElement, count: number) {
  act(() => {
    for (let i = 0; i < count; i++) fireEvent.click(button);
  });
}

const saved = (no: number) => screen.findByText(`第 ${no} 版笔记`);

describe.each([
  { mode: '新建', path: listPath, open: openCreate, next: 1 },
  { mode: '修订', path: detailPath, open: openDraft, next: 2 },
])('$mode', ({ path, open, next }) => {
  it.each([2, 3])('同一 act 内连点 %i 次只发一个 POST', async (count) => {
    const posts = recordPosts();
    renderPage(path);
    clicks(await open(), count);
    await saved(next);
    expectPosts(posts, 1);
  });

  it('userEvent.dblClick 只发一个 POST', async () => {
    const posts = recordPosts();
    const user = userEvent.setup();
    renderPage(path);
    await user.dblClick(await open());
    await saved(next);
    expectPosts(posts, 1);
  });

  it('成功后可以提交新内容', async () => {
    const posts = recordPosts();
    const { router } = renderPage(path);
    fireEvent.click(await open());
    await saved(next);
    if (path === listPath) {
      expect(router.state.location.pathname).toBe(detailPath);
      await act(() => router.navigate(listPath));
    } else {
      expect(screen.queryByTestId('review-version-draft')).toBeNull();
    }
    const submit = await open();
    change('复盘笔记', '又一篇虚构笔记');
    fireEvent.click(submit);
    await saved(path === listPath ? 1 : next + 1);
    expectPosts(posts, 2);
    expect(posts[1].body.lessons).toBe('又一篇虚构笔记');
  });
});

it.each([400, 422, 503, 'network'] as const)('%s 后单击可重试，保留原有换键规则', async (failure) => {
  const posts = recordPosts({ failure });
  renderPage();
  const submit = await openCreate();
  fireEvent.click(submit);
  await within(screen.getByTestId('review-create-form')).findByRole('alert');
  const corrected = failure === 400 || failure === 422;
  if (corrected) change('复盘笔记', '修正后的笔记');
  fireEvent.click(submit);
  await saved(1);
  expectPosts(posts, 2, corrected ? 2 : 1);
  expect(posts[1].body).toEqual(corrected ? { ...posts[0].body, lessons: '修正后的笔记' } : posts[0].body);
});

it.each([1, 2])('409 VERSION_CONFLICT 改底后连点 %i 次只新增一个 POST', async (count) => {
  const posts = recordPosts({ failure: 409 });
  renderPage(detailPath);
  const submit = await openDraft();
  fireEvent.click(submit);
  const rebase = await screen.findByRole('button', { name: '改以第 2 版为底' });
  await waitFor(() => expect(rebase).toBeEnabled());
  fireEvent.click(rebase);
  clicks(submit, count);
  await saved(3);
  expectPosts(posts, 2);
  expect(posts.map(({ body }) => body.base_version_no)).toEqual([1, 2]);
});

it('慢响应期间改标签并强制提交，结束后才发送新 body', async () => {
  const { release, firstResponse } = holdResponse();
  const posts = recordPosts({ failure: 503, firstResponse });
  renderPage();
  const submit = await openCreate();
  const form = screen.getByTestId('review-create-form');
  fireEvent.click(submit);
  try {
    await waitFor(() => expectPosts(posts, 1));
    change('标签', '修正标签');
    fireEvent.submit(form);
  } finally {
    release();
  }
  await within(form).findByRole('alert');
  expectPosts(posts, 1);
  fireEvent.click(submit);
  await saved(1);
  expectPosts(posts, 2);
  expect(posts.map(({ body }) => body.tags)).toEqual([[], ['修正标签']]);
});

it('飞行中离开路由又回来，新实例可在旧请求结束前提交', async () => {
  const { release, firstResponse } = holdResponse();
  const posts = recordPosts({ firstResponse });
  const { router, client } = renderPage();
  try {
    fireEvent.click(await openCreate());
    await waitFor(() => expectPosts(posts, 1));
    await act(() => router.navigate('/away'));
    await screen.findByText('已离开复盘');
    await act(() => router.navigate(listPath));
    fireEvent.click(await openCreate());
    await saved(1);
    expectPosts(posts, 2);
  } finally {
    release();
    await waitFor(() => expect(client.isMutating()).toBe(0));
  }
});

it('取消新建 reset 后重开可提交', async () => {
  const posts = recordPosts({ failure: 400 });
  renderPage();
  fireEvent.click(await openCreate());
  await within(screen.getByTestId('review-create-form')).findByRole('alert');
  fireEvent.click(screen.getByRole('button', { name: '取消新建' }));
  expect(screen.queryByTestId('review-create-form')).toBeNull();
  fireEvent.click(await openCreate());
  await saved(1);
  expectPosts(posts, 2);
  expect(posts[0].body).toEqual(posts[1].body);
});

it('输入框连按两次 Enter 只提交一次', async () => {
  const posts = recordPosts();
  const user = userEvent.setup();
  renderPage();
  await openCreate();
  await user.click(screen.getByLabelText('标签', { exact: true }));
  await user.keyboard('{Enter}{Enter}');
  await saved(1);
  expectPosts(posts, 1);
});

it.each([{ zone: 'Z', createdAt: utc }, { zone: '+08:00', createdAt: shanghai }])(
  '区间日期原样提交，$zone 版本时间显示北京时间', async ({ createdAt }) => {
    const posts = recordPosts({ createdAt });
    renderPage();
    fireEvent.click(await openCreate());
    await saved(1);
    expectPosts(posts, 1);
    expect(posts[0].body).toMatchObject({ period_start: '2026-12-01', period_end: '2026-12-06' });
    expect(screen.getByTestId('review-version-1')).toHaveTextContent('第 1 版 · 2026-12-07 01:05');
  },
);

it.each([
  { name: '日期无序', label: '结束日期', invalid: '2026-11-30', valid: subject.period_end, error: '起止日期必须有序。' },
  { name: '计划与证券都空', label: '证券代码', invalid: '', valid: subject.security_code, error: '计划或证券至少填写一项。' },
  { name: 'judgement 超限', label: '判断文字', invalid: '字'.repeat(501), valid: '条件', error: '判断文字最多 500 个字符。' },
])('$name 时双击零 POST，修正后能提交', async ({ label, invalid, valid, error }) => {
  const posts = recordPosts();
  renderPage();
  const submit = await openCreate();
  change(label, invalid);
  clicks(submit, 2);
  // 超限会禁用按钮，同时检查程序化 submit 也不能越过校验。
  if (submit.matches(':disabled')) fireEvent.submit(screen.getByTestId('review-create-form'));
  expect(await screen.findByText(error)).toBeVisible();
  expectPosts(posts, 0);
  change(label, valid);
  fireEvent.click(submit);
  await saved(1);
  expectPosts(posts, 1);
});

it('飞行中不同 body 与 reset 均不插队，mutateAsync 共享 Promise，settled 后可换键', async () => {
  const { release, firstResponse } = holdResponse();
  const posts = recordPosts({ failure: 'network', firstResponse });
  const client = makeQueryClient(true);
  const { result } = renderHook(useCreateReview, {
    wrapper: ({ children }) => <AppProviders client={client}>{children}</AppProviders>,
  });
  const changed = { ...initialBody, security_code: '999995.SH' };
  const discarded = vi.fn();
  const duplicateOptions = { onSuccess: discarded, onError: discarded, onSettled: discarded };
  const first = result.current.mutateAsync(initialBody);
  try {
    await waitFor(() => expectPosts(posts, 1));
    act(() => result.current.reset());
    await waitFor(() => expect(result.current.isIdle).toBe(true));
    act(() => result.current.mutate(changed, duplicateOptions));
    const duplicate = result.current.mutateAsync(changed, duplicateOptions);
    await act(async () => {
      release();
      await Promise.allSettled([first, duplicate]);
    });
    expectPosts(posts, 1);
    expect(duplicate).toBe(first);
    expect(discarded).not.toHaveBeenCalled();
    await act(async () => { await result.current.mutateAsync(changed); });
    expectPosts(posts, 2);
    expect(posts.map(({ body }) => body.security_code)).toEqual([initialBody.security_code, changed.security_code]);
  } finally {
    release();
    await expect(first).rejects.toMatchObject({ code: 'NETWORK_ERROR' });
  }
});
