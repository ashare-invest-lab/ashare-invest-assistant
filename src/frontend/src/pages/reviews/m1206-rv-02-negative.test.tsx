import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import type { ReviewCreate, ReviewDetail, ReviewJudgement, ReviewVersion, ReviewVersionCreate } from '../../api/types';
import { reviewKeys } from '../../api/reviewQueries';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { routes } from '../../app/routes';
import { server } from '../../mocks/server';
import { preloadRoutes } from '../../test/preloadRoutes';

const API = '/api/v1';
const ID = 'review-m1206-rv-02-r3-fictional';
const DETAIL = `/reviews/${ID}`;
const NOW = '2026-11-19T18:30:00Z';
const subject = { plan_id: null, security_code: '999993.SH', period_start: '2026-11-01', period_end: '2026-11-20' };
const stat = { value: null, n: 0, window: '2026-11-01/2026-11-20', small_sample: true };
const validJudgement: ReviewJudgement = { condition_text: '虚构条件', fulfilled: true, note: '虚构备注' };
const newJudgement: ReviewJudgement = { condition_text: '修订条件', fulfilled: null, note: null };
const attribution = (judgement: unknown) => ({ judgement, execution: [], market: [] });
type WireVersion = Omit<ReviewVersion, 'attribution'> & { attribution?: unknown };

function version(versionNo: number, data: unknown, lessons: string | null = null): WireVersion {
  return {
    id: `${ID}-v${versionNo}`, version_no: versionNo, plan_version_ids: [], trade_ids: [],
    snapshot_id: null, lessons, tags: [], attribution: data,
    outcome_metrics: { holding_return: stat, benchmark_return: stat, excess_return: stat, max_drawdown: stat },
    created_at: NOW, data_status: 'partial', data_as_of: null, gaps: [],
  };
}

function detail(current: WireVersion): Omit<ReviewDetail, 'current_version'> & { current_version: WireVersion } {
  return {
    ...subject, id: ID, name: '虚构证券', current_version_no: current.version_no,
    created_at: NOW, data_status: current.data_status, data_as_of: current.data_as_of, gaps: current.gaps,
    current_version: current, evidence: [], timeline: [],
  };
}

function mockReviews(initial?: WireVersion, history: WireVersion[] = [], ...concurrent: WireVersion[]) {
  let current = initial;
  let past = history;
  const creations: ReviewCreate[] = [];
  const revisions: ReviewVersionCreate[] = [];
  server.use(
    http.get(`${API}/accounts`, () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(`${API}/reviews`, () => HttpResponse.json({ items: current ? [detail(current)] : [], next_cursor: null })),
    http.get(`${API}${DETAIL}`, () => HttpResponse.json(detail(current!))),
    http.get(`${API}${DETAIL}/versions`, () =>
      HttpResponse.json({ items: current ? [...past, current] : [], next_cursor: null })),
    http.post(`${API}/reviews`, async ({ request }) => {
      const body = await request.json() as ReviewCreate;
      creations.push(body);
      current = version(1, attribution(body.judgement), body.lessons);
      return HttpResponse.json(detail(current), { status: 201 });
    }),
    http.post(`${API}${DETAIL}/versions`, async ({ request }) => {
      const body = await request.json() as ReviewVersionCreate;
      revisions.push(body);
      if (!current) return HttpResponse.json(null, { status: 404 });
      const nextVersion = concurrent.shift();
      if (nextVersion) {
        past = [...past, current];
        current = nextVersion;
      }
      if (body.base_version_no !== current.version_no) {
        return HttpResponse.json({ error: {
          code: 'VERSION_CONFLICT', message: '版本号已变化', details: { current_version_no: current.version_no },
          request_id: 'm1206-rv-02-r3-fictional-conflict',
        } }, { status: 409 });
      }
      past = [...past, current];
      current = version(body.base_version_no + 1, attribution(body.judgement), body.lessons);
      return HttpResponse.json(detail(current), { status: 201 });
    }),
  );
  return { creations, revisions, setCurrent: (next: WireVersion) => { current = next; } };
}

function renderAt(path: string, client = makeQueryClient(true)) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
}

