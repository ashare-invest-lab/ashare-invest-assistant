import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { reviewKeys } from '../../api/reviewQueries';
import type { ReviewCreate, ReviewDetail, ReviewJudgement, ReviewVersion, ReviewVersionCreate } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { routes } from '../../app/routes';
import { server } from '../../mocks/server';
import { preloadRoutes } from '../../test/preloadRoutes';

const API = '/api/v1';
const ID = 'review-t-m1206-838-f-a-fictional';
const DETAIL = `/reviews/${ID}`;
const UTC = '2026-12-06T08:00:00Z';
const SHANGHAI = '2026-12-06T16:00:00+08:00';
const subject = { plan_id: null, security_code: '999994.SH', period_start: '2026-12-01', period_end: '2026-12-06' };
const stat = { value: null, n: 0, window: '2026-12-01/2026-12-06', small_sample: true };
const remoteJudgement: ReviewJudgement = { condition_text: '他端虚构判断', fulfilled: true, note: null };
type WireVersion = Omit<ReviewVersion, 'attribution'> & { attribution: { judgement: unknown; execution: []; market: [] } };

function version(versionNo: number, { judgement = [], lessons = null, createdAt = UTC }: {
  judgement?: unknown; lessons?: string | null; createdAt?: string;
} = {}): WireVersion {
  return {
    id: `${ID}-v${versionNo}`, version_no: versionNo, plan_version_ids: [], trade_ids: [],
    snapshot_id: null, lessons, tags: [], attribution: { judgement, execution: [], market: [] },
    outcome_metrics: { holding_return: stat, benchmark_return: stat, excess_return: stat, max_drawdown: stat },
    created_at: createdAt, data_status: 'partial', data_as_of: null, gaps: [],
  };
}

function detail(current: WireVersion | null): Omit<ReviewDetail, 'current_version'> & { current_version: WireVersion | null } {
  return {
    ...subject, id: ID, name: '虚构证券', current_version_no: current?.version_no ?? null,
    created_at: UTC, data_status: 'partial', data_as_of: null, gaps: [],
    current_version: current, evidence: [], timeline: [],
  };
}

function mockReviews(initial: WireVersion | null = null, listed?: WireVersion[], ...concurrent: WireVersion[]) {
  let current = initial;
  const history: WireVersion[] = [];
  const creations: ReviewCreate[] = [];
  const revisions: ReviewVersionCreate[] = [];
  const advance = (next: WireVersion) => {
    if (current && current.version_no !== next.version_no) history.push(current);
    current = next;
  };
  server.use(
    http.get(`${API}/accounts`, () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(`${API}/reviews`, () => HttpResponse.json({ items: current ? [detail(current)] : [], next_cursor: null })),
    http.get(`${API}${DETAIL}`, () => HttpResponse.json(detail(current))),
    http.get(`${API}${DETAIL}/versions`, () =>
      HttpResponse.json({ items: listed ?? (current ? [...history, current] : []), next_cursor: null })),
    http.post(`${API}/reviews`, async ({ request }) => {
      const body = await request.json() as ReviewCreate;
      creations.push(body);
      advance(version(1, body));
      return HttpResponse.json(detail(current), { status: 201 });
    }),
    http.post(`${API}${DETAIL}/versions`, async ({ request }) => {
      const body = await request.json() as ReviewVersionCreate;
      revisions.push(body);
      const next = concurrent.shift();
      if (next) advance(next);
      if (body.base_version_no !== current?.version_no) {
        return HttpResponse.json({ error: {
          code: 'VERSION_CONFLICT', message: '版本号已变化', details: { current_version_no: current?.version_no },
          request_id: 't-m1206-838-f-a-fictional-conflict',
        } }, { status: 409 });
      }
      advance(version(body.base_version_no + 1, body));
      return HttpResponse.json(detail(current), { status: 201 });
    }),
  );
  return { creations, revisions, advance };
}

function renderAt(path: string) {
  const client = makeQueryClient(true);
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<AppProviders client={client}><RouterProvider router={router} /></AppProviders>);
  return client;
}

