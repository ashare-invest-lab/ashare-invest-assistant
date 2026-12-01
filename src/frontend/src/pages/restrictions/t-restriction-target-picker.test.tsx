import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import type { RestrictionCreate } from '../../api/restrictionQueries';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { errorBody } from '../../mocks/handlerUtils';
import { server } from '../../mocks/server';
import { RestrictionsPage } from './RestrictionsPage';

const API = '/api/v1';
const security = { security_code: '999993.SH', name: '虚构证券甲' };
const strategy = { id: '00000000-0000-4000-8000-000000000811', name: '虚构策略甲', key: 'fictional-strategy-a' };
const instance = { id: '00000000-0000-4000-8000-000000000821', name: null, strategy_name: '虚构实例甲' };

function renderPage() {
  return render(<AppProviders client={makeQueryClient(true)}><MemoryRouter><RestrictionsPage /></MemoryRouter></AppProviders>);
}

function targetInput() {
  return screen.getByRole('combobox', { name: '目标' });
}

function createButton() {
  return screen.getByTestId('restriction-create');
}

async function chooseSelect(name: string, option: string) {
  fireEvent.mouseDown(screen.getByRole('combobox', { name }));
  fireEvent.click(await screen.findByText(option, { selector: '.ant-select-item-option-content' }));
}

async function findTarget(user: ReturnType<typeof userEvent.setup>, search: string, label: string) {
  await user.type(targetInput(), search);
  return screen.findByText(label, { selector: '.ant-select-item-option-content' });
}

function securityResults(items: { security_code: string; name: string }[]) {
  return HttpResponse.json({ items, master_as_of: '2026-11-21' });
}