type User = ReturnType<typeof userEvent.setup>;

async function openCreate(user: User) {
  await screen.findByText('暂无复盘记录');
  await user.click(screen.getByRole('button', { name: '新建复盘' }));
  const form = within(screen.getByTestId('review-create-form'));
  fireEvent.change(form.getByLabelText('证券代码'), { target: { value: subject.security_code } });
  fireEvent.change(form.getByLabelText('起始日期'), { target: { value: subject.period_start } });
  fireEvent.change(form.getByLabelText('结束日期'), { target: { value: subject.period_end } });
  return form;
}

async function openDraft(user: User) {
  const edit = await screen.findByTestId('review-edit-version');
  await waitFor(() => expect(edit).toBeEnabled());
  await user.click(edit);
  return within(screen.getByTestId('review-version-draft'));
}

beforeAll(() => preloadRoutes(routes), 30_000);

describe('M1206-RV-02 r3 判断标注反例', () => {
  it.each([
    { formKind: '新建', revision: false, field: 'condition', label: '判断文字', max: 500 },
    { formKind: '新建', revision: false, field: 'note', label: '备注', max: 1000 },
    { formKind: '修订', revision: true, field: 'condition', label: '判断文字', max: 500 },
    { formKind: '修订', revision: true, field: 'note', label: '备注', max: 1000 },
  ])('M1206-RV-02 r3 $formKind $label 越界保留草稿并阻止提交，缩至上限可保存', async ({ revision, field, label, max }) => {
    const user = userEvent.setup();
    const { creations, revisions } = mockReviews(revision ? version(1, attribution([validJudgement])) : undefined);
    renderAt(revision ? DETAIL : '/reviews');
    const form = revision ? await openDraft(user) : await openCreate(user);
    const prefix = revision ? 'review-draft-judgement' : 'review-create-judgement';
    const submit = form.getByTestId(revision ? 'review-version-submit' : 'submit-review');
    const formNode = screen.getByTestId(revision ? 'review-version-draft' : 'review-create-form');
    const requests = revision ? revisions : creations;
    const input = form.getByTestId(`${prefix}-${field}`);
    const exact = '𠮷'.repeat(max);
    const overflow = `${exact}字`;
    const annotation = revision ? validJudgement : { ...newJudgement, condition_text: '有效条件', note: '正常备注' };
    if (!revision) {
      fireEvent.change(form.getByTestId(`${prefix}-condition`), { target: { value: annotation.condition_text } });
      fireEvent.change(form.getByTestId(`${prefix}-note`), { target: { value: annotation.note } });
    }
    fireEvent.change(form.getByLabelText('复盘笔记'), { target: { value: '保留笔记草稿' } });
    fireEvent.change(input, { target: { value: overflow } });

    expect(submit).toBeDisabled();
    expect(form.getByText(new RegExp(`${label}最多 ${max} 个字符`))).toBeVisible();
    fireEvent.submit(formNode);
    expect(input).toHaveValue(overflow);
    expect(form.getByLabelText('复盘笔记')).toHaveValue('保留笔记草稿');
    expect(requests).toHaveLength(0);

    fireEvent.change(input, { target: { value: exact } });
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText(revision ? '第 2 版笔记' : '第 1 版笔记');
    expect(requests).toEqual([expect.objectContaining({
      ...subject, lessons: '保留笔记草稿',
      judgement: [{ ...annotation, [field === 'condition' ? 'condition_text' : 'note']: exact }],
    })]);
  });

  it('M1206-RV-02 r3 新建只有一条录入并仅发送一条判断', async () => {
    const user = userEvent.setup();
    const { creations } = mockReviews();
    renderAt('/reviews');
    const form = await openCreate(user);
    expect(form.getAllByLabelText('判断文字')).toHaveLength(1);
    expect(form.queryByRole('button', { name: '添加判断' })).toBeNull();
    fireEvent.change(form.getByLabelText('判断文字'), { target: { value: newJudgement.condition_text } });
    await user.click(form.getByTestId('submit-review'));
    await screen.findByText('第 1 版笔记');
    expect(creations).toEqual([expect.objectContaining({ judgement: [newJudgement] })]);
  });

  it('M1206-RV-02 r3 修订已有 101 条时保留原稿，减至 100 条才可提交', async () => {
    const user = userEvent.setup();
    const entries = Array.from({ length: 101 }, (_, i) => ({ ...validJudgement, condition_text: `虚构条件 ${i + 1}` }));
    const { revisions } = mockReviews(version(1, attribution(entries)));
    renderAt(DETAIL);
    const form = await openDraft(user);
    const submit = form.getByTestId('review-version-submit');
    const add = form.getByRole('button', { name: '添加判断' });
    fireEvent.change(form.getByLabelText('复盘笔记'), { target: { value: '保留超量修订草稿' } });

    expect(submit).toBeDisabled();
    expect(form.getByText(/判断最多 100 条/)).toBeVisible();
    expect(form.getByTestId('review-draft-judgement-condition-101')).toHaveValue('虚构条件 101');
    expect(add).toBeDisabled();
    fireEvent.submit(screen.getByTestId('review-version-draft'));
    expect(revisions).toHaveLength(0);

    await user.click(form.getByRole('button', { name: '移除第 101 条判断' }));
    expect(add).toBeDisabled();
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText('第 2 版笔记');
    expect(revisions).toEqual([expect.objectContaining({
      base_version_no: 1, lessons: '保留超量修订草稿', judgement: entries.slice(0, 100),
    })]);
  });

  it('M1206-RV-02 r3 详情与历史把字符串和数字 fulfilled 显示为未知，确认后才修订', async () => {
    const user = userEvent.setup();
    const current = [
      { condition_text: '字符串状态', fulfilled: 'false', note: null },
      { condition_text: '数字状态', fulfilled: 1, note: '可保留备注' },
      validJudgement,
    ];
    const history = version(1, attribution([{ condition_text: '历史数字状态', fulfilled: 0, note: null }]));
    const { revisions } = mockReviews(version(2, attribution(current)), [history]);
    renderAt(DETAIL);
    const judgement = await screen.findByTestId('review-judgement');
    expect(judgement).toHaveTextContent('字符串状态 · 未知');
    expect(judgement).toHaveTextContent('数字状态 · 未知 · 可保留备注');
    expect(judgement).toHaveTextContent('虚构条件 · 已满足 · 虚构备注');
    expect(judgement).not.toHaveTextContent(/字符串状态 · (已|未)满足|数字状态 · (已|未)满足/);
    await user.click(await screen.findByTestId('review-version-1'));
    expect(judgement).toHaveTextContent('历史数字状态 · 未知');
    expect(judgement).not.toHaveTextContent(/已满足|未满足/);

    const form = await openDraft(user);
    const submit = form.getByTestId('review-version-submit');
    expect(form.getByTestId('review-draft-judgement-fulfilled')).toHaveDisplayValue('未知');
    expect(form.getByTestId('review-draft-judgement-fulfilled-2')).toHaveDisplayValue('未知');
    fireEvent.change(form.getByLabelText('复盘笔记'), { target: { value: '仍需显式确认' } });
    expect(submit).toBeDisabled();
    fireEvent.submit(screen.getByTestId('review-version-draft'));
    expect(revisions).toHaveLength(0);

    await user.click(form.getByRole('checkbox', { name: '我已核对异常判断并确认替换' }));
    await user.click(submit);
    await screen.findByText('第 3 版笔记');
    expect(revisions).toEqual([expect.objectContaining({ base_version_no: 2, judgement: [
      { ...current[0], fulfilled: null }, { ...current[1], fulfilled: null }, validJudgement,
    ] })]);
  });

  it.each([
    {
      scenario: 'condition_text 为对象、note 为数字并含 null 条目',
      wire: attribution([{ condition_text: { malformed: true }, fulfilled: null, note: null },
        { condition_text: '异常备注', fulfilled: null, note: 999 }, null, validJudgement]),
      expectedText: /未知 · 未知.*异常备注 · 未知 · 未知.*虚构条件 · 已满足/,
      repaired: [{ ...newJudgement }, { condition_text: '异常备注', fulfilled: null, note: null }, validJudgement],
      conditionSuffix: '',
    },
    {
      scenario: 'judgement 为对象而非数组', wire: attribution({ condition_text: '不应展示为条目' }),
      expectedText: '判断标注未知', repaired: [newJudgement], conditionSuffix: '',
    },
    {
      scenario: '各条分别缺 fulfilled、note、condition_text 整键',
      wire: attribution([{ condition_text: '缺状态', note: null }, { condition_text: '缺备注', fulfilled: false },
        { fulfilled: null, note: '仍可保留备注' }, validJudgement]),
      expectedText: /缺状态 · 未知.*缺备注 · 未满足 · 未知.*未知 · 未知 · 仍可保留备注/,
      repaired: [{ condition_text: '缺状态', fulfilled: null, note: null },
        { condition_text: '缺备注', fulfilled: false, note: null },
        { ...newJudgement, note: '仍可保留备注' }, validJudgement],
      conditionSuffix: '-3',
    },
    {
      scenario: 'attribution 缺 judgement 整键', wire: { execution: [], market: [] },
      expectedText: '判断标注未知', repaired: [newJudgement], conditionSuffix: '',
    },
    {
      scenario: 'current_version 缺 attribution 整键', wire: undefined,
      expectedText: '判断标注未知', repaired: [newJudgement], conditionSuffix: '',
    },
  ])('M1206-RV-02 r3 $scenario 时安全展示，确认后发完整判断形状', async ({ wire, expectedText, repaired, conditionSuffix }) => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(2, wire), [version(1, wire)]);
    renderAt(DETAIL);
    expect(await screen.findByTestId('review-judgement')).toHaveTextContent(expectedText);
    await user.click(await screen.findByTestId('review-version-1'));
    expect(screen.getByTestId('review-notes')).toHaveTextContent('第 1 版笔记');
    expect(screen.getByTestId('review-judgement')).toHaveTextContent(expectedText);
    const form = await openDraft(user);
    fireEvent.change(form.getByTestId(`review-draft-judgement-condition${conditionSuffix}`),
      { target: { value: newJudgement.condition_text } });
    const submit = form.getByTestId('review-version-submit');
    expect(submit).toBeDisabled();
    fireEvent.submit(screen.getByTestId('review-version-draft'));
    expect(revisions).toHaveLength(0);
    await user.click(form.getByRole('checkbox', { name: '我已核对异常判断并确认替换' }));
    await user.click(submit);
    await screen.findByText('第 3 版笔记');
    expect(revisions).toEqual([expect.objectContaining({ base_version_no: 2, judgement: repaired })]);
  });

  it.each([
    { scenario: '采用新版异常判断', edit: false, latest: { condition_text: '并发版缺状态', note: null },
      preview: '并发版缺状态 · 未知', expected: { condition_text: '并发版缺状态', fulfilled: null, note: null } },
    { scenario: '保留旧底的已编辑异常判断', edit: true, latest: validJudgement,
      preview: '虚构条件 · 已满足', expected: { ...validJudgement, condition_text: '保留自改条件', fulfilled: null } },
  ])('M1206-RV-02 r3 并发改底 $scenario 时撤销旧确认，乱序版本仍按版号展示北京时间', async ({ edit, latest, preview, expected }) => {
    const user = userEvent.setup();
    const initial = version(2, attribution([{ ...validJudgement, fulfilled: 'false' }, null]));
    const { revisions } = mockReviews(initial, [version(1, attribution([]))], version(3, attribution([latest])));
    renderAt(DETAIL);
    expect(await screen.findByTestId('review-notes')).toHaveTextContent('第 2 版笔记');
    expect(screen.getByTestId('review-notes')).toHaveTextContent('版本创建于 2026-11-20 02:30');
    await user.click(await screen.findByTestId('review-version-1'));
    expect(screen.getByTestId('review-judgement')).toHaveTextContent('暂无判断标注');

    const form = await openDraft(user);
    const note = form.getByLabelText('复盘笔记');
    fireEvent.change(note, { target: { value: '并发保留草稿' } });
    const condition = form.getByTestId('review-draft-judgement-condition');
    if (edit) fireEvent.change(condition, { target: { value: expected.condition_text } });
    const submit = form.getByTestId('review-version-submit');
    const acknowledgement = () => form.getByRole('checkbox', { name: '我已核对异常判断并确认替换' });
    await user.click(acknowledgement());
    await user.click(submit);
    expect(await form.findByTestId('review-version-conflict-latest')).toHaveTextContent(preview);
    await user.click(await form.findByRole('button', { name: '改以第 3 版为底' }));
    expect(condition).toHaveValue(expected.condition_text);
    expect(note).toHaveValue('并发保留草稿');
    expect(acknowledgement()).not.toBeChecked();
    expect(submit).toBeDisabled();
    fireEvent.submit(screen.getByTestId('review-version-draft'));
    expect(revisions).toHaveLength(1);

    await user.click(acknowledgement());
    await user.click(submit);
    await screen.findByText('第 4 版笔记');
    expect(revisions).toEqual([
      expect.objectContaining({ base_version_no: 2, judgement: [{ ...validJudgement,
        condition_text: edit ? expected.condition_text : validJudgement.condition_text, fulfilled: null }] }),
      expect.objectContaining({ base_version_no: 3, lessons: '并发保留草稿', judgement: [expected] }),
    ]);
  });

  it('M1206-RV-02 r3 后台更新改底保留空条件里的越界备注，修正后才可提交', async () => {
    const user = userEvent.setup();
    const { revisions, setCurrent } = mockReviews(version(1, attribution([])));
    const client = makeQueryClient(true);
    renderAt(DETAIL, client);
    const form = await openDraft(user);
    const note = form.getByTestId('review-draft-judgement-note');
    const overflow = '字'.repeat(1001);
    fireEvent.change(note, { target: { value: overflow } });
    setCurrent(version(2, attribution([validJudgement])));
    void client.invalidateQueries({ queryKey: reviewKeys.one(ID) });
    await user.click(await form.findByRole('button', { name: '改以第 2 版为底' }));
    expect(note).toHaveValue(overflow);
    expect(form.getByTestId('review-version-rebase-note')).toHaveTextContent(validJudgement.condition_text);
    const submit = form.getByTestId('review-version-submit');
    expect(submit).toBeDisabled();
    fireEvent.submit(screen.getByTestId('review-version-draft'));
    expect(revisions).toHaveLength(0);

    fireEvent.change(form.getByTestId('review-draft-judgement-condition'), { target: { value: newJudgement.condition_text } });
    fireEvent.change(note, { target: { value: '修正备注' } });
    await user.click(submit);
    await screen.findByText('第 3 版笔记');
    expect(revisions).toEqual([expect.objectContaining({ base_version_no: 2, judgement: [{ ...newJudgement, note: '修正备注' }] })]);
  });
});