type User = ReturnType<typeof userEvent.setup>;

function changeInput(element: HTMLElement, value: string) {
  fireEvent.change(element, { target: { value } });
}

async function openCreate(user: User) {
  await screen.findByText('暂无复盘记录');
  await user.click(screen.getByRole('button', { name: '新建复盘' }));
  const form = within(screen.getByTestId('review-create-form'));
  changeInput(form.getByLabelText('证券代码'), subject.security_code);
  changeInput(form.getByLabelText('起始日期'), subject.period_start);
  changeInput(form.getByLabelText('结束日期'), subject.period_end);
  return form;
}

async function openDraft(user: User) {
  const edit = await screen.findByTestId('review-edit-version');
  await waitFor(() => expect(edit).toBeEnabled());
  await user.click(edit);
  return within(screen.getByTestId('review-version-draft'));
}

beforeAll(() => preloadRoutes(routes), 30_000);

describe('B4 版本顺序', () => {
  it('N03 合法正整数倒排，缺版号、负数、NaN、小数和零稳定排在末尾', async () => {
    mockReviews(null, [version(1)]);
    const client = renderAt(DETAIL);
    await screen.findByTestId('review-version-1');
    // JSON cannot represent NaN. Inject the loaded page into the same query cache.
    const missing = version(2);
    Reflect.deleteProperty(missing, 'version_no');
    const items = [version(1), missing, version(3), version(-2), version(NaN), version(2.5), version(0)];
    act(() => {
      client.setQueriesData({ queryKey: reviewKeys.versions(ID) }, {
        pages: [{ items, next_cursor: null }], pageParams: [null],
      });
    });
    const panel = within(screen.getByTestId('review-versions'));
    await panel.findByTestId('review-version-3');
    const buttons = panel.getAllByTestId(/^review-version-(?:undefined|NaN|-?\d)/);
    expect(buttons.map((button) => button.dataset.testid)).toEqual(
      [3, 1, undefined, -2, NaN, 2.5, 0].map((no) => `review-version-${no}`),
    );
    expect(screen.getByTestId('review-notes')).toHaveTextContent('第 3 版笔记');
  });

  const six = [6, 5, 4, 3, 2, 1];
  it.each([
    { name: '升序 [1..6]', input: [...six].reverse(), current: 6, expected: six, shown: 6 },
    { name: '乱序 [3,1,6,2,5,4] 且无当前版本', input: [3, 1, 6, 2, 5, 4], current: null, expected: six, shown: 6 },
    { name: '重复版号优先用当前版本详情', input: [2, 1, 2, 1], current: 2, expected: [2, 1], shown: 2 },
    { name: '空列表且无当前版本', input: [], current: null, expected: [], shown: null },
    { name: '列表为空而详情只有当前版本', input: [], current: 4, expected: [4], shown: 4 },
    { name: '混排时补入列表遗漏的当前版本', input: [1, 3], current: 2, expected: [3, 2, 1], shown: 2 },
  ])('$name：按钮、下拉选项与默认版', async ({ input, current, expected, shown }) => {
    const listed = input.map((no) => version(no, { lessons: `列表第 ${no} 版`, createdAt: no === 1 ? UTC : SHANGHAI }));
    mockReviews(current === null ? null : version(current, { lessons: '当前版本详情' }), listed);
    const client = renderAt(DETAIL);
    const panel = within(await screen.findByTestId('review-versions'));
    await waitFor(() => expect(client.getQueriesData({ queryKey: reviewKeys.versions(ID) })[0]?.[1]).toBeDefined());
    const buttons = panel.queryAllByTestId(/^review-version-\d+$/);
    expect.soft(buttons.map((button) => button.dataset.testid)).toEqual(expected.map((no) => `review-version-${no}`));
    for (const button of buttons) {
      expect.soft(button).toHaveTextContent(/^第 \d+ 版 · 2026-12-06 16:00$/);
    }
    if (shown === null) {
      expect(screen.getByText('暂无版本内容。')).toBeVisible();
    } else {
      const notes = within(screen.getByTestId('review-notes'));
      expect.soft(notes.getByText(/第 \d+ 版笔记/)).toHaveTextContent(`第 ${shown} 版笔记`);
      expect.soft(notes.getByText(current === null ? /列表第 \d+ 版/ : /版本详情|列表第 \d+ 版/))
        .toHaveTextContent(current === null ? `列表第 ${shown} 版` : '当前版本详情');
    }
    const select = panel.getByRole('combobox', { name: '复盘版本' });
    fireEvent.mouseDown(select);
    await waitFor(() => expect(select).toHaveAttribute('aria-expanded', 'true'));
    // Ant Design's virtual list only exposes nearby options in its auxiliary ARIA list.
    const options = document.querySelectorAll('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option-content');
    expect([...options].map((option) => option.textContent)).toEqual(expected.map((no) => `第 ${no} 版`));
  });
});

