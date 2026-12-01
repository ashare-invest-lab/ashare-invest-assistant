import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { http, HttpResponse } from 'msw';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { routes } from '../../app/routes';
import { preloadRoutes } from '../../test/preloadRoutes';
import { server } from '../../mocks/server';
import type { ReviewVersionCreate } from '../../api/types';

const API = '/api/v1';
const REVIEW_ID = 'review-g568-fictional';
const NOW = '2026-11-20T16:30:00+08:00';
const metrics = Object.fromEntries(['holding_return', 'benchmark_return', 'excess_return', 'max_drawdown'].map((key) => [key, {
  value: null, n: 0, window: '2026-11-01/2026-11-20', small_sample: true,
}])) as Record<string, { value: null; n: number; window: string; small_sample: boolean }>;
const judgement = [{ condition_text: '虚构条件甲', fulfilled: true, note: '保留的虚构判断' }];
const version = (versionNo: number, lessons: string, tags: string[]) => ({
  id: `g568-v${versionNo}`, version_no: versionNo, plan_version_ids: ['plan-g568-v7'], trade_ids: ['trade-g568-9'],
  snapshot_id: null, lessons, tags, attribution: { judgement, execution: [], market: [] }, outcome_metrics: metrics,
  created_at: NOW, data_status: 'partial' as const, data_as_of: null, gaps: [],
});
const v1 = version(1, '当前版原始复盘笔记', ['起始标签', '保留标签']);
const v2 = version(2, '第二版的虚构历史笔记', ['历史标签']);
const reviewBody = (current = v1, currentNo = current.version_no) => ({
  id: REVIEW_ID, plan_id: 'plan-g568', security_code: '999991.SH', name: '虚构证券甲',
  period_start: '2026-11-01', period_end: '2026-11-20', current_version_no: currentNo,
  created_at: NOW, data_status: 'partial', data_as_of: null, gaps: [], current_version: current,
  evidence: [], timeline: [{ kind: 'review_version', at: NOW, resource_id: current.id, version_no: currentNo, evidence_ids: [] }],
});
const renderAt = (path: string) => {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
  return router;
};
const openDraft = async (user: ReturnType<typeof userEvent.setup>) => {
  await screen.findByTestId('review-detail');
  await user.click(await screen.findByRole('button', { name: /修订当前版/ }));
  return {
    lessons: screen.getByLabelText('复盘笔记') as HTMLTextAreaElement,
    tags: screen.getByLabelText('标签') as HTMLInputElement,
  };
};

beforeAll(() => preloadRoutes(routes), 30_000);

