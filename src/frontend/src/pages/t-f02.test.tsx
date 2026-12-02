/** T-F02 / T-F02a / T-F04：认证与开通、用户审核、持仓与对账、导入向导（MSW 示例数据） */
import { Blob as NodeBlob, File as NodeFile } from 'node:buffer';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
import { routes } from '../app/routes';
import { preloadRoutes } from '../test/preloadRoutes';
import { mockLoginAs, state } from '../mocks/session';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import { DILUTED_COST_NOTE } from '../i18n/importLabels';
import { IMPORT_422_TEXT } from '../api/importCodes';

// 页面模块的冷加载放在等待窗口之外（评审 b23401a N8）
beforeAll(() => preloadRoutes(routes), 30_000);

vi.mock('../components/charts/KlineChart', () => ({ KlineChart: () => <div data-testid="kline" /> }));
vi.mock('../components/charts/IntradayChart', () => ({ IntradayChart: () => <div data-testid="intraday" /> }));

function renderAt(path: string) {
  Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1440 });
  Object.defineProperty(window, 'innerHeight', { configurable: true, writable: true, value: 900 });
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <AppProviders client={makeQueryClient(true)}>
      <RouterProvider router={router} />
    </AppProviders>,
  );
  return router;
}
// 测试口令由代码生成，不在仓库里出现字面口令；mock 只校验长度 ≥ 10
const PW = 'x'.repeat(12);

async function login(username: string) {
  mockLoginAs(null);
  const router = renderAt('/login?next=%2Fportfolio');
  fireEvent.change(await screen.findByLabelText('用户名'), { target: { value: username } });
  fireEvent.change(screen.getByLabelText('密码'), { target: { value: username === 'wrong' ? 'short' : PW } });
  fireEvent.click(screen.getByRole('button', { name: /登\s*录/ }));
  return router;
}

describe('登录与账号状态', () => {
  it('用户名或密码错误 → 中文提示，不跳转', async () => {
    const router = await login('wrong');
    expect(await screen.findByTestId('login-error')).toHaveTextContent('用户名或密码不正确');
    expect(router.state.location.pathname).toBe('/login');
  });
  it('账号临时锁定 → 显示剩余时长', async () => {
    await login('locked_user');
    expect(await screen.findByTestId('login-error')).toHaveTextContent(/临时锁定/);
  });
  it('待审核账号 → /account-status?status=pending', async () => {
    const router = await login('pending_user');
    await waitFor(() => expect(router.state.location.pathname).toBe('/account-status'));
    expect(new URLSearchParams(router.state.location.search).get('status')).toBe('pending');
  });
  it('已开通用户登录 → 回到 next', async () => {
    const router = await login('demo_user');
    await waitFor(() => expect(router.state.location.pathname).toBe('/portfolio'));
  });
  it('没有画像的新用户登录 → 也直接回到 next（v0.2.5 无开通引导）', async () => {
    const router = await login('new_user');
    await waitFor(() => expect(router.state.location.pathname).toBe('/portfolio'));
  });
});

describe('用户审核（管理员）', () => {
  it('驳回必须填理由；填写后状态更新', async () => {
    mockLoginAs('admin');
    renderAt('/admin/users');
    fireEvent.click(await screen.findByTestId('act-rejected-pending_user'));
    const dialog = await screen.findByRole('dialog');
    const ok = within(dialog).getByRole('button', { name: /确认驳回/ });
    expect(ok).toBeDisabled();
    fireEvent.change(within(dialog).getByTestId('admin-reason'), { target: { value: '申请说明不完整（示例）' } });
    expect(ok).toBeEnabled();
    fireEvent.click(ok);
    await waitFor(() => expect(screen.queryByTestId('act-rejected-pending_user')).toBeNull());
  });
  it('普通用户访问 /admin/users → 404', async () => {
    renderAt('/admin/users');
    expect(await screen.findByTestId('not-found')).toBeInTheDocument();
  });
});

