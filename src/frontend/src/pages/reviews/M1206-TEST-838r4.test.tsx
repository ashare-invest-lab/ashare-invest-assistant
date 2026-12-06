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

const subject = {
  plan_id: null, security_code: '999994.SH', period_start: '2026-11-01', period_end: '2026-11-20',
};
const id = 'fictional-m1206-test-838r4';
const path = `/reviews/${id}`;
const createdAt = '2026-11-20T08:00:00Z';
const metric = { value: null, n: 0, window: '2026-11-01/2026-11-20', small_sample: true };
const row: ReviewJudgement = { condition_text: '虚构条件', fulfilled: null, note: null };

function version(versionNo: number, judgement: ReviewJudgement[], lessons: string | null = null): ReviewVersion {
  return {
    id: `${id}-${versionNo}`, version_no: versionNo, plan_version_ids: [], trade_ids: [],
    excluded_trade_ids: [], snapshot_id: null, lessons, tags: [],
    attribution: { judgement, execution: [], market: [] },
    outcome_metrics: { holding_return: metric, benchmark_return: metric, excess_return: metric, max_drawdown: metric },
    created_at: createdAt, data_status: 'partial', data_as_of: null, gaps: [],
  };
}

function detail(current: ReviewVersion): ReviewDetail {
  return {
    ...subject, id, name: '虚构证券', current_version_no: current.version_no, current_version: current,
    created_at: createdAt, data_status: 'partial', data_as_of: null, gaps: [], evidence: [], timeline: [],
  };
}

