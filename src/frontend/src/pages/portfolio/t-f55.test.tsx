import { Blob as NodeBlob, File as NodeFile } from 'node:buffer';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import type { ImportBatch, ImportPreviewRow, ImportRow } from '../../api/accountTypes';
import { errorBody } from '../../mocks/handlerUtils';
import { ACCOUNT_ID, uid } from '../../mocks/fixtures';
import { server } from '../../mocks/server';
import { computeStats, emptyStats, finding, publicBatch, SECOND_ACCOUNT_ID, state } from '../../mocks/session';
import { ImportWizardPage } from './ImportWizardPage';

const ROWS = '/api/v1/imports/:id/rows';
const BATCH = '/api/v1/imports/:id';
const IMPORTS = '/api/v1/imports';

function seed(count = 201) {
  const batch = state.batches[0];
  const template = batch.rows_data[0];
  batch.status = 'previewed';
  batch.committed_at = null;
  batch.file_findings = [];
  batch.rows_data = Array.from({ length: count }, (_, i): ImportRow => ({
    ...template, row_no: i + 1, status: 'ok', findings: [], raw_masked: `掩码示例行 ${i + 1}`,
  }));
  batch.stats = computeStats(batch);
  return batch;
}

function mount(batchId: string, search?: string) {
  // 直接挂载现有页面，避免其他页面与懒加载初始化影响定向测试。
  const client = makeQueryClient(true);
  const router = createMemoryRouter([
    { path: '/portfolio/import', element: <ImportWizardPage /> },
    { path: '/portfolio/import/:batchId', element: <ImportWizardPage /> },
    { path: '/portfolio', element: <div>导入记录</div> },
  ], { initialEntries: [search === undefined ? `/portfolio/import/${batchId}` : `/portfolio/import${search}`] });
  render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
  return router;
}

describe('按批次类型展示预览明细', () => {
  it.each([false, true])('持仓快照的数量、价格、市值和批次时点（推定=%s）', async (assumed) => {
    const b = seed(3);
    const stamp = '2026-03-02T15:04:00+08:00';
    const position = {
      security_code: '600000.SH', name: '虚构标的', qty: '200', sellable_qty: '100',
      cost_price: '11.2500', last_price: '12.5000', market_value: '2500.00', pnl: null, pnl_pct: null,
    };
    const values = [
      position,
      { ...position, qty: '0', cost_price: '0.0000', last_price: '0.0000', market_value: '0.00' },
      { ...position, cost_price: null, last_price: null, market_value: null },
    ];
    server.use(
      http.get(BATCH, () => HttpResponse.json({
        ...publicBatch(b), kind: 'positions', snapshot_as_of: assumed ? null : stamp,
        file_findings: assumed ? [finding('IMPORT_SNAPSHOT_AS_OF_ASSUMED', { params: { as_of: stamp } })] : [],
      })),
      http.get(ROWS, () => HttpResponse.json({
        items: values.map((normalized, i) => ({ ...b.rows_data[i], kind: 'snapshot_position', normalized })),
        next_cursor: null,
      })),
    );
    mount(b.batch_id);
    const table = within(await screen.findByTestId('rows-table'));
    const labels = ['持仓数量', '成本价', '现价', '市值'];
    const headers = table.getAllByRole('columnheader').map(cell => cell.textContent);
    const cols = labels.map(label => headers.indexOf(label));
    expect(headers).toEqual(expect.arrayContaining(labels));
    expect(headers).not.toContain('日期');
    const rows = await table.findAllByRole('row', { name: /虚构标的/ });
    const displayed = rows.map(row => cols.map(i => within(row).getAllByRole('cell')[i].textContent));
    expect(displayed).toEqual([
      ['200', '11.2500', '12.5000', '2500.00'],
      ['0', '0.0000', '0.0000', '0.00'],
      ['200', '—', '—', '—'],
    ]);
    const batchTime = within(screen.getByTestId('detect-panel'));
    expect(batchTime.getByText(assumed ? '2026-03-02 15:04（推定）' : '2026-03-02 15:04')).toBeVisible();
  });

  it('交割单保留成交列及对应数值', async () => {
    const b = seed(1);
    const normalized = {
      ...b.rows_data[0].normalized!, trade_date: '2026-03-02', trade_time: '10:05:00',
      qty: '300', price: '12.345', amount: '3703.50',
    };
    server.use(http.get(ROWS, () => HttpResponse.json({
      items: [{ ...b.rows_data[0], kind: 'trade', normalized }], next_cursor: null,
    })));
    mount(b.batch_id);
    const table = within(await screen.findByTestId('rows-table'));
    expect(await table.findByText('2026-03-02 10:05:00')).toBeVisible();
    for (const label of ['业务', '数量', '价格', '金额']) expect(table.getByRole('columnheader', { name: label })).toBeVisible();
    expect(table.getByText('12.345')).toBeVisible();
    expect(table.getByText('300')).toBeVisible();
    expect(table.getByText('3704')).toBeVisible();
  });
});