describe('持仓与对账', () => {
  it('旧详情只有核对时间且缺资料时，不推断快照截止或上传状态', async () => {
    server.use(http.get('*/reconciliation', () => HttpResponse.json({
      status: 'not_imported', as_of: '2026-10-21T01:45:00Z', items: [],
    })));
    renderAt('/portfolio?tab=reconciliation');
    const tab = await screen.findByTestId('recon-tab');
    expect(tab).toHaveTextContent('核对时间 2026-10-21 09:45');
    expect(tab).toHaveTextContent('券商快照截止时间未知');
    expect(tab).toHaveTextContent('缺少可对账的资料');
    expect(tab).not.toHaveTextContent(/尚未导入|还没有导入/);
  });
  it('只有不可核项时展示快照时刻与缺因，不展示现金差异建议', async () => {
    server.use(http.get('*/reconciliation', () => HttpResponse.json({
      status: 'not_imported', as_of: '2026-10-21T01:45:00Z', items: [],
      snapshot_as_of: '2026-10-20T07:00:00Z',
      unverified_items: [{ kind: 'cash_gap', security_code: null, name: null, note: '末笔成交缺少余额' }],
    })));
    renderAt('/portfolio?tab=reconciliation');
    const tab = await screen.findByTestId('recon-tab');
    expect(tab).toHaveTextContent('券商快照截至 2026-10-20 15:00');
    expect(tab).toHaveTextContent('核对时间 2026-10-21 09:45');
    expect(tab).toHaveTextContent('末笔成交缺少余额');
    expect(tab).not.toHaveTextContent(/尚未导入|没有差异|补.*流水/);
  });
  it('对账页显示“分红计入摊薄成本”口径说明与差异项', async () => {
    renderAt('/portfolio?tab=reconciliation');
    expect(await screen.findByTestId('diluted-cost-note')).toHaveTextContent(DILUTED_COST_NOTE.slice(0, 20));
    expect(screen.getByTestId('recon-tab')).toBeInTheDocument();
  });
  it('成交页：作废成交带“已作废”标记', async () => {
    renderAt('/portfolio?tab=trades');
    expect(await screen.findByTestId('trades-tab')).toBeInTheDocument();
    await waitFor(() => expect(document.querySelector('.row-voided')).not.toBeNull());
    expect(screen.getAllByText('已作废').length).toBeGreaterThan(0);
  });
});

describe('导入向导：上传 → 预览着色 → 确认 422 → 写入 → 撤销', () => {
  // jsdom 的 FormData/File 与 Node fetch（MSW 拦截）不兼容：测试里换成 Node 原生实现，组件代码不变
  beforeEach(async () => {
    const nodeForm = await new Response('a=1', { headers: { 'content-type': 'application/x-www-form-urlencoded' } }).formData();
    vi.stubGlobal('FormData', nodeForm.constructor);
    vi.stubGlobal('File', NodeFile);
    vi.stubGlobal('Blob', NodeBlob);
  });
  afterEach(() => vi.unstubAllGlobals());
  const mkFile = (parts: string[], name: string) => new NodeFile(parts, name, { type: 'text/plain' }) as unknown as File;
  it('已写入快照而对账材料不足，完成页只说未完成对账', async () => {
    server.use(http.post('*/imports/:id/confirm', ({ params }) => {
      state.batches.find((b) => b.batch_id === params.id)!.status = 'committed';
      return HttpResponse.json({
        status: 'committed', written: { trades: 0, events: 0, snapshot_positions: 1, cash_movements: 0 },
        reconciliation: { status: 'not_imported', diff_count: 0 },
      });
    }));
    renderAt('/portfolio/import?kind=positions');
    await screen.findByTestId('import-upload');
    fireEvent.change(document.querySelector('input[type="file"]')!, {
      target: { files: [mkFile(['示例列A\t示例列B\n'], 'tdx_positions_示例.txt')] },
    });
    await waitFor(() => expect(screen.getByTestId('upload-submit')).toBeEnabled());
    fireEvent.click(screen.getByTestId('upload-submit'));
    fireEvent.click(await screen.findByTestId('confirm-import', {}, { timeout: 5000 }));
    const done = await screen.findByTestId('import-done');
    expect(done).toHaveTextContent('快照持仓 1 条');
    expect(done).toHaveTextContent('未完成对账');
    expect(done).not.toHaveTextContent('未导入');
  });
  it('完整流程', async () => {
    const router = renderAt('/portfolio/import?kind=trades');
    await screen.findByTestId('import-upload');
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const file = mkFile(['示例列A\t示例列B\n20261026\t09:35:12\n'], 'trades_20261031.txt');
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() => expect(screen.getByTestId('upload-submit')).toBeEnabled());
    fireEvent.click(screen.getByTestId('upload-submit'));
    await waitFor(() => expect(router.state.location.pathname).toMatch(/^\/portfolio\/import\/.+/));
    await screen.findByTestId('confirm-panel', {}, { timeout: 5000 });

    // 预览行按提示码着色：错误 / 需处理 / 跳过 / 仅提示 四种都出现，并有图例
    const table = screen.getByTestId('rows-table');
    await waitFor(() => expect(table.querySelector('.imp-error')).not.toBeNull());
    for (const cls of ['imp-error', 'imp-action', 'imp-skip', 'imp-info']) expect(table.querySelector(`.${cls}`)).not.toBeNull();
    expect(screen.getByTestId('tone-legend')).toBeInTheDocument();
    expect(screen.getByTestId('needs-action')).toBeInTheDocument();

    // 全部写入 → 有错误行被拒
    fireEvent.click(screen.getByRole('radio', { name: /全部写入/ }));
    fireEvent.click(screen.getByTestId('confirm-import'));
    expect(await screen.findByTestId('confirm-error')).toHaveTextContent(IMPORT_422_TEXT.IMPORT_ROW_ERRORS.slice(0, 6));
    // 只写入有效行 → 需处理警告未确认被拒
    fireEvent.click(screen.getByRole('radio', { name: /只写入有效行/ }));
    fireEvent.click(screen.getByTestId('confirm-import'));
    expect(await screen.findByTestId('confirm-error')).toHaveTextContent(IMPORT_422_TEXT.IMPORT_WARNINGS_UNACKNOWLEDGED.slice(0, 6));
    // 接受默认处理 → 写入成功
    fireEvent.click(screen.getByTestId('ack-warnings'));
    fireEvent.click(screen.getByTestId('confirm-import'));
    expect(await screen.findByTestId('import-done')).toHaveTextContent('已写入');

    // 撤销
    fireEvent.click(screen.getByTestId('revert-batch'));
    fireEvent.click(await screen.findByRole('button', { name: /^撤\s*销$/ }));
    expect(await screen.findByTestId('import-reverted', {}, { timeout: 5000 })).toBeInTheDocument();
  }, 20000);

  it('上传非 .txt/.csv → 422 文件级错误列表，不创建批次', async () => {
    const router = renderAt('/portfolio/import?kind=trades');
    await screen.findByTestId('import-upload');
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [mkFile(['x'], 'a.xlsx')] } });
    await waitFor(() => expect(screen.getByTestId('upload-submit')).toBeEnabled());
    fireEvent.click(screen.getByTestId('upload-submit'));
    expect(await screen.findByTestId('upload-file-errors')).toHaveTextContent('文件类型不支持');
    expect(router.state.location.pathname).toBe('/portfolio/import');
  });
});

