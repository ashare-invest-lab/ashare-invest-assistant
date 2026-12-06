import { fireEvent, render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter } from 'react-router';
import { clearEtagCache } from '../../api/client';
import type { RestrictionPage } from '../../api/restrictionQueries';
import type { NonExecutableReason, Paged, Restriction } from '../../api/types';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { server } from '../../mocks/server';
import { RestrictionsPage } from './RestrictionsPage';

const REASONS_API = '/api/v1/non-executable-reasons';
const RESTRICTIONS_API = '/api/v1/restrictions';
const REASONS_SECTION = 'same-template-cooldown-reasons';
const REASONS_EMPTY = '当前无同模板冷却原因';
const RESTRICTIONS_EMPTY = '暂无限制项。你可以在上方新增禁投、冷静期或屏蔽。';

const restriction = {
  id: 'manual-1',
  kind: 'blocklist',
  target_type: 'security',
  target_id: '999995.SH',
  name: '虚构手工限制',
  reason: null,
  until: null,
  created_at: '2026-12-01T09:00:00+08:00',
  status: 'active',
  removed_at: null,
} satisfies Restriction;

function cooldownReason(id: string, securityCode: string, at = '2026-12-07T15:00:00+08:00'): NonExecutableReason {
  return {
    id,
    signal_id: `signal-${id}`,
    security_code: securityCode,
    name: '虚构冷却证券',
    code: 'SAME_TEMPLATE_COOLDOWN',
    description: '前序候选仍在同模板冷却窗口内',
    evidence: [],
    release_condition: {
      kind: 'time',
      expr: null,
      at,
      event: null,
      action: null,
      check_on: ['schedule'],
      human_text: '同模板同证券冷却至到期交易日15:00（北京时间）',
      machine_checkable: true,
    },
    status: 'active',
    detected_at: '2026-12-03T10:00:00+08:00',
    released_at: null,
    release_evidence: null,
    released_by: 'system',
  };
}

function reasonPage(items: NonExecutableReason[], next_cursor: string | null = null) {
  return HttpResponse.json<Paged<NonExecutableReason>>({ items, next_cursor });
}

function restrictionPage(items: Restriction[], next_cursor: string | null = null) {
  return HttpResponse.json<RestrictionPage>({ items, next_cursor, gaps: [] });
}

function renderPage() {
  const qc = makeQueryClient(true);
  const page = (session: string) => (
    <AppProviders client={qc}>
      <MemoryRouter key={session}><RestrictionsPage /></MemoryRouter>
    </AppProviders>
  );
  const view = render(page('first'));
  return { qc, switchSession: () => view.rerender(page('second')) };
}

const reasonsSection = () => within(screen.getByTestId(REASONS_SECTION));
const restrictionsTable = () => within(screen.getByTestId('restrictions-table'));

beforeEach(() => {
  server.use(http.get(RESTRICTIONS_API, () => restrictionPage([])));
});

it.each([
  { state: '主表为空', items: [], shown: RESTRICTIONS_EMPTY },
  { state: '主表已有记录', items: [restriction], shown: restriction.name },
])('M1206-CD-01 $state 时仍显示原因加载中', async ({ items, shown }) => {
  let finishResponse!: () => void;
  const pending = new Promise<void>((resolve) => { finishResponse = resolve; });
  server.use(
    http.get(RESTRICTIONS_API, () => restrictionPage(items)),
    http.get(REASONS_API, async () => {
      await pending;
      return reasonPage([]);
    }),
  );
  renderPage();

  try {
    expect(await restrictionsTable().findByText(shown)).toBeVisible();
    expect(reasonsSection().getByText(/加载中/)).toBeVisible();
    expect(reasonsSection().queryByText(REASONS_EMPTY)).not.toBeInTheDocument();
  } finally {
    finishResponse();
  }
  expect(await reasonsSection().findByText(REASONS_EMPTY)).toBeVisible();
});

it('M1206-CD-01 原因请求成功返回空列表时显示独立空态', async () => {
  server.use(http.get(REASONS_API, () => reasonPage([])));
  renderPage();

  expect(await restrictionsTable().findByText(RESTRICTIONS_EMPTY)).toBeVisible();
  const section = reasonsSection();
  expect(await section.findByText(REASONS_EMPTY)).toBeVisible();
  expect(section.queryByText(RESTRICTIONS_EMPTY)).not.toBeInTheDocument();
  expect(section.queryByText(/无法读取/)).not.toBeInTheDocument();
});