function changeInput(element: HTMLElement, value: string) {
  fireEvent.change(element, { target: { value } });
}

describe('M1206-RV-02 r4 判断标注提交边界', () => {
  it.each([
    { revision: false, field: '判断文字', key: 'condition_text', max: 500 },
    { revision: false, field: '备注', key: 'note', max: 1000 },
    { revision: true, field: '判断文字', key: 'condition_text', max: 500 },
    { revision: true, field: '备注', key: 'note', max: 1000 },
  ])('$field 按提交的 $max 个码点校验并保留 Unicode 原文（修订 $revision）', async ({ revision, field, key, max }) => {
    const user = userEvent.setup();
    const { creations, revisions } = mockReviews(revision ? version(1, attribution([validJudgement])) : undefined);
    renderAt(revision ? DETAIL : '/reviews');
    const form = revision ? await openDraft(user) : await openCreate(user);
    const requests = revision ? revisions : creations;
    const submit = form.getByTestId(revision ? 'review-version-submit' : 'submit-review');
    const formNode = screen.getByTestId(revision ? 'review-version-draft' : 'review-create-form');
    const expected = revision ? validJudgement : newJudgement;
    changeInput(form.getByLabelText('判断文字'), expected.condition_text);
    const input = form.getByLabelText(field);

    // Five code points, including both precomposed and decomposed é.
    const mixed = '汉😀ée\u0301'.repeat(max / 5);
    const exact = revision ? ' ' + mixed.slice(1) : mixed;
    const wrap = (text: string) => field === '判断文字' ? ' ' + text : text + ' \uFEFF';
    const overflow = revision ? exact + ' ' : wrap(exact + '字');
    changeInput(input, overflow);
    expect(input).toHaveValue(overflow);
    expect(form.getByText(`${field}最多 ${max} 个字符。`)).toBeVisible();
    expect(submit).toBeDisabled();
    fireEvent.submit(formNode);
    expect(requests).toHaveLength(0);

    const raw = revision ? exact : wrap(exact);
    changeInput(input, raw);
    expect(input).toHaveValue(raw);
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText(revision ? '第 2 版笔记' : '第 1 版笔记');
    expect([...exact]).toHaveLength(max);
    expect(requests).toEqual([expect.objectContaining({ judgement: [{ ...expected, [key]: exact }] })]);
  });

  it.each([
    { condition: '虚构条件', note: '', expected: [{ ...newJudgement, condition_text: '虚构条件' }] },
    { condition: '虚构条件', note: ' \t　', expected: [{ ...newJudgement, condition_text: '虚构条件' }] },
    { condition: '', note: '字'.repeat(1001), expected: [] },
    { condition: ' \t　', note: '字'.repeat(1001), expected: [] },
  ])('新建按裁剪后的条件和备注提交（样例 $#）', async ({ condition, note, expected }) => {
    const user = userEvent.setup();
    const { creations } = mockReviews();
    renderAt('/reviews');
    const form = await openCreate(user);
    changeInput(form.getByLabelText('判断文字'), condition);
    changeInput(form.getByLabelText('备注'), note);
    await user.click(form.getByTestId('submit-review'));
    await screen.findByText('第 1 版笔记');
    expect(creations).toEqual([expect.objectContaining({ judgement: expected })]);
  });

  it('修订保留空串、空格与 null 原值，主动清空备注发 null，严格空条件省略', async () => {
    const user = userEvent.setup();
    const entries = [
      { ...validJudgement, condition_text: '　 ', note: '' },
      { ...validJudgement, note: '  ' },
      { ...validJudgement, note: null },
      validJudgement,
    ];
    const { revisions } = mockReviews(version(1, attribution(entries)));
    renderAt(DETAIL);
    const form = await openDraft(user);
    changeInput(form.getByTestId('review-draft-judgement-note-4'), '');
    await user.click(form.getByRole('button', { name: '添加判断' }));
    changeInput(form.getByTestId('review-draft-judgement-note-5'), '省略的备注');
    await user.click(form.getByTestId('review-version-submit'));
    await screen.findByText('第 2 版笔记');
    expect(revisions).toEqual([expect.objectContaining({
      base_version_no: 1, judgement: [...entries.slice(0, 3), { ...validJudgement, note: null }],
    })]);
  });

  it('101 条判断清空一个条件后可提交其余 100 条', async () => {
    const user = userEvent.setup();
    const entries = Array.from({ length: 101 }, (_, i) => ({ ...validJudgement, condition_text: `虚构条件 ${i + 1}` }));
    const { revisions } = mockReviews(version(1, attribution(entries)));
    renderAt(DETAIL);
    const form = await openDraft(user);
    const submit = form.getByTestId('review-version-submit');
    changeInput(form.getByLabelText('复盘笔记'), '核对条数');
    expect(form.getByText('判断最多 100 条。')).toBeVisible();
    expect(submit).toBeDisabled();
    fireEvent.submit(screen.getByTestId('review-version-draft'));
    expect(revisions).toHaveLength(0);
    changeInput(form.getByTestId('review-draft-judgement-condition-101'), '');
    expect(form.getByTestId('review-draft-judgement-note-101')).toHaveValue(validJudgement.note);
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText('第 2 版笔记');
    expect(revisions).toEqual([expect.objectContaining({ base_version_no: 1, judgement: entries.slice(0, 100) })]);
  });
});