const han = '复'.repeat(5000);
const emoji = '😀'.repeat(5000);
const combining = 'e\u0301'.repeat(2500);
const loneSurrogate = '\ud800';
const invalidUnicodeMessage = '文本含无法发送的字符，请删除后重试。';
const loneSurrogateCases = [
  { name: '单独孤立高位', input: loneSurrogate },
  { name: '单独孤立低位', input: '\udc00' },
  { name: 'emoji 后接孤立低位', input: '😀\udc00' },
];

describe('新建复盘主题 Unicode', () => {
  const planId = '00000000-0000-4000-8000-000000000838';
  describe.each([
    { label: '计划 ID', field: 'plan_id', valid: planId },
    { label: '证券代码', field: 'security_code', valid: subject.security_code },
  ])('$label', ({ label, field, valid }) => {
    it.each(loneSurrogateCases)('$name → 提示并拦截直接提交，修正后发送合法值', async ({ input }) => {
      const user = userEvent.setup();
      const { creations } = mockReviews();
      server.use(http.get(`${API}/plans/${planId}`, () => HttpResponse.json({ id: planId, security_code: subject.security_code })));
      renderAt('/reviews');
      const form = await openCreate(user);
      const editor = screen.getByTestId('review-create-form');
      const subjectInput = form.getByLabelText(label);
      const submit = form.getByTestId('submit-review');
      const invalid = ` ${valid}${input} `;

      changeInput(subjectInput, invalid);
      expect.soft(form.queryByRole('alert')).toHaveTextContent(invalidUnicodeMessage);
      expect.soft(submit).toBeDisabled();
      await act(async () => { fireEvent.submit(editor); });
      expect.soft(subjectInput).toHaveValue(invalid);
      expect(creations).toHaveLength(0);

      changeInput(subjectInput, ` ${valid} `);
      expect(form.queryByRole('alert')).toBeNull();
      expect(submit).toBeEnabled();
      await user.click(submit);
      await screen.findByText('第 1 版笔记');
      expect(creations).toEqual([expect.objectContaining({ [field]: valid })]);
    });
  });
});