it('M1206-CD-01 独立续页并合并两页原因及解除时点', async () => {
  const first = cooldownReason('first', '999991.SH');
  const second = cooldownReason('second', '999992.SH', '2026-12-08T07:00:00Z');
  const secondRestriction = { ...restriction, id: 'manual-2', kind: 'mute', name: '下一页手工限制' } satisfies Restriction;
  const reasonParams: URLSearchParams[] = [];
  const restrictionCursors: (string | null)[] = [];
  server.use(
    http.get(REASONS_API, ({ request }) => {
      const params = new URL(request.url).searchParams;
      reasonParams.push(params);
      return params.get('cursor') === 'reason-page-2' ? reasonPage([second]) : reasonPage([first], 'reason-page-2');
    }),
    http.get(RESTRICTIONS_API, ({ request }) => {
      const cursor = new URL(request.url).searchParams.get('cursor');
      restrictionCursors.push(cursor);
      return cursor === 'manual-page-2' ? restrictionPage([secondRestriction]) : restrictionPage([restriction], 'manual-page-2');
    }),
  );
  renderPage();

  expect(await screen.findByTestId('same-template-cooldown-first')).toHaveTextContent(first.security_code);
  expect(await restrictionsTable().findByText(restriction.name)).toBeVisible();
  const section = reasonsSection();
  expect(section.queryByText(second.security_code)).not.toBeInTheDocument();
  fireEvent.click(section.getByRole('button', { name: '加载更多' }));

  expect(await section.findByTestId('same-template-cooldown-second')).toHaveTextContent(second.security_code);
  expect(section.getByText(first.security_code)).toBeVisible();
  expect(section.getByTestId('same-template-release-second')).toHaveTextContent('2026-12-08 15:00');
  expect(restrictionCursors).toEqual([null]);

  fireEvent.click(screen.getByTestId('restrictions-pager-more'));
  expect(await restrictionsTable().findByText(secondRestriction.name)).toBeVisible();
  expect(restrictionsTable().getByText(restriction.name)).toBeVisible();
  expect(restrictionCursors).toEqual([null, 'manual-page-2']);
  expect(reasonParams.map((params) => params.get('cursor'))).toEqual([null, 'reason-page-2']);
  for (const params of reasonParams) {
    expect(params.get('status')).toBe('active');
    expect(params.get('code')).toBe('SAME_TEMPLATE_COOLDOWN');
    expect(params.has('signal_ids')).toBe(false);
    expect(params.has('suggestion_id')).toBe(false);
  }
});

it('M1206-CD-01 主表有记录时原因首屏失败仍显示无法读取并可重试', async () => {
  const reason = cooldownReason('recovered', '999991.SH');
  let requests = 0;
  server.use(
    http.get(RESTRICTIONS_API, () => restrictionPage([restriction])),
    http.get(REASONS_API, () => ++requests === 1 ? new HttpResponse(null, { status: 503 }) : reasonPage([reason])),
  );
  renderPage();

  expect(await restrictionsTable().findByText(restriction.name)).toBeVisible();
  const section = reasonsSection();
  expect(await section.findByRole('alert')).toHaveTextContent('无法读取');
  expect(section.queryByText(REASONS_EMPTY)).not.toBeInTheDocument();
  fireEvent.click(section.getByRole('button', { name: /^重\s*试$/ }));

  expect(await section.findByText(reason.security_code)).toBeVisible();
  expect(section.queryByRole('alert')).not.toBeInTheDocument();
  expect(requests).toBe(2);
});

it('M1206-CD-01 主表为空时原因查询失败仍显示无法读取', async () => {
  server.use(http.get(REASONS_API, () => new HttpResponse(null, { status: 503 })));
  renderPage();

  expect(await restrictionsTable().findByText(RESTRICTIONS_EMPTY)).toBeVisible();
  const section = reasonsSection();
  expect(await section.findByRole('alert')).toHaveTextContent('无法读取');
  expect(section.queryByText(REASONS_EMPTY)).not.toBeInTheDocument();
  expect(section.queryByText(RESTRICTIONS_EMPTY)).not.toBeInTheDocument();
});

it('M1206-CD-01 原因下一页失败时保留第一页并可重试下一页', async () => {
  const first = cooldownReason('first', '999991.SH');
  const second = cooldownReason('second', '999992.SH');
  const cursors: (string | null)[] = [];
  server.use(http.get(REASONS_API, ({ request }) => {
    const cursor = new URL(request.url).searchParams.get('cursor');
    cursors.push(cursor);
    if (!cursor) return reasonPage([first], 'reason-page-2');
    return cursors.length === 2 ? new HttpResponse(null, { status: 503 }) : reasonPage([second]);
  }));
  renderPage();

  expect(await screen.findByTestId('same-template-cooldown-first')).toBeVisible();
  const section = reasonsSection();
  fireEvent.click(section.getByRole('button', { name: '加载更多' }));

  expect(await section.findByRole('alert')).toHaveTextContent('下一页加载失败');
  expect(section.getByText(first.security_code)).toBeVisible();
  expect(section.queryByText(REASONS_EMPTY)).not.toBeInTheDocument();
  fireEvent.click(section.getByRole('button', { name: /^重\s*试$/ }));

  expect(await section.findByText(second.security_code)).toBeVisible();
  expect(section.getByText(first.security_code)).toBeVisible();
  expect(section.queryByRole('alert')).not.toBeInTheDocument();
  expect(cursors).toEqual([null, 'reason-page-2', 'reason-page-2']);
});

it('M1206-CD-01 切用户并清缓存后仅展示新用户的原因', async () => {
  const first = cooldownReason('old-session', '999993.SH');
  const second = cooldownReason('new-session', '999994.SH');
  let currentReason = first;
  server.use(http.get(REASONS_API, () => reasonPage([currentReason])));
  const { qc, switchSession } = renderPage();

  expect(await screen.findByText(first.security_code)).toBeVisible();
  currentReason = second;
  clearEtagCache();
  qc.clear();
  switchSession();

  expect(screen.queryByText(first.security_code)).not.toBeInTheDocument();
  expect(await screen.findByText(second.security_code)).toBeVisible();
  expect(reasonsSection().queryByText(first.security_code)).not.toBeInTheDocument();
});
