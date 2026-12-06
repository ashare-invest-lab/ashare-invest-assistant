import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { http, HttpResponse } from 'msw';
import { qk } from '../../api/queries';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { routes } from '../../app/routes';
import { server } from '../../mocks/server';
import { MOCK_CSRF } from '../../mocks/session';
import { preloadRoutes } from '../../test/preloadRoutes';

const code = '999991.SH';
const day = '2026-12-01';
const row = (id: string, account = 'a') => ({
  id, account_id: account, security_code: code, trade_date: day, trade_time: null, name: '示例',
  side: id === 'second' ? 'sell' : 'buy', price: '5', qty: '100', fee_total: null, voided: false,
});
const page = (items: unknown[], next_cursor: string | null = null) => HttpResponse.json({ items, next_cursor });
beforeAll(() => preloadRoutes(routes), 30_000);
beforeEach(() => {
  server.use(
    http.get('/api/v1/accounts', () => page([{ id: 'a', alias: '示例甲' }, { id: 'b', alias: '示例乙' }])),
    http.get('/api/v1/trades', ({ request }) => {
      const q = new URL(request.url).searchParams;
      if (q.get('security_code') !== code || q.get('from') !== day || q.get('to') !== day) return page([]);
      if (q.get('account_id') === 'b') return page([row('other', 'b'), row('first')]);
      return q.has('cursor') ? page([row('first'), row('second')]) : page([
        row('first'), { ...row('void'), voided: true }, { ...row('wrong'), security_code: '999992.SH' },
        { ...row('late'), trade_date: '2026-12-02' },
      ], 'more');
    }),
  );
});

const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
async function start() {
  const user = userEvent.setup();
  const client = makeQueryClient(true);
  const router = createMemoryRouter(routes, { initialEntries: ['/reviews'] });
  render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
  await user.click(await screen.findByTestId('new-review'));
  change('证券代码', code);
  change('起始日期', day);
  change('结束日期', day);
  await screen.findByRole('option', { name: '示例甲' });
  change('成交账户', 'a');
  return { user, client, router };
}

it('跨页去重并明确选中两笔；新版本只移除一笔，原版保留', async () => {
  const { user, router } = await start();
  await user.click(await screen.findByRole('checkbox', { name: /买入/ }));
  expect(screen.getAllByRole('checkbox')).toHaveLength(1);
  await user.click(screen.getByRole('button', { name: '加载更多成交' }));
  await user.click(await screen.findByRole('checkbox', { name: /卖出/ }));
  expect(screen.getAllByRole('checkbox')).toHaveLength(2);
  expect(screen.getByLabelText('已选成交')).toHaveTextContent('示例甲');
  await user.click(screen.getByTestId('submit-review'));
  await screen.findByTestId('review-trade-link-first');
  expect(screen.getByTestId('review-trade-link-second')).toBeVisible();
  await user.click(screen.getByTestId('review-edit-version'));
  await user.click(screen.getByRole('button', { name: '移除成交 first' }));
  await user.click(screen.getByTestId('review-version-submit'));
  await waitFor(() => expect(screen.queryByTestId('review-trade-link-first')).toBeNull());
  expect(screen.getByTestId('review-trade-link-second')).toBeVisible();
  const path = screen.getByTestId('review-trade-link-second').getAttribute('href');
  expect(path).toContain('trade_id=second');
  const original = await fetch('/api/v1' + router.state.location.pathname + '/versions/1').then((r) => r.json());
  expect(original.trade_ids).toEqual(['first', 'second']);
});

it('更换账户或标的不能误用旧选择；换用户清除草稿', async () => {
  const { user, client } = await start();
  await user.click(await screen.findByRole('checkbox', { name: /买入/ }));
  change('成交账户', 'b');
  expect(screen.getByTestId('submit-review')).toBeDisabled();
  await user.click(screen.getByRole('button', { name: '移除成交 first' }));
  await user.click(await screen.findByRole('checkbox', { name: /买入/ }));
  expect(screen.getByLabelText('已选成交')).toHaveTextContent('示例乙');
  change('证券代码', '999992.SH');
  expect(screen.getByTestId('submit-review')).toBeDisabled();
  expect(screen.queryByRole('checkbox')).toBeNull();
  act(() => { client.setQueryData(qk.me, { id: 'another-user' }); });
  await waitFor(() => expect(screen.queryByLabelText('已选成交')).toBeNull());
});