describe('修订复盘标签 Unicode', () => {
  it.each([
    { name: '孤立高位', tags: ['标签'], separator: ',', invalidSuffix: loneSurrogate },
    { name: '孤立低位', tags: ['标签'], separator: ',', invalidSuffix: '\udc00' },
    { name: 'emoji 后接孤立低位', tags: ['标签😀'], separator: ',', invalidSuffix: '\udc00' },
    { name: '逗号分隔的第二项含孤立高位', tags: ['标签😀', '罕𠀀'], separator: ',', invalidSuffix: loneSurrogate },
    { name: '顿号分隔的第二项含孤立低位', tags: ['标签😀', '罕𠀀'], separator: '、', invalidSuffix: '\udc00' },
  ])('$name → 保留草稿并拦截直接提交，删除孤立项后发送标签', async ({ tags, separator, invalidSuffix }) => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1));
    renderAt(DETAIL);
    const form = await openDraft(user);
    const editor = screen.getByTestId('review-version-draft');
    const input = form.getByLabelText('标签');
    const submit = form.getByTestId('review-version-submit');
    const valid = tags.join(separator);
    const invalid = valid + invalidSuffix;

    changeInput(input, invalid);
    const alert = form.queryByRole('alert');
    expect.soft(alert).toHaveTextContent(invalidUnicodeMessage);
    expect.soft(alert?.id).toBeTruthy();
    expect.soft(input).toHaveAccessibleDescription(invalidUnicodeMessage);
    expect.soft(submit).toBeDisabled();
    await act(async () => { fireEvent.submit(editor); });
    expect.soft(input).toHaveValue(invalid);
    expect(revisions).toHaveLength(0);

    changeInput(input, valid);
    expect(form.queryByRole('alert')).toBeNull();
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText('第 2 版笔记');
    expect(revisions).toEqual([expect.objectContaining({ tags })]);
  });

  it('孤立代理项与标签数量超限提示同时可见，修复字符后仍提示数量超限', async () => {
    mockReviews(version(1));
    renderAt(DETAIL);
    const form = await openDraft(userEvent.setup());
    const input = form.getByLabelText('标签');
    const submit = form.getByTestId('review-version-submit');
    const valid = Array.from({ length: 51 }, (_, i) => `标签${i}`).join(',');
    const tagLimitMessage = '标签最多 50 个。';

    changeInput(input, valid + loneSurrogate);
    expect.soft(form.getAllByRole('alert').map((alert) => alert.textContent)).toEqual(
      expect.arrayContaining([invalidUnicodeMessage, tagLimitMessage]),
    );
    expect.soft(input).toHaveAccessibleDescription(expect.stringContaining(invalidUnicodeMessage));
    expect.soft(input).toHaveAccessibleDescription(expect.stringContaining(tagLimitMessage));
    expect(submit).toBeDisabled();

    changeInput(input, valid);
    expect(form.getByRole('alert')).toHaveTextContent(tagLimitMessage);
    expect(input).toHaveAccessibleDescription(tagLimitMessage);
    expect(submit).toBeDisabled();
  });
});

const whitespace = '　'.repeat(5001) + '  ';
const padded = `　${han} `;
const lengthCases = [
  { name: '5000 个汉字', input: han, points: 5000 },
  { name: '5000 个 emoji', input: emoji, points: 5000 },
  { name: '5001 个汉字', input: han + '复', points: 5001 },
  { name: '5001 个 emoji', input: emoji + '😀', points: 5001 },
  { name: '2500 个组合字符恰好 5000 码点', input: combining, points: 5000 },
  { name: '2501 个组合字符超限', input: combining + 'e\u0301', points: 5002 },
  ...loneSurrogateCases.map(({ name, input }) => ({ name: `${name}时拦截`, input, points: null, invalidUnicode: true })),
  { name: '4999 个汉字后接孤立高位时拦截', input: '复'.repeat(4999) + loneSurrogate, points: 5000, invalidUnicode: true },
  { name: '5000 个汉字后接孤立高位时优先提示无效字符', input: han + loneSurrogate, points: 5001, invalidUnicode: true },
  { name: '全角和半角空白输入发 null', input: whitespace, points: null },
  { name: '已有输入清空后发 null', input: '', points: null },
  { name: '未填写的笔记发 null', input: null, points: null },
  { name: '首尾空白计入修订笔记的 5000 码点', input: `　${han.slice(2)} `, points: { creation: 4998, revision: 5000 } },
  { name: '5000 码点加首尾空白', input: padded, points: { creation: 5000, revision: 5002 } },
];