describe('T-F55 导入预览服务端分页', () => {
  it.each([
    ['not_a_status', 'not_a_dedup', 'not_a_side'],
    ['__proto__', '__proto__', '__proto__'],
    ['constructor', 'constructor', 'constructor'],
  ])('异常枚举 %s / %s / %s 不崩溃，显示中性未知标签', async (status, dedup_status, side) => {
    const b = seed(1);
    const row = b.rows_data[0];
    server.use(http.get(ROWS, () => HttpResponse.json({
      items: [{ ...row, status, dedup_status, normalized: { ...row.normalized, side } }], next_cursor: null,
    })));
    mount(b.batch_id);
    const table = await screen.findByTestId('rows-table');
    const tags = await within(table).findAllByText('未知');
    expect(tags).toHaveLength(3);
    for (const tag of tags) {
      expect(tag).toHaveClass('ant-tag');
      expect(tag.className).not.toMatch(/ant-tag-(?:has-color|red|green|gold|orange|blue|purple|processing|success|warning|error|default)\b/);
      expect(tag.style.color).toBe('');
      expect(tag.style.backgroundColor).toBe('');
    }
    expect(screen.getByTestId('confirm-panel')).toBeInTheDocument();
    expect(screen.queryByText('Unexpected Application Error!')).not.toBeInTheDocument();
  });

  it('未知及原型键处理选项不崩溃，均显示未知字符串', async () => {
    const b = seed(1);
    const f = finding('IMPORT_UNKNOWN_SECURITY', { row_no: 1, params: { code: '110001.SH' } });
    f.resolution_choices = ['not_a_choice', '__proto__', 'constructor'];
    f.default_resolution = '__proto__';
    b.rows_data[0] = { ...b.rows_data[0], status: 'warning', findings: [f] };
    mount(b.batch_id);
    const item = await screen.findByTestId(`finding-${f.id}`);
    const choices = within(item).getAllByRole('radio');
    expect(choices).toHaveLength(3);
    for (const choice of choices) expect(choice).toHaveAccessibleName(/^未知/);
    expect(within(item).getAllByText('未知')).toHaveLength(3);
    expect(screen.getByTestId('confirm-panel')).toBeInTheDocument();
    expect(screen.queryByText('Unexpected Application Error!')).not.toBeInTheDocument();
  });

  it('200 行之后的警告可加载、逐项处理，已取的预览行保留', async () => {
    const b = seed();
    const f = finding('IMPORT_UNKNOWN_SECURITY', { row_no: 201, params: { code: '110001.SH' } });
    b.rows_data[200] = { ...b.rows_data[200], status: 'warning', findings: [f] };
    b.stats = computeStats(b);
    mount(b.batch_id);
    await screen.findByTestId('import-rows-pager-more');
    expect(screen.getByTestId('rows-table')).toHaveTextContent('掩码示例行 1');
    expect(screen.getByTestId('needs-action')).toHaveTextContent('后续行可能含需处理的警告');
    expect(screen.queryByTestId(`finding-${f.id}`)).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('import-action-rows-pager-more'));
    const item = await screen.findByTestId(`finding-${f.id}`);
    expect(item).toHaveTextContent('第 201 行');
    expect(screen.getByTestId('import-rows-pager-end')).toHaveTextContent('全部 201 行');
    // 默认筛选时，表格与警告检查共用同一份分页缓存。
    expect(screen.getByTestId('rows-table')).toHaveTextContent('掩码示例行 1');
    fireEvent.click(screen.getByTitle('5'));
    expect(screen.getByTestId('rows-table')).toHaveTextContent('掩码示例行 201');
    fireEvent.click(within(item).getByTestId(`resolve-${f.id}`));
    await waitFor(() => expect(screen.getByTestId(`finding-${f.id}`)).toHaveTextContent('已处理：'));
    expect(b.rows_data[200].findings[0].resolution?.choice).toBe(f.default_resolution);
    expect(screen.getByTestId('import-rows-pager-end')).toHaveTextContent('全部 201 行');
  });

  it('后续页使用原样游标；失败保留内容，重试成功后不再显示加载更多', async () => {
    const b = seed();
    const cursors: (string | null)[] = [];
    let failed = false;
    server.use(http.get(ROWS, ({ request }) => {
      const url = new URL(request.url);
      expect(url.searchParams.get('limit')).toBe('200');
      const cursor = url.searchParams.get('cursor');
      cursors.push(cursor);
      if (!cursor) return HttpResponse.json({ items: b.rows_data.slice(0, 200), next_cursor: 'opaque+/=201' });
      if (!failed) {
        failed = true;
        return HttpResponse.json(errorBody('HTTP_ERROR', '预览暂不可用'), { status: 503 });
      }
      return HttpResponse.json({ items: b.rows_data.slice(200), next_cursor: null });
    }));
    mount(b.batch_id);
    fireEvent.click(await screen.findByTestId('import-rows-pager-more'));
    const pager = screen.getByTestId('import-rows-pager');
    expect(await within(pager).findByRole('alert')).toHaveTextContent('下一页加载失败');
    expect(screen.getByTestId('rows-table')).toHaveTextContent('掩码示例行 1');
    fireEvent.click(within(pager).getByRole('button', { name: /重\s*试/ }));
    expect(await screen.findByTestId('import-rows-pager-end')).toHaveTextContent('全部 201 行');
    expect(cursors).toEqual([null, 'opaque+/=201', 'opaque+/=201']);
    expect(screen.queryByTestId('import-rows-pager-more')).not.toBeInTheDocument();
  });

  it('切换筛选不复用旧游标；筛选列表与未筛选警告可分别加载', async () => {
    const b = seed();
    const f = finding('IMPORT_UNKNOWN_SECURITY', { row_no: 201, params: { code: '110001.SH' } });
    b.rows_data[200] = { ...b.rows_data[200], status: 'warning', findings: [f] };
    const requests: URL[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.url.includes('/rows')) requests.push(new URL(request.url));
    });
    try {
      mount(b.batch_id);
      await screen.findByTestId('import-rows-pager-more');
      fireEvent.mouseDown(within(screen.getByTestId('filter-status')).getByRole('combobox'));
      fireEvent.click(await screen.findByText('警告', { selector: '.ant-select-item-option-content' }));
      expect(await screen.findByTestId('import-rows-pager-end')).toHaveTextContent('全部 1 行');
      expect(screen.getByTestId('rows-table')).toHaveTextContent('掩码示例行 201');
      expect(screen.getByTestId('rows-table')).not.toHaveTextContent('掩码示例行 1');
      expect(requests.filter((u) => u.searchParams.get('status') === 'warning').map((u) => u.searchParams.get('cursor'))).toEqual([null]);
      // 当前筛选只读 warning；独立的未筛选检查仍能取第 201 行并给处理入口。
      expect(screen.queryByTestId(`finding-${f.id}`)).not.toBeInTheDocument();
      fireEvent.click(screen.getByTestId('import-action-rows-pager-more'));
      expect(await screen.findByTestId(`finding-${f.id}`)).toHaveTextContent('第 201 行');
      const last = requests.at(-1)!;
      expect(last.searchParams.get('status')).toBeNull();
      expect(last.searchParams.get('cursor')).toBe('200');
      expect(screen.getByTestId('import-rows-pager-end')).toHaveTextContent('全部 1 行');
    } finally {
      server.events.removeAllListeners('request:start');
    }
  });

  it('空预览显示空态，不显示分页或待处理警告', async () => {
    const b = seed(0);
    mount(b.batch_id);
    const table = await screen.findByTestId('rows-table');
    expect(await within(table).findByText('没有符合条件的行')).toBeInTheDocument();
    expect(screen.queryByTestId('import-rows-pager')).not.toBeInTheDocument();
    expect(screen.queryByTestId('import-rows-pager-end')).not.toBeInTheDocument();
    expect(screen.queryByTestId('needs-action')).not.toBeInTheDocument();
  });

  it('首屏读取失败显示错误，不把失败当作已显示全部', async () => {
    const b = seed();
    server.use(http.get(ROWS, () => HttpResponse.json(errorBody('HTTP_ERROR', '预览读取失败'), { status: 500 })));
    mount(b.batch_id);
    expect((await screen.findAllByText(/服务暂时不可用/)).length).toBeGreaterThan(0);
    expect(screen.queryByTestId('import-rows-pager-end')).not.toBeInTheDocument();
    expect(screen.queryByTestId('import-action-rows-pager-end')).not.toBeInTheDocument();
  });

  it('切换批次从新批次第一页开始，保留每个批次的独立缓存', async () => {
    const b = seed();
    const other = { ...b, batch_id: uid(825), rows_data: [{ ...b.rows_data[0], raw_masked: '另一个批次的掩码行' }] };
    state.batches.push(other);
    const router = mount(b.batch_id);
    fireEvent.click(await screen.findByTestId('import-rows-pager-more'));
    await screen.findByTestId('import-rows-pager-end');
    await act(() => router.navigate(`/portfolio/import/${other.batch_id}`));
    expect(await screen.findByTestId('import-rows-pager-end')).toHaveTextContent('全部 1 行');
    expect(screen.getByTestId('rows-table')).toHaveTextContent('另一个批次的掩码行');
    expect(screen.getByTestId('rows-table')).not.toHaveTextContent('掩码示例行 1');
  });

  it.each(['failed', 'discarded'] as const)('%s 批次不请求预览行，也不显示分页', async (status) => {
    const b = seed();
    b.status = status;
    const readRows = vi.fn();
    server.use(http.get(ROWS, () => { readRows(); return HttpResponse.json({ items: [], next_cursor: null }); }));
    mount(b.batch_id);
    await screen.findByTestId(status === 'failed' ? 'detect-panel' : 'import-discarded');
    expect(readRows).not.toHaveBeenCalled();
    expect(screen.queryByTestId('rows-table')).not.toBeInTheDocument();
    expect(screen.queryByTestId('import-rows-pager')).not.toBeInTheDocument();
  });
});

