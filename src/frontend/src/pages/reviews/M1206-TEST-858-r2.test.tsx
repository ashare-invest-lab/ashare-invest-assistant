import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import type { ReviewVersionCreate } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { errorBody } from '../../mocks/handlerUtils';
import { server } from '../../mocks/server';
import { ReviewDetailPage } from './ReviewDetailPage';

const reviewId = 'fictional-review-858-r2';
const path = `/reviews/${reviewId}`;
const api = `/api/v1${path}`;
const timestamp = '2026-12-06T17:05:00Z';
const subject = { security_code: '999993.SH', plan_id: null, period_start: '2026-12-01', period_end: '2026-12-06' };

function detail(no: number, judgement: unknown[], tags: string[] = []) {
  const status = { data_status: 'partial' as const, gaps: [], data_as_of: null, created_at: timestamp };
  const stat = { value: null, n: 0, window: '2026-12-01/2026-12-06', small_sample: true };
  return {
    ...subject, ...status, id: reviewId, name: '虚构证券', current_version_no: no, timeline: [], evidence: [],
    current_version: {
      ...status, id: `${reviewId}-v${no}`, version_no: no, lessons: '虚构笔记', tags,
      snapshot_id: null, trade_ids: [], plan_version_ids: [],
      attribution: { judgement, market: [], execution: [] },
      outcome_metrics: { holding_return: stat, benchmark_return: stat, excess_return: stat, max_drawdown: stat },
    },
  };
}

it.each([
  { fulfilled: true, confirmation: '提交将清空第 2 版已有的 1 条判断，我已核对并确认' },
  { fulfilled: '虚构异常状态', confirmation: '我已核对异常判断并确认替换' },
])('修订标签校验与判断确认各自生效（$confirmation）', async ({ fulfilled, confirmation }) => {
  let review = detail(1, []);
  const posts: ReviewVersionCreate[] = [];
  server.use(
    http.get('/api/v1/accounts', () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(api, () => HttpResponse.json(review)),
    http.get(`${api}/versions`, () => HttpResponse.json({ items: [review.current_version], next_cursor: null })),
    http.post(`${api}/versions`, async ({ request }) => {
      const body = await request.json() as ReviewVersionCreate;
      posts.push(body);
      if (posts.length === 1) {
        review = detail(2, [{ condition_text: '虚构他端条件', fulfilled, note: null }]);
        return HttpResponse.json(errorBody('VERSION_CONFLICT', '版本已变化', { current_version_no: 2 }), { status: 409 });
      }
      review = detail(3, body.judgement, body.tags);
      return HttpResponse.json(review, { status: 201 });
    }),
  );
  const router = createMemoryRouter([{ path: '/reviews/:id', Component: ReviewDetailPage }], { initialEntries: [path] });
  render(<AppProviders client={makeQueryClient(true)}><RouterProvider router={router} /></AppProviders>);
  const open = await screen.findByTestId('review-edit-version');
  await waitFor(() => expect(open).toBeEnabled());
  fireEvent.click(open);
  const editor = screen.getByTestId('review-version-draft');
  const form = within(editor);
  const submit = form.getByTestId('review-version-submit');
  const tagInput = form.getByLabelText('标签');
  const note = form.getByLabelText('备注');
  const validTags = '合法😀、罕𠀀';
  const invalidTags = validTags + '\udc00';

  fireEvent.change(note, { target: { value: '虚构本地备注' } });
  fireEvent.change(tagInput, { target: { value: validTags } });
  fireEvent.click(submit);
  const rebase = await form.findByRole('button', { name: '改以第 2 版为底' });
  await waitFor(() => expect(rebase).toBeEnabled());
  await act(async () => { fireEvent.click(rebase); });
  const confirm = await form.findByRole('checkbox', { name: confirmation });
  expect(form.getAllByRole('checkbox')).toEqual([confirm]);
  expect(form.getByLabelText('判断文字')).toHaveValue('');
  const exactNote = '😀'.repeat(999) + ' ';
  fireEvent.change(note, { target: { value: exactNote } });
  expect(confirm).not.toBeChecked();
  expect(submit).toBeDisabled();
  await act(async () => { fireEvent.submit(editor); });

  fireEvent.change(tagInput, { target: { value: invalidTags } });
  fireEvent.click(confirm);
  expect(confirm).toBeChecked();
  expect(tagInput).toHaveValue(invalidTags);
  expect(tagInput).toHaveAccessibleDescription('文本含无法发送的字符，请删除后重试。');
  expect(submit).toBeDisabled();
  await act(async () => { fireEvent.submit(editor); });

  fireEvent.change(tagInput, { target: { value: validTags } });
  expect(confirm).toBeChecked();
  expect(form.getByLabelText('判断文字')).toHaveValue('');
  expect(note).toHaveValue(exactNote);
  expect(form.queryByRole('alert')).toBeNull();
  expect(submit).toBeEnabled();
  fireEvent.click(submit);
  await screen.findByText('第 3 版笔记');
  expect(posts).toHaveLength(2);
  expect(posts[1]).toMatchObject({ base_version_no: 2, tags: ['合法😀', '罕𠀀'], judgement: [] });
});