function serveReviews(initial = version(1, [])) {
  let current = initial;
  const historical: ReviewVersion[] = [];
  const creates: ReviewCreate[] = [];
  const revisions: Array<{ body: ReviewVersionCreate; status: number }> = [];
  const advance = (next: ReviewVersion) => {
    historical.unshift(current);
    current = next;
  };

  server.use(
    http.get('/api/v1/accounts', () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get('/api/v1/reviews', () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(`/api/v1${path}`, () => HttpResponse.json(detail(current))),
    http.get(`/api/v1${path}/versions`, () => HttpResponse.json({ items: [current, ...historical], next_cursor: null })),
    http.post('/api/v1/reviews', async ({ request }) => {
      const body = await request.json() as ReviewCreate;
      creates.push(body);
      current = version(1, body.judgement, body.lessons);
      return HttpResponse.json(detail(current), { status: 201 });
    }),
    http.post(`/api/v1${path}/versions`, async ({ request }) => {
      const body = await request.json() as ReviewVersionCreate;
      if (body.base_version_no !== current.version_no) {
        revisions.push({ body, status: 409 });
        return HttpResponse.json({ error: {
          code: 'VERSION_CONFLICT', message: '版本已更新',
          details: { current_version_no: current.version_no }, request_id: id,
        } }, { status: 409 });
      }
      revisions.push({ body, status: 201 });
      advance(version(current.version_no + 1, body.judgement, body.lessons));
      return HttpResponse.json(detail(current), { status: 201 });
    }),
  );

  return { creates, revisions, advance };
}

type User = ReturnType<typeof userEvent.setup>;

function fill(element: HTMLElement, value: string) {
  fireEvent.change(element, { target: { value } });
}

function renderReview(url: string) {
  const router = createMemoryRouter(routes, { initialEntries: [url] });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
}

async function createForm(user: User) {
  renderReview('/reviews');
  await screen.findByText('暂无复盘记录');
  await user.click(screen.getByTestId('new-review'));
  const form = within(screen.getByTestId('review-create-form'));
  fill(form.getByLabelText('证券代码'), subject.security_code);
  fill(form.getByLabelText('起始日期'), subject.period_start);
  fill(form.getByLabelText('结束日期'), subject.period_end);
  return form;
}

async function revisionForm(user: User) {
  renderReview(path);
  const edit = await screen.findByTestId('review-edit-version');
  await waitFor(() => expect(edit).toBeEnabled());
  await user.click(edit);
  return within(screen.getByTestId('review-version-draft'));
}

beforeAll(() => preloadRoutes(routes), 30_000);

describe('M1206-TEST-838r4 独立补测', () => {
  it('新建裁剪边界空白，保留零宽字符、组合字符和备注内部换行', async () => {
    const { creates } = serveReviews();
    const user = userEvent.setup();
    const form = await createForm(user);
    const condition = '\u200Be\u0301' + '😀'.repeat(497);
    const note = 'é\n\t\u200D' + 'e\u0301'.repeat(498);
    const submit = form.getByTestId('submit-review');

    fill(form.getByLabelText('判断文字'), `\t　${condition}　`);
    fill(form.getByLabelText('备注'), `\n　${note}\uFEFF\n`);
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText('第 1 版笔记');
    expect([...condition]).toHaveLength(500);
    expect([...note]).toHaveLength(1000);
    expect(creates.map((body) => body.judgement)).toEqual([[{ ...row, condition_text: condition, note }]]);
  });

  it.each(['\u200B', '\u200D', '\u0085'])('新建保留非 trim 字符 %j 并计入备注上限', async (character) => {
    const { creates } = serveReviews();
    const user = userEvent.setup();
    const form = await createForm(user);
    const submit = form.getByTestId('submit-review');
    const first = `　${character}\t`;
    const note = '😀'.repeat(999) + character;
    fill(form.getByLabelText('判断文字'), first);
    fill(form.getByLabelText('备注'), `${note}${character}\n　`);
    expect(form.getByText('备注最多 1000 个字符。')).toBeVisible();
    expect(submit).toBeDisabled();
    fireEvent.submit(screen.getByTestId('review-create-form'));
    expect(creates).toHaveLength(0);

    fill(form.getByLabelText('备注'), `${note}\n　`);
    await user.click(submit);
    await screen.findByText('第 1 版笔记');
    expect(creates.map((body) => body.judgement)).toEqual([[{ ...row, condition_text: character, note }]]);
  });

  it('修订原样提交纯全角空格条件和含首尾换行的 1000 码点备注', async () => {
    const { revisions } = serveReviews(version(1, [row]));
    const user = userEvent.setup();
    const form = await revisionForm(user);
    const condition = '　';
    const note = '\n' + 'e\u0301'.repeat(499) + '\t';
    const submit = form.getByTestId('review-version-submit');

    fill(form.getByLabelText('判断文字'), condition);
    fill(form.getByLabelText('备注'), note + '\n');
    expect(form.getByText('备注最多 1000 个字符。')).toBeVisible();
    expect(submit).toBeDisabled();
    fireEvent.submit(screen.getByTestId('review-version-draft'));
    expect(revisions).toHaveLength(0);

    fill(form.getByLabelText('备注'), note);
    await user.click(submit);
    await screen.findByText('第 2 版笔记');
    expect(revisions).toEqual([{ status: 201, body: expect.objectContaining({
      base_version_no: 1, judgement: [{ ...row, condition_text: condition, note }],
    }) }]);
  });

  it('已填写和未填写条件的两行经两次改底及中途再编辑后各自保留', async () => {
    const { advance, revisions } = serveReviews(version(1, [row]));
    const user = userEvent.setup();
    const form = await revisionForm(user);
    const submit = form.getByTestId('review-version-submit');
    const firstCondition = form.getByLabelText('判断文字');
    const lessons = form.getByLabelText('复盘笔记');
    fill(firstCondition, '  本地条件\u200B');
    fill(lessons, '  本地笔记\n');
    await user.click(form.getByRole('button', { name: '添加判断' }));
    const secondCondition = form.getByTestId('review-draft-judgement-condition-2');
    const secondNote = form.getByTestId('review-draft-judgement-note-2');
    fill(secondNote, '\n\u200B\t');

    for (const n of [2, 3]) {
      const remote = `他端第 ${n} 版条件`;
      advance(version(n, [{ ...row, condition_text: remote }], `他端第 ${n} 版笔记`));
      await user.click(submit);
      const rebase = await form.findByRole('button', { name: `改以第 ${n} 版为底` });
      await user.click(rebase);
      expect(revisions).toHaveLength(n - 1);
      expect(form.getByTestId('review-version-rebase-note')).toHaveTextContent(remote);
      expect(firstCondition).toHaveValue('  本地条件\u200B');
      expect(secondCondition).toHaveValue('');
      expect(secondNote).toHaveValue(n === 2 ? '\n\u200B\t' : '再次编辑\n\u200B');
      expect(lessons).toHaveValue('  本地笔记\n');
      if (n === 2) fill(secondNote, '再次编辑\n\u200B');
    }

    fill(secondCondition, '补全第二条');
    await user.click(submit);
    await screen.findByText('第 4 版笔记');
    expect(revisions.map(({ body, status }) => [body.base_version_no, status, body.judgement.length]))
      .toEqual([[1, 409, 1], [2, 409, 1], [3, 201, 2]]);
    expect(revisions[2].body).toMatchObject({
      lessons: '  本地笔记\n',
      judgement: [
        { ...row, condition_text: '  本地条件\u200B' },
        { ...row, condition_text: '补全第二条', note: '再次编辑\n\u200B' },
      ],
    });
  });
});
