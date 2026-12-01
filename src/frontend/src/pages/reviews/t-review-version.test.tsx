import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { http, HttpResponse } from 'msw';
import { reviewKeys } from '../../api/reviewQueries';
import type { ReviewCreate, ReviewDetail, ReviewVersionCreate } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { routes } from '../../app/routes';
import { server } from '../../mocks/server';
import { MOCK_CSRF } from '../../mocks/session';
import { preloadRoutes } from '../../test/preloadRoutes';

const API = '/api/v1';
const examplePath = '/reviews/review-example-1';
const exampleLessons = '先记录执行条件，再复核结果。';
const renderAt = (path: string, client = makeQueryClient(true)) => {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
  return router;
};
const post = (path: string, body: Partial<ReviewVersionCreate>) => fetch(`${API}${path}`, {
  method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': MOCK_CSRF }, body: JSON.stringify(body),
});
const openDraft = async (user: ReturnType<typeof userEvent.setup>) => user.click(await screen.findByTestId('review-edit-version'));

// 仅供 MSW 测试使用的虚构关联与标注。
const original: ReviewCreate = {
  plan_id: 'plan-fictional', security_code: null, period_start: '2026-10-01', period_end: '2026-11-01',
  plan_version_ids: ['plan-version-fictional-1', 'plan-version-fictional-2'],
  trade_ids: ['trade-fictional-1', 'trade-fictional-2'],
  judgement: [{ condition_text: '遵守演示条件', fulfilled: null, note: '待复核' }],
  lessons: '初版笔记', tags: ['初版标签'],
};
const createReview = async (body = original) => {
  const response = await post('/reviews', body);
  expect(response.status).toBe(201);
  return await response.json() as ReviewDetail;
};

beforeAll(() => preloadRoutes(routes), 30_000);