describe('T-F20（T-B66）导入文件类型', () => {
  beforeEach(async () => {
    const nodeForm = await new Response('a=1', { headers: { 'content-type': 'application/x-www-form-urlencoded' } }).formData();
    vi.stubGlobal('FormData', nodeForm.constructor);
    vi.stubGlobal('File', NodeFile);
    vi.stubGlobal('Blob', NodeBlob);
  });
  afterEach(() => vi.unstubAllGlobals());
  const pick = (name: string) => fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement,
    { target: { files: [new NodeFile(['示例列A\t示例列B\n'], name, { type: 'text/plain' }) as unknown as File] } });

  it('混合入口不默认类型：未选文件类型时不能上传', async () => {
    renderAt('/portfolio/import');
    await screen.findByTestId('import-upload');
    pick('trades_20261031.txt');
    expect(screen.getByTestId('upload-submit')).toBeDisabled();
    fireEvent.click(screen.getByText('交割单 / 成交明细'));
    await waitFor(() => expect(screen.getByTestId('upload-submit')).toBeEnabled());
  });

  it('持仓文件按交割单上传 → 提示按持仓重新上传，一键入口带 kind=positions；解析器下拉只有同类型', async () => {
    const router = renderAt('/portfolio/import?kind=trades');
    await screen.findByTestId('import-upload');
    pick('tdx_positions_示例.txt');
    await waitFor(() => expect(screen.getByTestId('upload-submit')).toBeEnabled());
    fireEvent.click(screen.getByTestId('upload-submit'));
    const hint = await screen.findByTestId('kind-mismatch', {}, { timeout: 5000 });
    expect(hint).toHaveTextContent('这是持仓文件，请按持仓重新上传');
    const sel = within(screen.getByTestId('options-form')).getByTestId('parser-select');
    fireEvent.mouseDown(sel.querySelector('.ant-select-selector') ?? sel);
    await waitFor(() => expect(document.querySelectorAll('.ant-select-item-option').length).toBeGreaterThan(0));
    const opts = [...document.querySelectorAll('.ant-select-item-option')].map((o) => o.textContent ?? '');
    expect(opts.some((t) => t.includes('tdx_trades_v1'))).toBe(true);
    expect(opts.some((t) => t.includes('tdx_positions_v1'))).toBe(false);
    fireEvent.click(screen.getByTestId('kind-reupload'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/portfolio/import'));
    expect(new URLSearchParams(router.state.location.search).get('kind')).toBe('positions');
  });

  it('otherKindHint：只认另一类候选；同类或混合候选不提示', async () => {
    const { otherKindHint } = await import('../lib/importKind');
    const f = (params: Record<string, unknown>) => [{ code: 'IMPORT_UNRECOGNIZED_FORMAT', params }] as never;
    expect(otherKindHint({ kind: 'positions', file_findings: f({ candidates: 'tdx_trades_v1', candidate_ids: ['tdx_trades_v1'] }) })).toBe('trades');
    expect(otherKindHint({ kind: 'trades', file_findings: f({ candidates: 'tdx_positions_v1' }) })).toBe('positions');
    expect(otherKindHint({ kind: 'trades', file_findings: f({ candidates: 'tdx_trades_v1、tdx_positions_v1' }) })).toBeNull();
    expect(otherKindHint({ kind: 'trades', file_findings: f({ candidates: '无', candidate_ids: [] }) })).toBeNull();
  });
});