describe.each([
  { mode: '新建', revision: false },
  { mode: '修订', revision: true },
])('$mode 复盘笔记码点', ({ revision }) => {
  it.each(lengthCases)('$name', async ({ input, points, invalidUnicode }) => {
    const user = userEvent.setup();
    const { creations, revisions } = mockReviews(revision ? version(1) : null);
    renderAt(revision ? DETAIL : '/reviews');
    const form = await (revision ? openDraft(user) : openCreate(user));
    const editor = screen.getByTestId(revision ? 'review-version-draft' : 'review-create-form');
    const textarea = form.getByLabelText('复盘笔记');
    const submit = form.getByTestId(revision ? 'review-version-submit' : 'submit-review');
    const requests = revision ? revisions : creations;
    const expectedPoints = typeof points === 'object' && points !== null ? (revision ? points.revision : points.creation) : points;
    if (input === '') changeInput(textarea, '随后清空');
    if (input !== null) changeInput(textarea, input);
    if (revision && expectedPoints === null && !invalidUnicode) changeInput(form.getByLabelText('标签'), '附加标签');
    expect.soft(textarea).not.toHaveAttribute('maxlength');
    expect.soft(textarea).toHaveValue(input ?? '');

    if (invalidUnicode || (expectedPoints !== null && expectedPoints > 5000)) {
      expect.soft(form.queryByRole('alert')).toHaveTextContent(invalidUnicode ? invalidUnicodeMessage : '复盘笔记最多 5000 个字符。');
      expect.soft(submit).toBeDisabled();
      await user.click(submit);
      await act(async () => { fireEvent.submit(editor); });
      expect(textarea).toHaveValue(input);
      expect(requests).toHaveLength(0);
      return;
    }

    expect(form.queryByRole('alert')).toBeNull();
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText(`第 ${revision ? 2 : 1} 版笔记`);
    expect(requests).toHaveLength(1);
    const { lessons } = requests[0];
    expect(lessons).toBe(expectedPoints === null ? null : revision ? input : input?.trim());
    expect(lessons === null ? null : [...lessons].length).toBe(expectedPoints);
  });
});

const judgementFields = [
  { label: '判断文字', key: 'condition_text', limit: 500, placeholder: false },
  { label: '备注', key: 'note', limit: 1000, placeholder: false },
  { label: '备注', key: 'note', limit: 1000, placeholder: true },
] as const;

describe.each([
  { mode: '新建', revision: false },
  { mode: '修订', revision: true },
])('$mode 判断标注 Unicode', ({ revision }) => {
  describe.each(judgementFields)('$label（空条件占位行 $placeholder）', ({ label, key, limit, placeholder }) => {
    async function openForm(user: User) {
      const { creations, revisions } = mockReviews(revision ? version(1) : null);
      renderAt(revision ? DETAIL : '/reviews');
      const form = await (revision ? openDraft(user) : openCreate(user));
      const editor = screen.getByTestId(revision ? 'review-version-draft' : 'review-create-form');
      const submit = form.getByTestId(revision ? 'review-version-submit' : 'submit-review');
      changeInput(form.getByLabelText('复盘笔记'), '虚构笔记');
      if (key === 'note' && !placeholder) changeInput(form.getByLabelText('判断文字'), '虚构条件');
      return { editor, form, input: form.getByLabelText(label), requests: revision ? revisions : creations, submit };
    }

    it.each([
      ...loneSurrogateCases,
      { name: '距上限差一个的合法字符后接孤立高位', input: '😀'.repeat(limit - 1) + loneSurrogate },
      { name: '达到上限的合法字符后接孤立高位', input: '😀'.repeat(limit) + loneSurrogate },
    ])('$name → 提示无效字符、保留草稿且不提交', async ({ input: value }) => {
      const user = userEvent.setup();
      const { editor, form, input, requests, submit } = await openForm(user);
      changeInput(input, value);
      expect.soft(form.queryByRole('alert')).toHaveTextContent(invalidUnicodeMessage);
      expect.soft(submit).toBeDisabled();
      await user.click(submit);
      await act(async () => { fireEvent.submit(editor); });
      expect(input).toHaveValue(value);
      expect(requests).toHaveLength(0);
    });

    it.each([
      { name: '完整 emoji', value: '😀', points: 1 },
      { name: `恰 ${limit} 个合法码点`, value: '😀𠀀'.repeat(limit / 2), points: limit },
    ])('$name → 仍可提交', async ({ value, points }) => {
      const user = userEvent.setup();
      const { form, input, requests, submit } = await openForm(user);
      changeInput(input, value);
      expect([...value]).toHaveLength(points);
      expect(input).toHaveValue(value);
      expect(form.queryByRole('alert')).toBeNull();
      expect(submit).toBeEnabled();
      await user.click(submit);
      await screen.findByText(`第 ${revision ? 2 : 1} 版笔记`);
      expect(requests).toEqual([expect.objectContaining({
        judgement: placeholder ? [] : [{ condition_text: '虚构条件', fulfilled: null, note: null, [key]: value }],
      })]);
    });
  });
});