describe('G-TEST-568 复盘修订新版本行为验收', () => {
  it('验收1：当前版可起草、修改并取消；取消不发版本 POST 且回到未编辑状态', async () => {
    const user = userEvent.setup();
    let postCount = 0;
    server.use(
      http.get(`${API}/reviews/${REVIEW_ID}`, () => HttpResponse.json(reviewBody())),
      http.get(`${API}/reviews/${REVIEW_ID}/versions`, () => HttpResponse.json({ items: [v1], next_cursor: null })),
      http.post(`${API}/reviews/${REVIEW_ID}/versions`, () => { postCount += 1; return HttpResponse.json({}); }),
    );
    renderAt(`/reviews/${REVIEW_ID}`);
    const draft = await openDraft(user);
    expect(draft.lessons).toHaveValue(v1.lessons);
    expect(draft.tags).toHaveValue('起始标签, 保留标签');
    await user.clear(draft.lessons);
    await user.type(draft.lessons, '临时修改笔记');
    await user.clear(draft.tags);
    await user.type(draft.tags, '临时标签');
    await user.click(screen.getByRole('button', { name: /^取\s*消$/ }));
    expect(postCount).toBe(0);
    expect(screen.getByTestId('review-notes')).toHaveTextContent(v1.lessons);
    expect(screen.getByTestId('review-notes')).toHaveTextContent('起始标签');
    expect(screen.queryByLabelText('复盘笔记')).not.toBeInTheDocument();
  });

  it('验收2：提交携带 base_version_no 和草稿 lessons/tags，未改关联及判断原样提交', async () => {
    const user = userEvent.setup();
    let submitted: Record<string, unknown> | undefined;
    server.use(
      http.get(`${API}/reviews/${REVIEW_ID}`, () => HttpResponse.json(reviewBody())),
      http.get(`${API}/reviews/${REVIEW_ID}/versions`, () => HttpResponse.json({ items: [v1], next_cursor: null })),
      http.post(`${API}/reviews/${REVIEW_ID}/versions`, async ({ request }) => {
        submitted = await request.json() as Record<string, unknown>;
        return HttpResponse.json(reviewBody(version(2, '新笔记', ['新标签']), 2));
      }),
    );
    renderAt(`/reviews/${REVIEW_ID}`);
    const draft = await openDraft(user);
    await user.clear(draft.lessons);
    await user.type(draft.lessons, '修订后的虚构笔记');
    await user.clear(draft.tags);
    await user.type(draft.tags, '新标签， 新标签、另一个标签');
    await user.click(screen.getByRole('button', { name: '提交新版本' }));
    await waitFor(() => expect(submitted).toBeDefined());
    expect(submitted).toEqual(expect.objectContaining({
      base_version_no: 1, plan_version_ids: ['plan-g568-v7'], trade_ids: ['trade-g568-9'], judgement,
      lessons: '修订后的虚构笔记', tags: ['新标签', '另一个标签'],
    }));
  });

  it('验收3：提交成功后打开新版本，切回旧版时旧笔记与标签不变', async () => {
    const user = userEvent.setup();
    let current = reviewBody();
    server.use(
      http.get(`${API}/reviews/${REVIEW_ID}`, () => HttpResponse.json(current)),
      http.get(`${API}/reviews/${REVIEW_ID}/versions`, () => HttpResponse.json({ items: current.current_version_no === 1 ? [v1] : [v1, current.current_version], next_cursor: null })),
      http.post(`${API}/reviews/${REVIEW_ID}/versions`, async ({ request }) => {
        const body = await request.json() as { lessons: string; tags: string[] };
        const created = version(2, body.lessons, body.tags);
        current = reviewBody(created, 2);
        return HttpResponse.json(current);
      }),
    );
    const router = renderAt(`/reviews/${REVIEW_ID}`);
    const draft = await openDraft(user);
    await user.clear(draft.lessons);
    await user.type(draft.lessons, '成功的新版本笔记');
    await user.clear(draft.tags);
    await user.type(draft.tags, '成功新标签');
    await user.click(screen.getByRole('button', { name: '提交新版本' }));
    await waitFor(() => expect(router.state.location.search).toContain('version=2'));
    expect(await screen.findByText('成功的新版本笔记')).toBeInTheDocument();
    expect(screen.getByTestId('review-notes')).toHaveTextContent('成功新标签');
    await user.click(screen.getByTestId('review-version-1'));
    await waitFor(() => expect(router.state.location.search).toContain('version=1'));
    expect(screen.getByTestId('review-notes')).toHaveTextContent(v1.lessons);
    expect(screen.getByTestId('review-notes')).toHaveTextContent('起始标签');
  });

  it('验收4：查看历史版时修订入口说明以当前第N版为底且历史版不会被改', async () => {
    const user = userEvent.setup();
    server.use(
      http.get(`${API}/reviews/${REVIEW_ID}`, () => HttpResponse.json(reviewBody(v2, 2))),
      http.get(`${API}/reviews/${REVIEW_ID}/versions`, () => HttpResponse.json({ items: [v1, v2], next_cursor: null })),
    );
    renderAt(`/reviews/${REVIEW_ID}?version=1`);
    await screen.findByText(v1.lessons);
    const draft = await openDraft(user);
    expect(screen.getByText(/以当前第 2 版为底/)).toBeInTheDocument();
    expect(screen.getByText(/正在看第 1 版/)).toBeInTheDocument();
    expect(screen.getByText(/历史版不会被修改/)).toBeInTheDocument();
    expect(draft.lessons).toHaveValue(v2.lessons);
    expect(draft.lessons).not.toHaveValue(v1.lessons);
  });

  it('验收5：版本冲突 409 后，未保存笔记和已改标签仍留在草稿中', async () => {
    const user = userEvent.setup();
    server.use(
      http.get(`${API}/reviews/${REVIEW_ID}`, () => HttpResponse.json(reviewBody())),
      http.get(`${API}/reviews/${REVIEW_ID}/versions`, () => HttpResponse.json({ items: [v1], next_cursor: null })),
      http.post(`${API}/reviews/${REVIEW_ID}/versions`, () => HttpResponse.json({ error: { code: 'VERSION_CONFLICT', message: '版本号已变化', details: { current_version_no: 3 }, request_id: 'g568-conflict' } }, { status: 409 })),
    );
    renderAt(`/reviews/${REVIEW_ID}`);
    const draft = await openDraft(user);
    await user.clear(draft.lessons);
    await user.type(draft.lessons, '冲突时保留的未保存笔记');
    await user.clear(draft.tags);
    await user.type(draft.tags, '冲突后保留标签');
    await user.click(screen.getByRole('button', { name: '提交新版本' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('第 3 版');
    expect(screen.getByLabelText('复盘笔记')).toHaveValue('冲突时保留的未保存笔记');
    expect(screen.getByLabelText('标签')).toHaveValue('冲突后保留标签');
  });

  it('r2：409 后重取详情，改以重取的最新版为底并带着原草稿再次提交', async () => {
    const user = userEvent.setup();
    const latest = version(3, '重取到的最新版笔记', ['最新版标签']);
    const lessons = '改底前未保存的虚构笔记';
    const tags = ['草稿标签甲', '草稿标签乙'];
    const draftTags = tags.join('，');
    const submissions: ReviewVersionCreate[] = [];
    let current = reviewBody();
    let conflictReturned = false;
    let refetchCount = 0;
    let releaseRefetch!: () => void;
    const pendingRefetch = new Promise<void>((resolve) => {
      releaseRefetch = resolve;
    });

    server.use(
      http.get(`${API}/reviews/${REVIEW_ID}`, async () => {
        if (conflictReturned) {
          refetchCount += 1;
          await pendingRefetch;
        }
        return HttpResponse.json(current);
      }),
      http.get(`${API}/reviews/${REVIEW_ID}/versions`, () => HttpResponse.json({ items: [v1], next_cursor: null })),
      http.post(`${API}/reviews/${REVIEW_ID}/versions`, async ({ request }) => {
        const body = await request.json() as ReviewVersionCreate;
        submissions.push(body);
        if (submissions.length === 1) {
          // The version advanced again by the time the detail request reached the server.
          current = reviewBody(latest);
          conflictReturned = true;
          return HttpResponse.json({
            error: { code: 'VERSION_CONFLICT', message: '版本号已变化', details: { current_version_no: 2 }, request_id: 'g568-rebase-conflict' },
          }, { status: 409 });
        }
        current = reviewBody(version(4, body.lessons ?? '', body.tags));
        return HttpResponse.json(current);
      }),
    );

    renderAt(`/reviews/${REVIEW_ID}`);
    const draft = await openDraft(user);
    await user.clear(draft.lessons);
    await user.type(draft.lessons, lessons);
    await user.clear(draft.tags);
    await user.type(draft.tags, draftTags);
    await user.click(screen.getByRole('button', { name: '提交新版本' }));

    try {
      expect(await screen.findByRole('alert')).toHaveTextContent('当前已是第 2 版');
      await waitFor(() => expect(refetchCount).toBeGreaterThan(0));
      expect(screen.getByLabelText('复盘笔记')).toHaveValue(lessons);
      expect(screen.getByLabelText('标签')).toHaveValue(draftTags);
      expect(screen.getByRole('button', { name: '提交新版本' })).toBeDisabled();
    } finally {
      releaseRefetch();
    }

    const rebase = await screen.findByRole('button', { name: '改以第 3 版为底' });
    expect(screen.getByRole('alert')).toHaveTextContent('当前已是第 3 版');
    expect(screen.getByTestId('review-notes')).toHaveTextContent(latest.lessons);
    expect(screen.getByLabelText('复盘笔记')).toHaveValue(lessons);
    expect(screen.getByLabelText('标签')).toHaveValue(draftTags);
    await user.click(rebase);
    expect(screen.getByText('将以当前第 3 版为底修订')).toBeVisible();
    expect(screen.getByLabelText('复盘笔记')).toHaveValue(lessons);
    expect(screen.getByLabelText('标签')).toHaveValue(draftTags);

    await user.click(screen.getByRole('button', { name: '提交新版本' }));
    await waitFor(() => expect(submissions).toEqual([
      expect.objectContaining({ base_version_no: 1, lessons, tags }),
      expect.objectContaining({ base_version_no: 3, lessons, tags }),
    ]));
    expect(await within(screen.getByTestId('review-notes')).findByText('第 4 版笔记')).toBeVisible();
  });

  it('r3/B1：双方都改同一字段时，改底保留草稿并显示对方原文', async () => {
    const user = userEvent.setup();
    const latest = version(3, '对方改过的最新版笔记', v1.tags);
    const lessons = '我的冲突笔记';
    const submissions: ReviewVersionCreate[] = [];
    let current = reviewBody();
    server.use(
      http.get(`${API}/reviews/${REVIEW_ID}`, () => HttpResponse.json(current)),
      http.get(`${API}/reviews/${REVIEW_ID}/versions`, () => HttpResponse.json({
        items: current.current_version_no === 1 ? [v1] : [v1, latest],
        next_cursor: null,
      })),
      http.post(`${API}/reviews/${REVIEW_ID}/versions`, async ({ request }) => {
        const body = await request.json() as ReviewVersionCreate;
        submissions.push(body);
        if (submissions.length === 1) {
          current = reviewBody(latest);
          return HttpResponse.json({
            error: { code: 'VERSION_CONFLICT', message: '版本号已变化', details: { current_version_no: 3 }, request_id: 'g568-r3-both-changed' },
          }, { status: 409 });
        }
        current = reviewBody(version(4, body.lessons ?? '', body.tags));
        return HttpResponse.json(current);
      }),
    );

    renderAt(`/reviews/${REVIEW_ID}`);
    const draft = await openDraft(user);
    await user.clear(draft.lessons);
    await user.type(draft.lessons, lessons);
    await user.click(screen.getByRole('button', { name: '提交新版本' }));

    const conflict = await screen.findByTestId('review-version-conflict-latest');
    expect(conflict).toHaveTextContent('第 3 版笔记：对方改过的最新版笔记（你和第 3 版都改了，改底后保留你的草稿）');
    expect(screen.getByLabelText('复盘笔记')).toHaveValue(lessons);
    expect(screen.getByLabelText('标签')).toHaveValue('起始标签, 保留标签');

    await user.click(await screen.findByRole('button', { name: '改以第 3 版为底' }));
    expect(screen.getByText('将以当前第 3 版为底修订')).toBeVisible();
    expect(screen.getByLabelText('复盘笔记')).toHaveValue(lessons);
    expect(screen.getByTestId('review-version-rebase-note')).toHaveTextContent(
      '笔记：你和第 3 版都改了，已保留你的草稿；第 3 版的笔记是「对方改过的最新版笔记」，提交将覆盖它，请核对。',
    );

    await user.click(screen.getByRole('button', { name: '提交新版本' }));
    await waitFor(() => expect(submissions).toEqual([
      expect.objectContaining({ base_version_no: 1, lessons, tags: v1.tags }),
      expect.objectContaining({ base_version_no: 3, lessons, tags: v1.tags }),
    ]));
  });

});