describe('按名称选择限制目标', () => {
  let posts: RestrictionCreate[];

  beforeEach(() => {
    posts = [];
    server.use(
      http.get(`${API}/restrictions`, () => HttpResponse.json({ items: [], next_cursor: null, gaps: [] })),
      http.get(`${API}/securities/search`, ({ request }) => {
        const q = new URL(request.url).searchParams.get('q');
        return securityResults(q === security.name || q === security.security_code ? [security] : []);
      }),
      http.get(`${API}/strategies`, () => HttpResponse.json({
        items: [strategy, { id: '00000000-0000-4000-8000-000000000812', name: '虚构策略乙', key: 'fictional-strategy-b' }],
        next_cursor: null,
      })),
      http.get(`${API}/strategy-instances`, () => HttpResponse.json({
        items: [instance, { ...instance, id: '00000000-0000-4000-8000-000000000822', name: '虚构实例乙' }],
        next_cursor: null,
      })),
      http.post(`${API}/restrictions`, async ({ request }) => {
        const body = await request.json() as RestrictionCreate;
        posts.push(body);
        return HttpResponse.json({
          ...body, id: '00000000-0000-4000-8000-000000000831', name: null,
          created_at: '2026-11-21T09:00:00+08:00', removed_at: null, status: 'active', gaps: [],
        }, { status: 201 });
      }),
    );
  });

  afterEach(() => vi.restoreAllMocks());

  it.each([security.name, security.security_code])('按 %s 搜索证券并提交代码', async (search) => {
    const user = userEvent.setup();
    renderPage();
    const option = await findTarget(user, search, `${security.name} · ${security.security_code}`);
    expect(createButton()).toBeDisabled();
    await user.click(option);
    await user.click(createButton());
    await waitFor(() => expect(posts).toEqual([{
      kind: 'blocklist', target_type: 'security', target_id: security.security_code, until: null, reason: null,
    }]));
  });

  it('按名称筛选可见策略并提交策略 UUID', async () => {
    const user = userEvent.setup();
    renderPage();
    await chooseSelect('目标类型', '策略');
    const option = await findTarget(user, '策略甲', `${strategy.name} · ${strategy.key}`);
    expect(screen.queryByText(/虚构策略乙/)).not.toBeInTheDocument();
    await user.click(option);
    await user.click(createButton());
    await waitFor(() => expect(posts).toEqual([expect.objectContaining({ target_type: 'strategy', target_id: strategy.id })]));
  });

  it('按实例显示名筛选并提交实例 UUID，缺名时可用策略名', async () => {
    const user = userEvent.setup();
    renderPage();
    await chooseSelect('目标类型', '策略实例');
    const option = await findTarget(user, '实例甲', `${instance.strategy_name} · ${instance.id}`);
    expect(screen.queryByText(/虚构实例乙/)).not.toBeInTheDocument();
    await user.click(option);
    await user.click(createButton());
    await waitFor(() => expect(posts).toEqual([expect.objectContaining({ target_type: 'instance', target_id: instance.id })]));
  });

  it('切换目标类型清空证券选择和旧搜索词，重新选择后提交策略 UUID', async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await findTarget(user, security.name, `${security.name} · ${security.security_code}`));
    expect(createButton()).toBeEnabled();
    await user.type(targetInput(), '虚构证券乙');
    await chooseSelect('目标类型', '策略');

    expect(targetInput()).toHaveValue('');
    expect(screen.queryByText(`${security.name} · ${security.security_code}`)).not.toBeInTheDocument();
    expect(createButton()).toBeDisabled();
    await user.click(createButton());
    expect(posts).toHaveLength(0);

    await user.click(await findTarget(user, strategy.name, `${strategy.name} · ${strategy.key}`));
    await user.click(createButton());
    await waitFor(() => expect(posts).toEqual([expect.objectContaining({ target_type: 'strategy', target_id: strategy.id })]));
  });

  it.each([
    ['证券', 'securities/search', '无匹配证券'],
    ['策略', 'strategies', '无匹配策略'],
    ['策略实例', 'strategy-instances', '无匹配策略实例'],
  ])('%s 选择器可区分空、加载和失败', async (type, endpoint, emptyText) => {
    const user = userEvent.setup();
    async function openSearch() {
      if (type !== '证券') await chooseSelect('目标类型', type);
      await user.click(targetInput());
      expect(targetInput()).toHaveAttribute('aria-expanded', 'true');
      if (type === '证券') {
        expect(screen.getByTestId('restriction-target-empty')).toHaveTextContent('请输入证券代码或名称');
        await user.type(targetInput(), '虚构目标甲', { skipClick: true });
      }
    }

    let finishRequest!: () => void;
    const pending = new Promise<void>((resolve) => { finishRequest = resolve; });
    server.use(http.get(`${API}/${endpoint}`, async () => {
      await pending;
      return HttpResponse.json({ items: [], next_cursor: null, master_as_of: '2026-11-21' });
    }));
    const page = renderPage();
    try {
      await openSearch();
      expect(await screen.findByTestId('restriction-target-loading')).toHaveTextContent('正在加载目标');
      expect(screen.queryByTestId('restriction-target-empty')).not.toBeInTheDocument();
    } finally {
      finishRequest();
    }
    expect(await screen.findByTestId('restriction-target-empty')).toHaveTextContent(emptyText);
    expect(screen.queryByTestId('restriction-target-error')).not.toBeInTheDocument();
    page.unmount();

    server.use(http.get(`${API}/${endpoint}`, () => HttpResponse.json(errorBody('INTERNAL_ERROR', '目标查询失败'), { status: 500 })));
    renderPage();
    await openSearch();
    const error = await screen.findByTestId('restriction-target-error');
    expect(error).toHaveAttribute('role', 'alert');
    expect(error).toHaveTextContent('目标加载失败');
    expect(screen.queryByTestId('restriction-target-empty')).not.toBeInTheDocument();
    expect(createButton()).toBeDisabled();
  });

  it('冷静期点击新增时重新校验截止时间，未来截止时间仍用北京时间提交', async () => {
    const user = userEvent.setup();
    const now = vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-11-21T09:00:00+08:00'));
    renderPage();
    await chooseSelect('限制类型', '冷静期');
    await user.click(await findTarget(user, security.name, `${security.name} · ${security.security_code}`));
    expect(createButton()).toBeDisabled();
    expect(screen.getByTestId('cooling-off-validation')).toBeVisible();

    const until = screen.getByLabelText('截止时间');
    fireEvent.change(until, { target: { value: '2026-11-21T10:00' } });
    expect(createButton()).toBeEnabled();
    expect(screen.queryByTestId('cooling-off-validation')).not.toBeInTheDocument();

    now.mockReturnValue(Date.parse('2026-11-21T10:00:01+08:00'));
    await user.click(createButton());
    expect(screen.getByTestId('cooling-off-validation')).toHaveTextContent('冷静期必须填写未来的截止时间');
    expect(createButton()).toBeDisabled();
    expect(posts).toHaveLength(0);

    fireEvent.change(until, { target: { value: '2026-11-21T11:00' } });
    await user.click(createButton());
    await waitFor(() => expect(posts).toEqual([expect.objectContaining({
      kind: 'cooling_off', until: '2026-11-21T11:00:00+08:00',
    })]));
  });
});