const clearConfirmation = (no: number, count = 1) => `提交将清空第 ${no} 版已有的 ${count} 条判断，我已核对并确认`;
const malformedConfirmation = '我已核对异常判断并确认替换';

async function rebaseDraft(user: User, note = '本地短备注') {
  const form = await openDraft(user);
  changeInput(form.getByLabelText('备注'), note);
  changeInput(form.getByLabelText('复盘笔记'), '虚构本地笔记');
  const submit = form.getByTestId('review-version-submit');
  await user.click(submit);
  await user.click(await form.findByRole('button', { name: '改以第 2 版为底' }));
  return { form, submit };
}

describe('改底后清空判断的确认', () => {
  async function adoptRemoteJudgement(user: User) {
    const { revisions } = mockReviews(version(1), undefined, version(2, { judgement: [remoteJudgement] }));
    renderAt(DETAIL);
    const form = await openDraft(user);
    changeInput(form.getByLabelText('复盘笔记'), '虚构本地笔记');
    const submit = form.getByTestId('review-version-submit');
    await user.click(submit);
    await user.click(await form.findByRole('button', { name: '改以第 2 版为底' }));
    expect(form.getByLabelText('判断文字')).toHaveValue(remoteJudgement.condition_text);
    expect(revisions).toHaveLength(1);
    return { revisions, form, submit };
  }

  it.each(['移除判断', '清空判断文字'])('B01 改底采纳他端判断后%s，勾选才发送空数组', async (action) => {
    const user = userEvent.setup();
    const { revisions, form, submit } = await adoptRemoteJudgement(user);
    if (action === '移除判断') {
      await user.click(form.getByRole('button', { name: '移除第 1 条判断' }));
    } else {
      changeInput(form.getByLabelText('判断文字'), '');
    }
    expect(submit).toBeDisabled();
    await user.click(submit);
    await act(async () => { fireEvent.submit(screen.getByTestId('review-version-draft')); });
    expect(revisions.slice(1)).toHaveLength(0);
    const confirm = form.getByRole('checkbox', { name: clearConfirmation(2) });
    expect(confirm).not.toBeChecked();
    await user.click(confirm);
    await user.click(submit);
    await screen.findByText('第 3 版笔记');
    expect(revisions.slice(1)).toEqual([expect.objectContaining({ base_version_no: 2, judgement: [] })]);
  });

  it('B01 勾选清空后补回条件可直接提交，再删光须重新勾选', async () => {
    const user = userEvent.setup();
    const { revisions, form, submit } = await adoptRemoteJudgement(user);
    const remove = () => user.click(form.getByRole('button', { name: '移除第 1 条判断' }));
    await remove();
    await user.click(form.getByRole('checkbox', { name: clearConfirmation(2) }));
    await user.click(form.getByRole('button', { name: '添加判断' }));
    changeInput(form.getByLabelText('判断文字'), '补回的虚构条件');
    expect(form.queryByRole('checkbox')).toBeNull();
    expect(submit).toBeEnabled();
    await remove();
    expect(form.getByRole('checkbox', { name: clearConfirmation(2) })).not.toBeChecked();
    expect(submit).toBeDisabled();
    await act(async () => { fireEvent.submit(screen.getByTestId('review-version-draft')); });
    expect(revisions.slice(1)).toHaveLength(0);
  });

  it('N01 同版刷新保留相同内容的异常确认，新增合法判断后撤销且不能提交', async () => {
    const user = userEvent.setup();
    const malformed = { ...remoteJudgement, fulfilled: '虚构异常状态' };
    const { advance, revisions } = mockReviews(version(1), undefined, version(2, { judgement: [malformed] }));
    const client = renderAt(DETAIL);
    const { form, submit } = await rebaseDraft(user);
    const confirm = form.getByRole('checkbox', { name: malformedConfirmation });
    await user.click(confirm);
    const refresh = async (judgement: unknown, lessons: string) => {
      advance(version(2, { judgement, lessons }));
      await act(async () => { await client.invalidateQueries({ queryKey: reviewKeys.one(ID) }); });
      await within(screen.getByTestId('review-notes')).findByText(lessons);
    };
    await refresh([{ note: malformed.note, fulfilled: malformed.fulfilled, condition_text: malformed.condition_text }], '同判断刷新');
    expect(confirm).toBeChecked();
    expect(submit).toBeEnabled();
    await refresh([malformed, remoteJudgement], '新增判断刷新');
    expect(form.getAllByRole('checkbox')).toEqual([confirm]);
    expect(confirm).not.toBeChecked();
    expect(submit).toBeDisabled();
    await act(async () => { fireEvent.submit(screen.getByTestId('review-version-draft')); });
    expect(revisions.slice(1)).toHaveLength(0);
    await refresh([malformed], '恢复原判断');
    expect(confirm).not.toBeChecked();
  });

  it.each([
    { name: '短备注', note: '本地短备注' },
    { name: '纯空格备注', note: '   ' },
  ])('$name 占位行保留，勾选前零次新增 POST，勾选后以第 2 版发送空判断', async ({ note }) => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1), undefined, version(2, { judgement: [remoteJudgement] }));
    renderAt(DETAIL);
    const { form, submit } = await rebaseDraft(user, note);
    expect(form.getByLabelText('备注')).toHaveValue(note);
    expect(form.getByLabelText('判断文字')).toHaveValue('');
    expect(revisions).toHaveLength(1);
    expect.soft(form.queryByRole('checkbox', { name: clearConfirmation(2) })).not.toBeNull();
    expect.soft(submit).toBeDisabled();
    const editor = screen.getByTestId('review-version-draft');
    await user.click(submit);
    await act(async () => { fireEvent.submit(editor); });
    expect(revisions).toHaveLength(1);
    const confirmation = form.getByRole('checkbox', { name: clearConfirmation(2) });
    expect(confirmation).not.toBeChecked();
    await user.click(confirmation);
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText('第 3 版笔记');
    expect(revisions.slice(1)).toEqual([expect.objectContaining({ base_version_no: 2, judgement: [] })]);
  });

  it('改底后补条件可直接提交非空判断', async () => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1), undefined, version(2, { judgement: [remoteJudgement] }));
    renderAt(DETAIL);
    const { form, submit } = await rebaseDraft(user);
    changeInput(form.getByLabelText('判断文字'), '补全本地条件');
    expect(form.queryByRole('checkbox')).toBeNull();
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText('第 3 版笔记');
    expect(revisions.slice(1)).toEqual([expect.objectContaining({
      base_version_no: 2, judgement: [{ condition_text: '补全本地条件', fulfilled: null, note: '本地短备注' }],
    })]);
  });

  it('普通编辑手动删光判断仍可提交', async () => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1, { judgement: [remoteJudgement] }));
    renderAt(DETAIL);
    const form = await openDraft(user);
    await user.click(form.getByRole('button', { name: '移除第 1 条判断' }));
    expect(form.queryByRole('checkbox')).toBeNull();
    const submit = form.getByTestId('review-version-submit');
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText('第 2 版笔记');
    expect(revisions).toEqual([expect.objectContaining({ base_version_no: 1, judgement: [] })]);
  });

  it('改底时他端判断已空可直接提交', async () => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1), undefined, version(2, { lessons: '他端笔记' }));
    renderAt(DETAIL);
    const { form, submit } = await rebaseDraft(user);
    expect(form.queryByRole('checkbox')).toBeNull();
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText('第 3 版笔记');
    expect(revisions.slice(1)).toEqual([expect.objectContaining({ base_version_no: 2, judgement: [] })]);
  });

  it('再次 409 并改底后清空确认复位', async () => {
    const user = userEvent.setup();
    const { revisions } = mockReviews(version(1), undefined,
      version(2, { judgement: [remoteJudgement] }),
      version(3, { lessons: '他端第三版笔记', judgement: [remoteJudgement] }));
    renderAt(DETAIL);
    const { form, submit } = await rebaseDraft(user);
    await user.click(form.getByRole('checkbox', { name: clearConfirmation(2) }));
    await user.click(submit);
    await user.click(await form.findByRole('button', { name: '改以第 3 版为底' }));
    const confirmation = form.getByRole('checkbox', { name: clearConfirmation(3) });
    expect(confirmation).not.toBeChecked();
    expect(submit).toBeDisabled();
    await user.click(submit);
    expect(revisions).toHaveLength(2);
    await user.click(confirmation);
    await user.click(submit);
    await screen.findByText('第 4 版笔记');
    expect(revisions.slice(2)).toEqual([expect.objectContaining({ base_version_no: 3, judgement: [] })]);
  });

  it('后台刷新最新判断后，清空确认按新条数复位', async () => {
    const user = userEvent.setup();
    const { advance, revisions } = mockReviews(version(1), undefined, version(2, { judgement: [remoteJudgement] }));
    const client = renderAt(DETAIL);
    const { form, submit } = await rebaseDraft(user);
    await user.click(form.getByRole('checkbox', { name: clearConfirmation(2) }));
    expect(submit).toBeEnabled();
    advance(version(2, { judgement: [remoteJudgement, { ...remoteJudgement, condition_text: '他端补充判断' }] }));
    await act(async () => { await client.invalidateQueries({ queryKey: reviewKeys.one(ID) }); });
    expect(await form.findByRole('checkbox', { name: clearConfirmation(2, 2) })).not.toBeChecked();
    expect(submit).toBeDisabled();
    await user.click(submit);
    expect(revisions).toHaveLength(1);
  });

  it('最新判断格式异常时只用原有确认', async () => {
    const user = userEvent.setup();
    const malformed = { ...remoteJudgement, fulfilled: '异常状态' };
    const { revisions } = mockReviews(version(1), undefined, version(2, { judgement: [malformed] }));
    renderAt(DETAIL);
    const { form, submit } = await rebaseDraft(user);
    const confirmation = form.getByRole('checkbox', { name: malformedConfirmation });
    expect(form.getAllByRole('checkbox')).toEqual([confirmation]);
    expect(confirmation).not.toBeChecked();
    expect(submit).toBeDisabled();
    await user.click(confirmation);
    await user.click(submit);
    await screen.findByText('第 3 版笔记');
    expect(revisions.slice(1)).toEqual([expect.objectContaining({ base_version_no: 2, judgement: [] })]);
  });
});