it('身份改变后立即撤下已保存的笔记与成交，等待新身份的详情响应', async () => {
  const { user, client, router } = await start();
  await user.click(await screen.findByRole('checkbox', { name: /买入/ }));
  await user.click(screen.getByTestId('submit-review'));
  expect(await screen.findByTestId('review-trade-link-first')).toBeVisible();
  const url = '/api/v1' + router.state.location.pathname;
  let finish!: () => void;
  const waiting = new Promise<void>((resolve) => { finish = resolve; });
  server.use(
    http.get('/api/v1/me', () => HttpResponse.json({ id: 'new-owner' })),
    http.get(url, async () => {
      await waiting;
      return HttpResponse.json({ error: { code: 'NOT_FOUND', message: '缺少复盘' } }, { status: 404 });
    }),
    http.get(url + '/versions', () => page([])),
  );
  act(() => { client.setQueryData(qk.me, { id: 'new-owner' }); });
  try {
    await waitFor(() => expect(screen.queryByTestId('review-trade-link-first')).toBeNull());
    expect(screen.queryByTestId('review-notes')).toBeNull();
  } finally { finish(); }
  expect(await screen.findByTestId('review-not-found')).toBeVisible();
});

it('旧账户慢响应不会回填，空源或保存失败不移除旧版引用', async () => {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  let started = false;
  server.use(http.get('/api/v1/trades', async ({ request }) => {
    if (new URL(request.url).searchParams.get('account_id') === 'b') return page([row('second', 'b')]);
    started = true;
    await pending;
    return page([row('first')]);
  }));
  const { user } = await start();
  await waitFor(() => expect(started).toBe(true));
  change('成交账户', 'b');
  await user.click(await screen.findByRole('checkbox', { name: /卖出/ }));
  release();
  expect(screen.queryByRole('checkbox', { name: /买入/ })).toBeNull();
  await user.click(screen.getByTestId('submit-review'));
  expect(await screen.findByTestId('review-trade-link-second')).toHaveTextContent('本版未见成交证据');
  server.use(
    http.get('/api/v1/trades', () => page([])),
    http.post('/api/v1/reviews/:id/versions', () => HttpResponse.json({
      error: { code: 'VALIDATION_ERROR', message: '成交已作废', details: null, request_id: 'example' },
    }, { status: 400 })),
  );
  await user.click(screen.getByTestId('review-edit-version'));
  change('成交账户', 'a');
  await screen.findByText(/没有可选成交/);
  await user.type(screen.getByLabelText('复盘笔记'), '保留');
  await user.click(screen.getByTestId('review-version-submit'));
  await screen.findByText(/保存新版本失败/);
  expect(screen.getByLabelText('已选成交')).toHaveTextContent('second');
  expect(screen.getByLabelText('复盘笔记')).toHaveValue('保留');
  expect(screen.getByTestId('review-trade-link-second')).toBeVisible();
});

it('只填计划时使用计划证券和账户，改日期后不沿用已选项', async () => {
  const { user } = await start();
  const id = '00000000-0000-4000-9000-000000000001';
  server.use(http.get('/api/v1/plans/:id', () => HttpResponse.json({ id, security_code: code, account_id: 'b' })));
  change('证券代码', '');
  change('计划 ID', id);
  await screen.findByRole('option', { name: '示例乙' });
  expect(screen.queryByRole('option', { name: '示例甲' })).toBeNull();
  change('成交账户', 'b');
  await user.click(await screen.findByRole('checkbox', { name: /买入/ }));
  change('结束日期', '2026-12-02');
  expect(screen.getByTestId('submit-review')).toBeDisabled();
  change('结束日期', day);
  await waitFor(() => expect(screen.getByTestId('submit-review')).toBeEnabled());
});

it('版本冲突后保留用户的删除和新版新增，不自动提交', async () => {
  const { user, router } = await start();
  await user.click(await screen.findByRole('checkbox', { name: /买入/ }));
  await user.click(screen.getByTestId('submit-review'));
  await user.click(await screen.findByTestId('review-edit-version'));
  await user.click(screen.getByRole('button', { name: '移除成交 first' }));
  const url = '/api/v1' + router.state.location.pathname + '/versions';
  const response = await fetch(url, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': MOCK_CSRF },
    body: JSON.stringify({ base_version_no: 1, security_code: code, period_start: day, period_end: day, trade_ids: ['first', 'second'] }),
  });
  expect(response.status).toBe(201);
  await user.click(screen.getByTestId('review-version-submit'));
  await waitFor(() => expect(screen.getByTestId('review-version-rebase')).toBeEnabled());
  await user.click(screen.getByTestId('review-version-rebase'));
  expect(screen.getByLabelText('已选成交')).toHaveTextContent('second');
  expect(screen.getByLabelText('已选成交')).not.toHaveTextContent('first');
  expect(screen.getByTestId('review-version-rebase-note')).toHaveTextContent('核对已选明细');
  await user.click(screen.getByTestId('review-version-submit'));
  await waitFor(() => expect(screen.getByTestId('review-notes')).toHaveTextContent('第 3 版'));
  expect(screen.queryByTestId('review-trade-link-first')).toBeNull();
  expect(screen.getByTestId('review-trade-link-second')).toBeVisible();
});