describe('复盘笔记和标签修订', () => {
  it('预填当前版，规范化后没有改动时禁止提交', async () => {
    const user = userEvent.setup();
    renderAt(examplePath);
    await openDraft(user);
    expect(screen.getByTestId('review-version-draft-base')).toHaveTextContent(/^将以当前第 1 版为底修订$/);
    expect(screen.getByLabelText('复盘笔记')).toHaveValue(exampleLessons);
    expect(screen.getByLabelText('复盘笔记')).toHaveAttribute('maxlength', '5000');
    const tags = screen.getByLabelText('标签');
    expect(tags).toHaveValue('执行纪律');
    expect(tags).toHaveAttribute('placeholder', '用逗号分隔');
    expect(screen.getByTestId('review-version-submit')).toBeDisabled();
    await user.clear(tags);
    await user.type(tags, ' 执行纪律，执行纪律、 , ');
    expect(screen.getByTestId('review-version-submit')).toBeDisabled();
  });

  it('查看历史版时以当前版起草，完整提交并保留历史内容', async () => {
    const user = userEvent.setup();
    const { id } = await createReview();
    const path = `/reviews/${id}`;
    const current: ReviewCreate = {
      ...original,
      plan_version_ids: ['plan-version-fictional-3', 'plan-version-fictional-2'],
      trade_ids: ['trade-fictional-3', 'trade-fictional-2'],
      judgement: [{ condition_text: '遵守更新后的演示条件', fulfilled: false, note: '已复核' }],
      lessons: '当前版笔记',
      tags: ['当前标签'],
    };
    expect((await post(`${path}/versions`, { ...current, base_version_no: 1 })).status).toBe(201);
    const requests: ReviewVersionCreate[] = [];
    server.use(http.post(`${API}${path}/versions`, async ({ request }) => {
      requests.push(await request.clone().json() as ReviewVersionCreate);
    }));
    const router = renderAt(`${path}?version=1`);
    await screen.findByText('初版笔记');
    await openDraft(user);
    expect(screen.getByTestId('review-version-draft-base')).toHaveTextContent('将以当前第 2 版为底修订（你正在看第 1 版，历史版不会被修改）');
    const lessons = screen.getByLabelText('复盘笔记');
    const tags = screen.getByLabelText('标签');
    expect(lessons).toHaveValue(current.lessons);
    expect(tags).toHaveValue('当前标签');
    await user.clear(lessons);
    await user.type(lessons, ' 新版笔记{Enter}保留  空格 ');
    await user.clear(tags);
    await user.type(tags, ' 执行，复核、执行, , 纪律，复核 ');
    await user.click(screen.getByTestId('review-version-submit'));

    await screen.findByText('第 3 版笔记');
    expect(router.state.location.search).toBe('?version=3');
    expect(requests).toEqual([{
      ...current, base_version_no: 2, lessons: ' 新版笔记\n保留  空格 ', tags: ['执行', '复核', '纪律'],
    }]);
    expect(screen.queryByTestId('review-version-draft')).toBeNull();
    expect(screen.getByTestId('review-notes')).toHaveTextContent('新版笔记');
    await user.click(screen.getByTestId('review-version-2'));
    expect(screen.getByTestId('review-notes')).toHaveTextContent('当前版笔记');
    expect(screen.getByTestId('review-notes')).toHaveTextContent('当前标签');
    await user.click(screen.getByTestId('review-version-1'));
    expect(screen.getByTestId('review-notes')).toHaveTextContent('初版笔记');
  });

  it('取消丢弃输入且不发请求，重开时恢复当前版内容', async () => {
    const user = userEvent.setup();
    const save = vi.fn(() => HttpResponse.json(null, { status: 500 }));
    server.use(http.post(`${API}${examplePath}/versions`, save));
    renderAt(examplePath);
    await openDraft(user);
    await user.type(screen.getByLabelText('复盘笔记'), '待取消');
    await user.type(screen.getByLabelText('标签'), ', 待取消');
    await user.click(screen.getByTestId('review-version-cancel'));
    expect(screen.queryByTestId('review-version-draft')).toBeNull();
    expect(save).not.toHaveBeenCalled();
    await openDraft(user);
    expect(screen.getByLabelText('复盘笔记')).toHaveValue(exampleLessons);
    expect(screen.getByLabelText('标签')).toHaveValue('执行纪律');
    expect(screen.getByTestId('review-version-submit')).toBeDisabled();
  });

  it.each([
    { status: 409, code: 'VERSION_CONFLICT', details: { current_version_no: 4 }, message: '保存失败：当前已是第 4 版。你的草稿已保留，可改以第 4 版为底后再提交。' },
    { status: 400, code: 'VALIDATION_ERROR', details: {}, message: '保存新版本失败' },
  ])('保存返回 $status 时保留草稿输入', async ({ status, code, details, message }) => {
    const user = userEvent.setup();
    server.use(http.post(`${API}${examplePath}/versions`, () => HttpResponse.json({
      error: { code, details, message: '示例错误', request_id: 'mock-version-error' },
    }, { status })));
    const router = renderAt(examplePath);
    await openDraft(user);
    await user.type(screen.getByLabelText('复盘笔记'), '保留此修改');
    await user.type(screen.getByLabelText('标签'), '、 新标签');
    expect(screen.getByTestId('review-version-submit')).toBeEnabled();
    await user.click(screen.getByTestId('review-version-submit'));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(screen.getByTestId('review-version-draft')).toBeInTheDocument();
    expect(screen.getByLabelText('复盘笔记')).toHaveValue(`${exampleLessons}保留此修改`);
    expect(screen.getByLabelText('标签')).toHaveValue('执行纪律、 新标签');
    expect(router.state.location.search).toBe('');
  });

  it('409 后自动重取详情和版本列表，保留草稿并用新版关联提交', async () => {
    const user = userEvent.setup();
    const { id } = await createReview();
    const path = `/reviews/${id}`;
    const router = renderAt(path);
    await openDraft(user);
    await screen.findByTestId('review-version-1');
    const lessons = screen.getByLabelText('复盘笔记');
    const tags = screen.getByLabelText('标签');
    const draftLessons = ' 用户草稿\n保留  空格 ';
    const draftTags = ' 执行，复核、执行 ';
    await user.clear(lessons);
    await user.type(lessons, ' 用户草稿{Enter}保留  空格 ');
    await user.clear(tags);
    await user.type(tags, draftTags);

    const current: ReviewCreate = {
      ...original,
      plan_version_ids: ['plan-version-fictional-3'],
      trade_ids: ['trade-fictional-3'],
      judgement: [{ condition_text: '遵守新版演示条件', fulfilled: true, note: '已核对' }],
      lessons: '并发更新的笔记',
      tags: ['并发更新的标签'],
    };
    expect((await post(`${path}/versions`, { ...current, base_version_no: 1 })).status).toBe(201);

    let releaseDetail = () => {};
    const detailReady = new Promise<void>((resolve) => { releaseDetail = resolve; });
    const requests: ReviewVersionCreate[] = [];
    server.use(
      http.get(`${API}${path}`, async () => { await detailReady; }, { once: true }),
      http.post(`${API}${path}/versions`, async ({ request }) => {
        requests.push(await request.clone().json() as ReviewVersionCreate);
      }),
    );
    const submit = screen.getByTestId('review-version-submit');
    expect(submit).toBeEnabled();
    await user.click(submit);

    try {
      expect(await screen.findByTestId('review-version-save-error')).toHaveTextContent('保存失败：当前已是第 2 版。你的草稿已保留，可改以第 2 版为底后再提交。');
      await screen.findByTestId('review-version-2');
      expect(screen.getByTestId('review-version-rebase')).toBeDisabled();
      expect(screen.getByTestId('review-version-rebase')).toHaveTextContent('正在获取第 2 版…');
      expect(submit).toBeDisabled();
      expect(lessons).toHaveValue(draftLessons);
      expect(tags).toHaveValue(draftTags);
    } finally {
      releaseDetail();
    }

    const rebase = screen.getByTestId('review-version-rebase');
    await waitFor(() => expect(rebase).toBeEnabled());
    expect(rebase).toHaveTextContent('改以第 2 版为底');
    expect(submit).toBeDisabled();
    await user.click(rebase);
    expect(screen.getByTestId('review-version-draft-base')).toHaveTextContent('将以当前第 2 版为底修订');
    expect(screen.queryByTestId('review-version-save-error')).toBeNull();
    expect(lessons).toHaveValue(draftLessons);
    expect(tags).toHaveValue(draftTags);
    expect(submit).toBeEnabled();
    await user.click(submit);

    await screen.findByText('第 3 版笔记');
    expect(router.state.location.search).toBe('?version=3');
    expect(requests.map(({ base_version_no }) => base_version_no)).toEqual([1, 2]);
    expect(requests[1]).toEqual({ ...current, base_version_no: 2, lessons: draftLessons, tags: ['执行', '复核'] });
  });

  it.each([
    {
      field: '复盘笔记', input: '我的笔记',
      latest: { lessons: original.lessons, tags: ['新版标签、复核', '观察'] },
      expected: { lessons: '我的笔记', tags: ['新版标签、复核', '观察'] },
      lessonHint: '保留你的草稿', tagHint: '将采用第 2 版',
    },
    {
      field: '标签', input: '我的标签，观察',
      latest: { lessons: '新版笔记', tags: original.tags },
      expected: { lessons: '新版笔记', tags: ['我的标签', '观察'] },
      lessonHint: '将采用第 2 版', tagHint: '保留你的草稿',
    },
  ])('409 后改底：只改 $field 时采用新版的另一字段', async ({ field, input, latest, expected, lessonHint, tagHint }) => {
    const user = userEvent.setup();
    const { id } = await createReview();
    const path = `/reviews/${id}`;
    const router = renderAt(`${path}?version=1`);
    await openDraft(user);
    const edited = screen.getByLabelText(field);
    await user.clear(edited);
    await user.type(edited, input);
    expect((await post(`${path}/versions`, { ...original, ...latest, base_version_no: 1 })).status).toBe(201);

    const requests: ReviewVersionCreate[] = [];
    server.use(http.post(`${API}${path}/versions`, async ({ request }) => {
      requests.push(await request.clone().json() as ReviewVersionCreate);
    }));
    await user.click(screen.getByTestId('review-version-submit'));
    const conflict = await screen.findByTestId('review-version-conflict-latest');
    expect(conflict).toHaveTextContent(`第 2 版笔记：${latest.lessons}（${lessonHint}）`);
    expect(conflict).toHaveTextContent(`第 2 版标签：${latest.tags.join('、')}（${tagHint}）`);
    expect(screen.getByTestId('review-notes')).toHaveTextContent('第 1 版笔记');

    await user.click(screen.getByTestId('review-version-rebase'));
    expect(router.state.location.search).toBe('?version=2');
    expect(screen.getByTestId('review-notes')).toHaveTextContent('第 2 版笔记');
    expect(screen.getByLabelText('复盘笔记')).toHaveValue(expected.lessons);
    expect(screen.getByLabelText('标签')).toHaveValue(field === '标签' ? input : latest.tags.join(', '));
    expect(screen.queryByTestId('review-version-rebase-note')).toBeNull();
    await user.click(screen.getByTestId('review-version-submit'));

    await screen.findByText('第 3 版笔记');
    expect(requests.map(({ base_version_no }) => base_version_no)).toEqual([1, 2]);
    expect(requests[1]).toEqual({ ...original, ...expected, base_version_no: 2 });
  });

  it('双方都改笔记时改底保留草稿，并展示冲突版本的笔记原文', async () => {
    const user = userEvent.setup();
    const { id } = await createReview();
    const path = `/reviews/${id}`;
    renderAt(path);
    await openDraft(user);
    const lessons = screen.getByLabelText('复盘笔记');
    await user.clear(lessons);
    await user.type(lessons, '我的笔记');

    const latestLessons = '对方的笔记\n保留  原文';
    expect((await post(`${path}/versions`, { ...original, lessons: latestLessons, tags: [], base_version_no: 1 })).status).toBe(201);
    await user.click(screen.getByTestId('review-version-submit'));
    const conflict = await screen.findByTestId('review-version-conflict-latest');
    expect(conflict).toHaveTextContent('第 2 版笔记：对方的笔记 保留 原文（你和第 2 版都改了，改底后保留你的草稿）');
    expect(conflict).toHaveTextContent('第 2 版标签：（无）（将采用第 2 版）');

    await user.click(screen.getByTestId('review-version-rebase'));
    expect(lessons).toHaveValue('我的笔记');
    const note = screen.getByTestId('review-version-rebase-note');
    expect(note).toHaveAttribute('role', 'note');
    expect(note.textContent).toBe(`笔记：你和第 2 版都改了，已保留你的草稿；第 2 版的笔记是「${latestLessons}」，提交将覆盖它，请核对。`);
    await user.type(lessons, '补充');
    expect(note).toBeVisible();
    await user.click(screen.getByTestId('review-version-cancel'));
    await openDraft(user);
    expect(screen.queryByTestId('review-version-rebase-note')).toBeNull();
  });

  it('只改笔记时原样提交含顿号的历史标签', async () => {
    const user = userEvent.setup();
    const { id } = await createReview({ ...original, tags: ['观察、复核'] });
    const path = `/reviews/${id}`;
    const requests: ReviewVersionCreate[] = [];
    server.use(http.post(`${API}${path}/versions`, async ({ request }) => {
      requests.push(await request.clone().json() as ReviewVersionCreate);
    }));
    renderAt(path);
    await openDraft(user);
    expect(screen.getByLabelText('标签')).toHaveValue('观察、复核');
    expect(screen.getByTestId('review-version-submit')).toBeDisabled();
    await user.type(screen.getByLabelText('复盘笔记'), '补充');
    await user.click(screen.getByTestId('review-version-submit'));

    await screen.findByText('第 2 版笔记');
    expect(requests).toEqual([{ ...original, base_version_no: 1, lessons: `${original.lessons}补充`, tags: ['观察、复核'] }]);
  });

  it('保存成功后详情和版本列表重取失败，仍显示 POST 返回的新笔记', async () => {
    const user = userEvent.setup();
    const { id } = await createReview();
    const path = `/reviews/${id}`;
    const router = renderAt(path);
    await openDraft(user);
    await screen.findByTestId('review-version-1');
    const fail = () => HttpResponse.json({ error: { code: 'TEST_ERROR', message: '虚构重取错误' } }, { status: 500 });
    const detailGet = vi.fn(fail);
    server.use(http.get(`${API}${path}`, detailGet), http.get(`${API}${path}/versions`, fail));
    const lessons = screen.getByLabelText('复盘笔记');
    await user.clear(lessons);
    await user.type(lessons, '保存成功的新笔记');
    await user.click(screen.getByTestId('review-version-submit'));

    await screen.findByText('第 2 版笔记');
    expect(detailGet).toHaveBeenCalled();
    expect(screen.getByTestId('review-notes')).toHaveTextContent('保存成功的新笔记');
    expect(screen.queryByTestId('review-version-draft')).toBeNull();
    expect(router.state.location.search).toBe('?version=2');
  });

  it('后台重取发现新版时可改底，草稿与新版内容相同时禁止提交', async () => {
    const user = userEvent.setup();
    const { id } = await createReview();
    const path = `/reviews/${id}`;
    const client = makeQueryClient(true);
    renderAt(path, client);
    await openDraft(user);
    await user.type(screen.getByLabelText('复盘笔记'), '补充');
    const lessons = `${original.lessons}补充`;
    expect((await post(`${path}/versions`, { ...original, base_version_no: 1, lessons })).status).toBe(201);
    await client.invalidateQueries({ queryKey: reviewKeys.one(id) });

    expect(await screen.findByTestId('review-version-save-error')).toHaveTextContent('保存失败：当前已是第 2 版。你的草稿已保留，可改以第 2 版为底后再提交。');
    const submit = screen.getByTestId('review-version-submit');
    expect(submit).toBeDisabled();
    await user.click(screen.getByTestId('review-version-rebase'));
    expect(screen.getByTestId('review-version-draft-base')).toHaveTextContent('将以当前第 2 版为底修订');
    expect(screen.getByLabelText('复盘笔记')).toHaveValue(lessons);
    expect(screen.queryByTestId('review-version-save-error')).toBeNull();
    expect(submit).toBeDisabled();
  });

  it('409 报的版号落后于重取结果时，按最新版改底', async () => {
    const user = userEvent.setup();
    const { id } = await createReview();
    const path = `/reviews/${id}`;
    renderAt(path);
    await openDraft(user);
    await user.type(screen.getByLabelText('复盘笔记'), '待改底');
    expect((await post(`${path}/versions`, { ...original, base_version_no: 1, lessons: '第 2 版笔记' })).status).toBe(201);
    expect((await post(`${path}/versions`, { ...original, base_version_no: 2, lessons: '第 3 版笔记' })).status).toBe(201);
    server.use(http.post(`${API}${path}/versions`, () => HttpResponse.json({
      error: { code: 'VERSION_CONFLICT', details: { current_version_no: 2 }, message: '示例冲突', request_id: 'mock-stale-conflict' },
    }, { status: 409 }), { once: true }));
    await user.click(screen.getByTestId('review-version-submit'));
    const rebase = await screen.findByTestId('review-version-rebase');
    await waitFor(() => expect(rebase).toBeEnabled());
    expect(rebase).toHaveTextContent('改以第 3 版为底');
    await user.click(rebase);
    expect(screen.getByTestId('review-version-draft-base')).toHaveTextContent('将以当前第 3 版为底修订');
    expect(screen.getByLabelText('复盘笔记')).toHaveValue(`${original.lessons}待改底`);
  });

  it('超过 50 个不同标签时提示并禁止提交，缩减到 50 个后可提交', async () => {
    const user = userEvent.setup();
    const save = vi.fn(() => HttpResponse.json(null, { status: 500 }));
    server.use(http.post(`${API}${examplePath}/versions`, save));
    renderAt(examplePath);
    await openDraft(user);
    const input = screen.getByLabelText('标签');
    const tags = Array.from({ length: 50 }, (_, i) => `标签${i + 1}`).join(',');
    await user.clear(input);
    await user.click(input);
    await user.paste(`${tags}、超出上限`);
    expect(screen.getByRole('alert')).toHaveTextContent('标签最多 50 个');
    expect(screen.getByTestId('review-version-submit')).toBeDisabled();
    await user.keyboard('{Enter}');
    expect(save).not.toHaveBeenCalled();
    await user.clear(input);
    await user.click(input);
    await user.paste(`${tags}、标签1`);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByTestId('review-version-submit')).toBeEnabled();
  });

  it('空白笔记和空标签保存为空，旧版仍保留原内容', async () => {
    const user = userEvent.setup();
    renderAt(examplePath);
    await openDraft(user);
    const lessons = screen.getByLabelText('复盘笔记');
    await user.clear(lessons);
    await user.type(lessons, '  {Enter}  ');
    await user.clear(screen.getByLabelText('标签'));
    await user.click(screen.getByTestId('review-version-submit'));
    await waitFor(() => expect(screen.getByTestId('review-notes')).toHaveTextContent('暂无笔记。'));
    expect(screen.getByTestId('review-notes')).not.toHaveTextContent('执行纪律');
    await openDraft(user);
    await user.type(screen.getByLabelText('复盘笔记'), '  {Enter}  ');
    expect(screen.getByTestId('review-version-submit')).toBeDisabled();
    await user.click(screen.getByTestId('review-version-1'));
    expect(screen.getByTestId('review-notes')).toHaveTextContent(exampleLessons);
  });

  it('mock 以请求体整体替换，缺省的数组和笔记清空', async () => {
    const { id } = await createReview();
    const subject = { plan_id: null, security_code: '000001.SZ', period_start: '2026-11-01', period_end: '2026-11-30' };
    const response = await post(`/reviews/${id}/versions`, { ...subject, base_version_no: 1 });
    expect(response.status).toBe(201);
    expect(await response.json()).toMatchObject({
      ...subject, current_version_no: 2, current_version: {
        plan_version_ids: [], trade_ids: [], lessons: null, tags: [], attribution: { judgement: [] },
      },
    });
  });
});