describe('M1206-RV-02 r4 冲突改底', () => {
  it.each([
    { scenario: '仅短备注', note: '本地短备注', fulfilled: null },
    { scenario: '纯空格备注', note: '   ', fulfilled: null },
    { scenario: '仅状态为已满足', note: '', fulfilled: true },
    { scenario: '仅状态为未满足', note: '', fulfilled: false },
  ])('空条件上的$scenario 在改底后保留，提交时仍省略空条件', async ({ note, fulfilled }) => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1, attribution([])), [], version(2, attribution([validJudgement])));
    renderAt(DETAIL);
    const form = await openDraft(user);
    const noteInput = form.getByLabelText('备注');
    const status = form.getByLabelText('判断状态');
    changeInput(noteInput, note);
    if (fulfilled !== null) await user.selectOptions(status, String(fulfilled));
    changeInput(form.getByLabelText('复盘笔记'), '虚构本地笔记');
    const submit = form.getByTestId('review-version-submit');
    await user.click(submit);
    await user.click(await form.findByRole('button', { name: '改以第 2 版为底' }));
    expect(revisions).toHaveLength(1);
    expect(form.getByTestId('review-version-rebase-note')).toHaveTextContent('虚构条件 · 已满足 · 虚构备注');
    expect(form.getByLabelText('判断文字')).toHaveValue('');
    expect(noteInput).toHaveValue(note);
    expect(status).toHaveValue(fulfilled === null ? '' : String(fulfilled));
    await user.click(form.getByRole('checkbox', { name: '提交将清空第 2 版已有的 1 条判断，我已核对并确认' }));
    await user.click(submit);
    await screen.findByText('第 3 版笔记');
    expect(revisions).toEqual([1, 2].map(base_version_no => expect.objectContaining({
      base_version_no, lessons: '虚构本地笔记', judgement: [],
    })));
  });

  it.each(['默认占位', '仅添加', '添加后移除', '填后清回默认'])('%s 在改底时采用他端新增判断', async (scenario) => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1, attribution([])), [], version(2, attribution([validJudgement])));
    renderAt(DETAIL);
    const form = await openDraft(user);
    if (scenario === '仅添加' || scenario === '添加后移除') {
      await user.click(form.getByRole('button', { name: '添加判断' }));
      if (scenario === '添加后移除') await user.click(form.getByRole('button', { name: '移除第 2 条判断' }));
    }
    if (scenario === '填后清回默认') {
      changeInput(form.getByLabelText('备注'), '临时备注');
      await user.selectOptions(form.getByLabelText('判断状态'), 'false');
      changeInput(form.getByLabelText('备注'), '');
      await user.selectOptions(form.getByLabelText('判断状态'), '');
    }
    changeInput(form.getByLabelText('复盘笔记'), '虚构本地笔记');
    const submit = form.getByTestId('review-version-submit');
    await user.click(submit);
    await user.click(await form.findByRole('button', { name: '改以第 2 版为底' }));
    expect(revisions).toHaveLength(1);
    expect(form.getByLabelText('判断文字')).toHaveValue(validJudgement.condition_text);
    expect(form.getByLabelText('备注')).toHaveValue(validJudgement.note);
    await user.click(submit);
    await screen.findByText('第 3 版笔记');
    expect(revisions).toEqual([
      expect.objectContaining({ base_version_no: 1, judgement: [] }),
      expect.objectContaining({ base_version_no: 2, lessons: '虚构本地笔记', judgement: [validJudgement] }),
    ]);
  });

  it.each([
    { scenario: '再次修改判断', thirdJudgement: { ...validJudgement, condition_text: '第三版条件' } },
    { scenario: '仅修改笔记', thirdJudgement: validJudgement },
  ])('连续两次 409，他端$scenario 后仍保留空条件草稿，补全后基于第三版提交', async ({ thirdJudgement }) => {
    const user = userEvent.setup();
    const second = version(2, attribution([validJudgement]));
    const third = version(3, attribution([thirdJudgement]), '他端第三版笔记');
    const { revisions } = mockReviews(version(1, attribution([])), [], second, third);
    renderAt(DETAIL);
    const form = await openDraft(user);
    const lessons = form.getByLabelText('复盘笔记');
    const condition = form.getByLabelText('判断文字');
    const note = form.getByLabelText('备注');
    const status = form.getByLabelText('判断状态');
    const submit = form.getByTestId('review-version-submit');
    changeInput(lessons, '虚构本地笔记');
    changeInput(note, '本地短备注');
    await user.selectOptions(status, 'false');

    for (const [i, remote] of [validJudgement, thirdJudgement].entries()) {
      const base = i + 1;
      if (base === 2) {
        await user.click(form.getByRole('checkbox', { name: '提交将清空第 2 版已有的 1 条判断，我已核对并确认' }));
      }
      await user.click(submit);
      const conflict = await form.findByTestId('review-version-conflict-latest');
      expect(conflict).toHaveTextContent(remote.condition_text);
      expect(revisions).toHaveLength(base);
      expect(revisions[i]).toMatchObject({ base_version_no: base, judgement: [], lessons: '虚构本地笔记' });
      await user.click(form.getByRole('button', { name: `改以第 ${base + 1} 版为底` }));
      expect(revisions).toHaveLength(base);
      expect(form.getByTestId('review-version-draft-base')).toHaveTextContent(`第 ${base + 1} 版`);
      const summary = form.getByTestId('review-version-rebase-note');
      if (base === 1 || thirdJudgement.condition_text !== validJudgement.condition_text) {
        expect(summary).toHaveTextContent(`${remote.condition_text} · 已满足 · 虚构备注`);
      } else {
        expect(summary).toHaveTextContent('他端第三版笔记');
        expect(summary).not.toHaveTextContent('判断标注');
      }
      expect(form.getAllByLabelText('判断文字')).toHaveLength(1);
      expect(condition).toHaveValue('');
      expect(note).toHaveValue('本地短备注');
      expect(status).toHaveValue('false');
      expect(lessons).toHaveValue('虚构本地笔记');
    }

    const exact = '😀'.repeat(999) + ' ';
    changeInput(note, exact + ' ');
    expect(note).toHaveValue(exact + ' ');
    expect(form.getByText('备注最多 1000 个字符。')).toBeVisible();
    expect(submit).toBeDisabled();
    fireEvent.submit(screen.getByTestId('review-version-draft'));
    expect(revisions).toHaveLength(2);
    changeInput(note, exact);
    fireEvent.submit(screen.getByTestId('review-version-draft'));
    expect(revisions).toHaveLength(2);
    expect(condition).toHaveValue('');
    const confirmation = form.getByRole('checkbox', { name: '提交将清空第 3 版已有的 1 条判断，我已核对并确认' });
    expect(confirmation).not.toBeChecked();
    expect(submit).toBeDisabled();
    await user.click(confirmation);
    expect(condition).toHaveValue('');
    expect(note).toHaveValue(exact);
    expect(form.queryByRole('alert')).toBeNull();
    expect(submit).toBeEnabled();
    changeInput(condition, '补全本地判断');
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText('第 4 版笔记');
    expect(revisions).toHaveLength(3);
    expect(revisions[2]).toMatchObject({
      base_version_no: 3, lessons: '虚构本地笔记',
      judgement: [{ condition_text: '补全本地判断', fulfilled: false, note: exact }],
    });
    await user.click(await screen.findByTestId('review-version-2'));
    expect(screen.getByTestId('review-judgement')).toHaveTextContent(validJudgement.condition_text);
  });
});