const from = '2026-03-02';
const to = '2026-03-04';
const batchId = uid(525);
const range = { from, to, source: 'declared' } as const;
const csv = '发生日期,业务名称,发生金额\n2026-03-02,银行转证券,100.00\n';

function cashBatch(overrides: Partial<ImportBatch> = {}): ImportBatch {
  return {
    ...publicBatch(seed(0)), batch_id: batchId, account_id: SECOND_ACCOUNT_ID, kind: 'cash_movements',
    parser_id: 'cash_movements_csv_v1', coverage: range, detected_columns: [], mapping: null, ...overrides,
  };
}

function trackUpload(reply: () => Response) {
  const uploads: FormData[] = [];
  server.use(http.post(IMPORTS, async ({ request }) => {
    uploads.push(await request.formData());
    return reply();
  }));
  return uploads;
}

const uploaded = () => HttpResponse.json({ batch_id: batchId, status: 'uploaded', file_findings: [] }, { status: 201 });

async function selectFile() {
  const dragger = screen.getByText('把 .txt / .csv 文件拖到这里，或点击选择');
  fireEvent.drop(dragger, { dataTransfer: { files: [new File([csv], '虚构导入.csv', { type: 'text/csv' })], types: ['Files'] } });
  await waitFor(() => expect(screen.getByTestId('upload-submit')).toBeEnabled());
}

function enterDate(input: HTMLElement, value: string) {
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value } });
  fireEvent.keyDown(input, { key: 'Enter', code: 'Enter', keyCode: 13 });
  fireEvent.keyUp(input, { key: 'Enter', code: 'Enter', keyCode: 13 });
}

function confirmSuccess(count: number) {
  return HttpResponse.json({
    status: 'committed',
    written: { trades: 0, events: 0, snapshot_positions: 0, cash_movements: count },
    reconciliation: null,
  });
}

function trackConfirm(reply: (attempt: number) => Response) {
  const calls: { body: unknown; key: string | null }[] = [];
  server.use(http.post(`${BATCH}/confirm`, async ({ request }) => {
    calls.push({ body: await request.json(), key: request.headers.get('Idempotency-Key') });
    return reply(calls.length);
  }));
  return calls;
}

function showBatch(batch: ImportBatch) {
  server.use(
    http.get(BATCH, () => HttpResponse.json(batch)),
    http.get(ROWS, () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  return mount(batch.batch_id);
}

function reparseWithDelayedBatchRead(reply: Response, fileFindings: ImportBatch['file_findings'] = []) {
  const b = cashBatch({ coverage: { ...range, source: 'inferred' }, file_findings: fileFindings });
  let putReceived = false;
  let releaseRead: (batch: ImportBatch | null) => void = () => {};
  const refreshedBatch = new Promise<ImportBatch | null>((resolve) => { releaseRead = resolve; });
  const readAfterPut = vi.fn();
  const router = showBatch(b);
  server.use(
    http.put(`${BATCH}/options`, () => {
      putReceived = true;
      return reply;
    }),
    http.get(BATCH, async () => {
      if (!putReceived) return HttpResponse.json(b);
      readAfterPut();
      const refreshed = await refreshedBatch;
      return refreshed ? HttpResponse.json(refreshed) : HttpResponse.error();
    }),
  );
  return { b, readAfterPut, releaseRead, router };
}

async function reparseAfterAcknowledgingCoverage() {
  fireEvent.click(await screen.findByTestId('ack-coverage'));
  expect(screen.getByTestId('confirm-import')).toBeEnabled();
  fireEvent.click(screen.getByText('调整编码 / 解析器 / 覆盖区间后重新解析'));
  fireEvent.click(screen.getByTestId('reparse'));
}

describe('三类导入共用的编码选项（虚构夹具）', () => {
  it.each([
    ['cash_movements', 'cash_movements_csv_v1', 'GBK', 'gbk'],
    ['positions', 'tdx_positions_v1', 'GB18030', 'gb18030'],
    ['trades', 'tdx_trades_v1', 'UTF-8', 'utf-8'],
    ['trades', 'tdx_trades_v1', 'UTF-8-SIG', 'utf-8-sig'],
    ['cash_movements', 'cash_movements_csv_v1', null, null],
  ] as const)('%s 选用 %s 解析器时，编码 %s 提交为 %s', async (kind, parser_id, label, encoding_override) => {
    const b = cashBatch({
      kind, parser_id, status: 'failed', coverage: kind === 'cash_movements' ? range : null,
      encoding_override: label ? null : 'UTF-16',
    });
    const options: unknown[] = [];
    server.use(http.put(`${BATCH}/options`, async ({ request }) => {
      options.push(await request.json());
      b.status = 'parsing';
      return HttpResponse.json({ status: 'parsing' }, { status: 202 });
    }));
    showBatch(b);
    fireEvent.mouseDown(await screen.findByRole('combobox', { name: '编码' }));
    await screen.findByRole('listbox');
    expect(screen.queryByText('UTF-16', { selector: '.ant-select-item-option-content' })).not.toBeInTheDocument();
    if (label) fireEvent.click(screen.getByText(label, { selector: '.ant-select-item-option-content' }));
    fireEvent.click(screen.getByTestId('reparse'));
    await waitFor(() => expect(screen.getByTestId('batch-status')).toHaveTextContent('解析中'));
    expect(options).toEqual([expect.objectContaining({ encoding_override, parser_id })]);
  });
});

describe('资金流水逐入口验收（虚构夹具）', () => {
  beforeEach(async () => {
    // 与 fetch 的 FormData 实现配套，避免 jsdom File 无法序列化 multipart。
    const nodeForm = await new Response('a=1', { headers: { 'content-type': 'application/x-www-form-urlencoded' } }).formData();
    vi.stubGlobal('FormData', nodeForm.constructor);
    vi.stubGlobal('File', NodeFile);
    vi.stubGlobal('Blob', NodeBlob);
  });
  afterEach(() => vi.unstubAllGlobals());

  it('选择资金流水并上传成对覆盖，轮询后展示账户、区间、明细、分页和提示处理', async () => {
    const duplicate = finding('IMPORT_DUPLICATE_IN_DB', { row_no: 2, params: { batch_id: uid(524) } });
    duplicate.resolution_choices = [];
    const action = finding('IMPORT_ENCODING_LOW_CONFIDENCE', { params: { encoding: 'utf-8', confidence: 0.6 } });
    const batch = cashBatch({ file_findings: [action], stats: { ...emptyStats(), rows: 2, warning: 1, ok: 1, duplicate_in_db: 1 } });
    const first: ImportPreviewRow = {
      row_no: 2, kind: 'cash_movement', status: 'warning', dedup_status: 'duplicate_in_db', findings: [duplicate],
      raw_masked: '仅掩码字段',
      normalized: { occurred_on: from, occurred_time: '09:05:00', kind: 'deposit', amount: '12345678901234.1234', balance_after: '12345678901240.5678', biz_type_raw: '银行转证券' },
    };
    const second: ImportPreviewRow = {
      ...first, row_no: 3, status: 'ok', dedup_status: 'new', findings: [],
      raw_masked: '第二页掩码字段',
      normalized: { occurred_on: to, occurred_time: null, kind: 'withdraw', amount: '0.10', balance_after: null, biz_type_raw: '证券转银行' },
    };
    const polls: number[] = [];
    const cursors: (string | null)[] = [];
    const resolutions: unknown[] = [];
    const uploads = trackUpload(uploaded);
    server.use(
      http.get(BATCH, () => {
        polls.push(performance.now());
        const status = polls.length === 1 ? 'uploaded' : polls.length === 2 ? 'parsing' : 'previewed';
        return HttpResponse.json({ ...batch, status });
      }),
      http.get(ROWS, ({ request }) => {
        const cursor = new URL(request.url).searchParams.get('cursor');
        cursors.push(cursor);
        const row = cursor ? second : first;
        return HttpResponse.json({ items: [{ ...row, raw: '不应展示的虚构字段' }], next_cursor: cursor ? null : 'cash+/=2' });
      }),
      http.post(`${BATCH}/findings/:findingId/resolve`, async ({ request, params }) => {
        resolutions.push([params.findingId, await request.json()]);
        return HttpResponse.json(action);
      }),
    );
    const router = mount(batchId, `?account_id=${SECOND_ACCOUNT_ID}`);
    const kind = await screen.findByRole('radio', { name: '资金流水' });
    expect(kind).not.toBeChecked();
    fireEvent.click(kind);
    const start = await screen.findByLabelText('覆盖起始日');
    expect(screen.queryByText(/持仓快照时间/)).not.toBeInTheDocument();
    await selectFile();
    enterDate(start, from);
    fireEvent.click(screen.getByTestId('upload-submit'));
    expect(await screen.findByText('请同时填写覆盖起始日和结束日')).toBeInTheDocument();
    expect(uploads).toHaveLength(0);
    enterDate(screen.getByLabelText('覆盖结束日'), to);
    fireEvent.click(screen.getByTestId('upload-submit'));
    expect(await screen.findByRole('heading', { name: '资金流水' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(`/portfolio/import/${batchId}`);
    expect(Object.fromEntries(uploads[0].entries())).toEqual({
      file: expect.objectContaining({ name: '虚构导入.csv', size: new TextEncoder().encode(csv).byteLength }),
      account_id: SECOND_ACCOUNT_ID, kind: 'cash_movements', coverage_from: from, coverage_to: to,
    });
    const details = screen.getByTestId('cash-batch-details');
    for (const t of ['备用账户（示例）', from, to, '声明']) expect(within(details).getByText(t)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('batch-status')).toHaveTextContent('解析中'), { timeout: 2000 });
    expect(cursors).toEqual([]);
    const more = await screen.findByTestId('import-rows-pager-more', {}, { timeout: 2500 });
    expect(polls[1] - polls[0]).toBeGreaterThanOrEqual(1000);
    expect(polls[2] - polls[1]).toBeGreaterThanOrEqual(1000);
    expect(screen.getByTestId('import-stats')).toHaveTextContent('跨批重复 1');
    const table = screen.getByTestId('rows-table');
    for (const t of [from, '09:05:00', '银证转入', '银行转证券', '12345678901234.1234', '12345678901240.5678', '仅掩码字段', '跨批重复，确认时写入本批副本']) {
      expect(within(table).getByText(t)).toBeInTheDocument();
    }
    expect(table).not.toHaveTextContent('不应展示的虚构字段');
    expect(within(table).queryByText(/账号/)).not.toBeInTheDocument();
    fireEvent.click(more);
    const secondRow = await within(table).findByRole('row', { name: /银证转出/ });
    expect(within(secondRow).getAllByText('—')).toHaveLength(2);
    expect(secondRow).toHaveTextContent('0.10');
    expect(cursors).toEqual([null, 'cash+/=2']);
    const item = within(screen.getByTestId('file-findings')).getByTestId(`finding-${action.id}`);
    fireEvent.click(within(item).getByTestId(`resolve-${action.id}`));
    await waitFor(() => expect(resolutions).toEqual([[action.id, { choice: action.default_resolution, reason: null }]]));
  }, 8000);

  it.each([
    ['cash_movements', '资金流水', null],
    ['trades', '交割单 / 成交明细', null],
    ['positions', '持仓快照', '2026-03-02 09:00'],
  ] as const)('预选 %s 可上传，只有持仓携带快照时间', async (kind, label, snapshot) => {
    const uploads = trackUpload(uploaded);
    server.use(http.get(BATCH, () => HttpResponse.json(cashBatch({ kind, coverage: null, status: 'failed' }))));
    mount(batchId, `?kind=${kind}`);
    expect(await screen.findByRole('radio', { name: label })).toBeChecked();
    if (snapshot) enterDate(await screen.findByLabelText(/持仓快照时间/), snapshot);
    await selectFile();
    fireEvent.click(screen.getByTestId('upload-submit'));
    await screen.findByTestId('import-batch');
    expect(Object.fromEntries(uploads[0])).toEqual({
      file: expect.objectContaining({ name: '虚构导入.csv' }), account_id: ACCOUNT_ID, kind,
      ...(snapshot ? { snapshot_as_of: '2026-03-02T09:00:00+08:00' } : {}),
    });
  });

  it('推断覆盖需单独确认，原请求重试复用幂等键，提交后展示资金流水计数', async () => {
    const b = cashBatch({ coverage: { ...range, source: 'inferred' } });
    const calls = trackConfirm((attempt) => {
      if (attempt === 1) return HttpResponse.json(errorBody('HTTP_ERROR', '虚构暂时错误'), { status: 503 });
      b.status = 'committed';
      return confirmSuccess(2);
    });
    showBatch(b);
    const box = await screen.findByRole('checkbox', { name: /确认推断覆盖区间.*2026-03-02.*2026-03-04/ });
    expect(within(screen.getByTestId('cash-batch-details')).getByText('推断')).toBeInTheDocument();
    const confirm = screen.getByTestId('confirm-import');
    expect(confirm).toBeDisabled();
    fireEvent.click(confirm);
    expect(calls).toEqual([]);
    fireEvent.click(box);
    fireEvent.click(confirm);
    expect(await within(screen.getByTestId('confirm-panel')).findByRole('alert')).toHaveTextContent('写入失败');
    fireEvent.click(confirm);
    expect(await screen.findByTestId('import-done')).toHaveTextContent('写入资金流水 2 条');
    expect(calls).toEqual(Array.from({ length: 2 }, () => ({
      body: { mode: 'all', acknowledge_warnings: false, acknowledge_coverage: true }, key: expect.any(String),
    })));
    expect(calls[1].key).toBe(calls[0].key);
    expect(screen.queryByText(/查看对账|对账结果/)).not.toBeInTheDocument();
  });

  it.each([
    ['inferred', '2026-03-06'],
    ['inferred', to],
    ['declared', '2026-03-06'],
  ] as const)('重解析时停用 %s 预览的确认，至 %s 的新推断区间须重新勾选', async (source, nextTo) => {
    const b = cashBatch({ coverage: { ...range, source } });
    let releaseOptions: () => void = () => {};
    let releasePreview: () => void = () => {};
    const optionsReply = new Promise<void>((resolve) => { releaseOptions = resolve; });
    const previewReply = new Promise<void>((resolve) => { releasePreview = resolve; });
    let reparsing = false;
    const calls = trackConfirm(() => {
      b.status = 'committed';
      return confirmSuccess(1);
    });
    showBatch(b);
    server.use(
      http.put(`${BATCH}/options`, async () => {
        b.coverage = { from, to: nextTo, source: 'inferred' };
        reparsing = true;
        await optionsReply;
        return HttpResponse.json({ status: 'parsing' }, { status: 202 });
      }),
      http.get(BATCH, async () => {
        if (reparsing) await previewReply;
        return HttpResponse.json(b);
      }),
    );

    try {
      const confirm = await screen.findByTestId('confirm-import');
      if (source === 'inferred') fireEvent.click(screen.getByTestId('ack-coverage'));
      expect(confirm).toBeEnabled();
      fireEvent.click(screen.getByText('调整编码 / 解析器 / 覆盖区间后重新解析'));
      fireEvent.click(screen.getByTestId('reparse'));
      await waitFor(() => {
        expect(reparsing).toBe(true);
        expect(confirm).toBeDisabled();
      });
      expect(screen.getByTestId('batch-status')).toHaveTextContent('待确认');
      expect(within(screen.getByTestId('cash-batch-details')).getByText(to)).toBeInTheDocument();
      if (source === 'inferred') expect(screen.getByTestId('ack-coverage')).toBeDisabled();
      fireEvent.click(confirm);

      releaseOptions();
      await waitFor(() => expect(screen.getByTestId('batch-status')).toHaveTextContent('解析中'));
      expect(screen.queryByTestId('confirm-import')).not.toBeInTheDocument();

      releasePreview();
      const box = await screen.findByRole('checkbox', { name: `确认推断覆盖区间（${from} 至 ${nextTo}）` });
      const newConfirm = screen.getByTestId('confirm-import');
      expect(box).not.toBeChecked();
      expect(newConfirm).toBeDisabled();
      expect(calls).toHaveLength(0);
      fireEvent.click(box);
      fireEvent.click(newConfirm);
      expect(await screen.findByTestId('import-done')).toHaveTextContent('写入资金流水 1 条');
      expect(calls.map(({ body }) => body)).toEqual([{ mode: 'all', acknowledge_warnings: false, acknowledge_coverage: true }]);
    } finally {
      releaseOptions();
      releasePreview();
    }
  });

  it('PUT 结果不明且批次 GET 未回或失败时，禁止重新勾选和确认', async () => {
    const calls = trackConfirm(() => confirmSuccess(1));
    const { b, readAfterPut, releaseRead, router } = reparseWithDelayedBatchRead(HttpResponse.error());
    try {
      await reparseAfterAcknowledgingCoverage();
      await waitFor(() => expect(readAfterPut).toHaveBeenCalled());
      expect(screen.getByTestId('batch-status')).toHaveTextContent('待确认');
      const box = screen.getByTestId('ack-coverage');
      const confirm = screen.getByTestId('confirm-import');
      expect(box).toBeDisabled();
      expect(confirm).toBeDisabled();
      fireEvent.click(box);
      fireEvent.click(confirm);

      await act(async () => { await router.navigate('/portfolio'); });
      await act(async () => { await router.navigate(`/portfolio/import/${batchId}`); });
      expect(screen.getByTestId('ack-coverage')).toBeDisabled();
      expect(screen.getByTestId('confirm-import')).toBeDisabled();
      releaseRead(null);
      await screen.findByText('加载失败：网络连接失败，请检查网络或稍后重试');
      expect(screen.queryByTestId('confirm-panel')).not.toBeInTheDocument();
      expect(calls).toEqual([]);
    } finally {
      releaseRead(b);
    }
  });

  it.each([
    ['结果不明', () => HttpResponse.error()],
    ['明确 4xx', () => HttpResponse.json(errorBody('VALIDATION_ERROR', '虚构解析选项无效'), { status: 422 })],
  ] as const)('PUT %s 后 GET 核实仍是旧预览，可重勾并确认原区间', async (_outcome, reply) => {
    const { b, readAfterPut, releaseRead } = reparseWithDelayedBatchRead(reply());
    const calls = trackConfirm(() => {
      b.status = 'committed';
      return confirmSuccess(1);
    });
    try {
      await reparseAfterAcknowledgingCoverage();
      await waitFor(() => expect(readAfterPut).toHaveBeenCalled());
      expect(screen.getByTestId('ack-coverage')).toBeDisabled();
      releaseRead(b);

      const box = screen.getByRole('checkbox', { name: `确认推断覆盖区间（${from} 至 ${to}）` });
      await waitFor(() => expect(box).toBeEnabled());
      expect(box).not.toBeChecked();
      const confirm = screen.getByTestId('confirm-import');
      expect(confirm).toBeDisabled();
      fireEvent.click(confirm);
      expect(calls).toEqual([]);
      fireEvent.click(box);
      fireEvent.click(confirm);
      expect(await screen.findByTestId('import-done')).toHaveTextContent('写入资金流水 1 条');
      expect(calls.map(({ body }) => body)).toEqual([{ mode: 'all', acknowledge_warnings: false, acknowledge_coverage: true }]);
    } finally {
      releaseRead(b);
    }
  });

  it('两次提示处理替换核实 GET，最后一次成功返回前不能重勾旧区间', async () => {
    const findings = ['IMPORT_ENCODING_LOW_CONFIDENCE', 'IMPORT_FORMAT_LOW_CONFIDENCE'].map((code) => finding(code));
    const { b, readAfterPut, releaseRead } = reparseWithDelayedBatchRead(HttpResponse.error(), findings);
    const calls = trackConfirm(() => confirmSuccess(1));
    server.use(http.post(`${BATCH}/findings/:findingId/resolve`, ({ params }) => HttpResponse.json(findings.find((f) => f.id === params.findingId))));
    try {
      await reparseAfterAcknowledgingCoverage();
      await waitFor(() => expect(readAfterPut).toHaveBeenCalledTimes(1));
      for (const [index, f] of findings.entries()) {
        fireEvent.click(screen.getByTestId(`resolve-${f.id}`));
        await waitFor(() => expect(readAfterPut).toHaveBeenCalledTimes(index + 2));
      }
      await screen.findByText(/重新解析失败/);
      const box = screen.getByRole('checkbox', { name: `确认推断覆盖区间（${from} 至 ${to}）` });
      const confirm = screen.getByTestId('confirm-import');
      fireEvent.click(box);
      fireEvent.click(confirm);
      expect(box).toBeDisabled();
      expect(box).not.toBeChecked();
      expect(confirm).toBeDisabled();

      releaseRead(b);
      await waitFor(() => expect(box).toBeEnabled());
      expect(confirm).toBeDisabled();
      fireEvent.click(box);
      expect(confirm).toBeEnabled();
      expect(calls).toEqual([]);
    } finally {
      releaseRead(b);
    }
  });

  it('PUT 结果不明后 GET 返回新预览，旧区间勾选不能用于确认', async () => {
    const calls = trackConfirm(() => confirmSuccess(1));
    const { b, readAfterPut, releaseRead } = reparseWithDelayedBatchRead(HttpResponse.error());
    const newTo = '2026-03-06';
    try {
      await reparseAfterAcknowledgingCoverage();
      await waitFor(() => expect(readAfterPut).toHaveBeenCalled());
      const oldBox = screen.getByRole('checkbox', { name: `确认推断覆盖区间（${from} 至 ${to}）` });
      fireEvent.click(oldBox);
      fireEvent.click(screen.getByTestId('confirm-import'));
      releaseRead({ ...b, coverage: { from, to: newTo, source: 'inferred' } });

      const newBox = await screen.findByRole('checkbox', { name: `确认推断覆盖区间（${from} 至 ${newTo}）` });
      expect(within(screen.getByTestId('cash-batch-details')).getByText(newTo)).toBeInTheDocument();
      expect(oldBox).not.toBeInTheDocument();
      await waitFor(() => expect(newBox).toBeEnabled());
      expect(newBox).not.toBeChecked();
      const confirm = screen.getByTestId('confirm-import');
      expect(confirm).toBeDisabled();
      fireEvent.click(confirm);
      expect(calls).toEqual([]);
    } finally {
      releaseRead(b);
    }
  });

  it('声明覆盖的仅表头批次提示警告，接受后成功写入零条', async () => {
    const b = cashBatch({ file_findings: [finding('IMPORT_NO_DATA_ROWS')] });
    const calls = trackConfirm((attempt) => {
      if (attempt === 1) return HttpResponse.json(errorBody('IMPORT_WARNINGS_UNACKNOWLEDGED', '请核对警告', { codes: ['IMPORT_NO_DATA_ROWS'] }), { status: 422 });
      b.status = 'committed';
      return confirmSuccess(0);
    });
    showBatch(b);
    expect(await screen.findByText(/只有表头，没有数据行/)).toBeInTheDocument();
    expect(screen.queryByTestId('ack-coverage')).not.toBeInTheDocument();
    const confirm = screen.getByTestId('confirm-import');
    fireEvent.click(confirm);
    expect(within(await screen.findByTestId('confirm-error')).getByRole('link', { name: '接受默认处理' })).toHaveAttribute('href', '#acknowledge_warnings');
    expect(screen.getByTestId('ack-warnings')).toHaveAttribute('aria-invalid', 'true');
    fireEvent.click(screen.getByTestId('ack-warnings'));
    fireEvent.click(confirm);
    expect(await screen.findByTestId('import-done')).toHaveTextContent('写入资金流水 0 条');
    expect(calls.map(({ body }) => body)).toEqual([false, true].map((acknowledge_warnings) => ({ mode: 'all', acknowledge_warnings })));
    expect(calls[1].key).not.toBe(calls[0].key);
    expect(screen.queryByText(/查看对账|对账结果/)).not.toBeInTheDocument();
  });

  it('上传 422 显示文件级 findings 并停留上传页', async () => {
    const f = finding('IMPORT_EMPTY_FILE');
    trackUpload(() => HttpResponse.json(errorBody('IMPORT_FILE_ERRORS', '上传被拒绝', { findings: [f] }), { status: 422 }));
    const router = mount(batchId, '?kind=cash_movements');
    await screen.findByRole('radio', { name: '资金流水' });
    await selectFile();
    fireEvent.click(screen.getByTestId('upload-submit'));
    expect(within(await screen.findByTestId('upload-file-errors')).getByTestId(`finding-${f.id}`)).toHaveTextContent('空文件');
    expect(router.state.location.pathname).toBe('/portfolio/import');
    expect(screen.getByTestId('import-upload')).toBeInTheDocument();
  });

  it('解析 failed 显示文件提示和批次计数，不拉行，可调整解析器和成对覆盖', async () => {
    const f = finding('IMPORT_REQUIRED_COLUMN_MISSING', { params: { columns: '发生金额' } });
    const mapping = { 示例列: 'amount' };
    const batch = cashBatch({ status: 'failed', file_findings: [f], stats: { ...emptyStats(), rows: 3, error: 2 }, detected_columns: Object.keys(mapping), mapping });
    const readRows = vi.fn();
    const options: unknown[] = [];
    server.use(
      http.get(BATCH, () => HttpResponse.json(batch)),
      http.get(ROWS, () => { readRows(); return HttpResponse.json({ items: [], next_cursor: null }); }),
      http.put(`${BATCH}/options`, async ({ request }) => {
        options.push(await request.json());
        return HttpResponse.json({ status: 'parsing' }, { status: 202 });
      }),
    );
    mount(batchId);
    expect(await screen.findByTestId('batch-status')).toHaveTextContent('解析失败');
    expect(screen.getByTestId('file-findings')).toHaveTextContent('发生金额');
    expect(screen.getByTestId('import-stats')).toHaveTextContent('错误 2');
    expect(screen.getByTestId('import-stats')).toHaveTextContent('共 3 行');
    expect(screen.queryByTestId('rows-table')).not.toBeInTheDocument();
    expect(screen.queryByTestId('confirm-panel')).not.toBeInTheDocument();
    expect(readRows).not.toHaveBeenCalled();
    const form = screen.getByTestId('options-form');
    fireEvent.mouseDown(within(screen.getByTestId('parser-select')).getByRole('combobox'));
    const menu = await screen.findByRole('listbox');
    expect(within(menu).getAllByRole('option').map((o) => o.textContent)).toEqual(['tdx_cash_movements_v1', 'cash_movements_csv_v1']);
    fireEvent.click(screen.getByText('通达信资金流水（tdx_cash_movements_v1）'));
    expect(within(form).getByText('amount')).toBeInTheDocument();
    enterDate(within(form).getByLabelText('覆盖结束日'), from);
    fireEvent.click(within(form).getByTestId('reparse'));
    await waitFor(() => expect(options).toEqual([{
      encoding_override: null, parser_id: 'tdx_cash_movements_v1', mapping,
      coverage_from: from, coverage_to: from,
    }]));
    expect(readRows).not.toHaveBeenCalled();
  });

  it('确认拒绝定位覆盖字段和问题行，部分确认留在预览并提示核对覆盖区间', async () => {
    const b = cashBatch({ stats: { ...emptyStats(), rows: 3, error: 1 } });
    const bad = finding('IMPORT_INVALID_NUMBER', { row_no: 3, field: 'amount', params: { field: 'amount', value: '虚构无效金额' } });
    const calls = trackConfirm((attempt) => attempt === 1
      ? HttpResponse.json(errorBody('VALIDATION_ERROR', '覆盖结束日无效', { fields: [{ field: 'coverage_to', issue: 'invalid' }] }), { status: 400 })
      : HttpResponse.json(errorBody('IMPORT_ROW_ERRORS', '覆盖区间内仍有错误行', { error_rows: [3], findings: [bad] }), { status: 422 }));
    const router = showBatch(b);
    const confirm = await screen.findByTestId('confirm-import');
    expect(screen.getByRole('radio', { name: '只写入有效行' })).toBeChecked();
    fireEvent.click(confirm);
    const error = await screen.findByTestId('confirm-error');
    const link = within(error).getByRole('link', { name: '覆盖结束日' });
    expect(link).toHaveAttribute('href', '#coverage_to');
    expect(document.getElementById('coverage_to')).toHaveTextContent(to);
    fireEvent.click(confirm);
    expect(await within(error).findByText('第 3 行')).toBeInTheDocument();
    expect(error).toHaveTextContent('虚构无效金额');
    expect(error).toHaveTextContent('请核对覆盖区间');
    expect(error).toHaveTextContent('只写入有效行也会被拒绝');
    expect(calls.map(({ body }) => body)).toEqual(Array.from({ length: 2 }, () => ({ mode: 'valid_rows_only', acknowledge_warnings: false })));
    expect(router.state.location.pathname).toBe(`/portfolio/import/${batchId}`);
    expect(screen.getByTestId('batch-status')).toHaveTextContent('待确认');
  });
});
