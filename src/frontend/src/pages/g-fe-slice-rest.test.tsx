import { fireEvent, render, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { MemoryRouter, Route, Routes } from 'react-router';
import { AppProviders } from '../app/AppProviders';
import { makeQueryClient } from '../app/queryClient';
import { BottomPanel } from '../features/terminal/BottomPanel';
import { DAILY_REPORT_LIST, REASONS, SIGNAL_EVENTS, suggestionOf } from '../mocks/fixtures';
import { server } from '../mocks/server';
import { mockLoginAs } from '../mocks/session';
import { SuggestionDetailPage } from './SuggestionDetailPage';

// 虚构的本地 MSW 夹具。
const event = SIGNAL_EVENTS[0];
const dailyReport = DAILY_REPORT_LIST[0];
const reason = REASONS.find((r) => r.status === 'released')!;
const suggestion = suggestionOf(reason.security_code)!;

beforeEach(() => mockLoginAs('demo_user'));

it.each([
  ...[
    ['abc', 'abc'], ['2026-11-02', '2026-11-02'], ['—', '—'],
    ['2026-11-02T99:99:00+08:00', '2026-11-02 99:99'],
    ['2026-11-02T24:00:00+08:00', '2026-11-02 24:00'],
    ['2026-11-02T10:60:00+08:00', '2026-11-02 10:60'],
    ['2026-11-02T10:31:60+08:00', '2026-11-02 10:31:60'],
    ['prefix 2026-11-02 10:31', 'prefix 2026-11-02 10:31'], ['', ''],
  ].map(([at, title]) => ({
    at, clock: '—', title, releasedAt: at, releasedClock: '—', releasedTitle: title,
  })),
  {
    at: '2026-11-02T09:13:00+08:00', clock: '09:13', title: '2026-11-02 09:13',
    releasedAt: '2026-11-02T16:47:25+08:00', releasedClock: '16:47:25', releasedTitle: '2026-11-02 16:47:25',
  },
  {
    at: '2026-11-02T09:13:25+08:00', clock: '09:13:25', title: '2026-11-02 09:13:25',
    releasedAt: '2026-11-02T16:47:00+08:00', releasedClock: '16:47', releasedTitle: '2026-11-02 16:47',
  },
  ...['2026-11-02T15:00+08:00', '2026-11-02T07:00Z'].map((at) => ({
    at, clock: '15:00', title: '2026-11-02 15:00', releasedAt: at, releasedClock: '15:00', releasedTitle: '2026-11-02 15:00',
  })),
  ...[
    ['2026-11-02T16:00+08:00', '2026-11-02 16:00', '16:00'],
    ['2026-11-02T16:00:00.000500Z', '2026-11-03 00:00', '00:00'],
    ['2026-11-02T16:00Z', '2026-11-03 00:00', '00:00'],
    ['2026-11-03T00:00+08:00', '2026-11-03 00:00', '00:00'],
    ['2026-11-02T16:00:05.123456Z', '2026-11-03 00:00:05', '00:00:05'],
  ].map(([at, title, clock]) => ({ at, title, clock, releasedAt: at, releasedTitle: title, releasedClock: clock })),
])('事件、日报和不可执行原因的时点 "$at"', async ({ at, clock, title, releasedAt, releasedClock, releasedTitle }) => {
  server.use(
    http.get('/api/v1/signals', () => HttpResponse.json({ items: [{ ...event, at }], next_cursor: null })),
    http.get('/api/v1/daily-reports', () => HttpResponse.json({ items: [{ ...dailyReport, generated_at: at }], next_cursor: null })),
    http.get('/api/v1/non-executable-reasons', () => HttpResponse.json({ items: [{
      ...reason,
      detected_at: at,
      released_at: releasedAt,
      release_condition: { ...reason.release_condition, check_on: ['tick'], machine_checkable: true },
    }] })),
  );
  render(
    <AppProviders client={makeQueryClient(true)}>
      <MemoryRouter initialEntries={[`/suggestions/${suggestion.id}`]}>
        <BottomPanel selected={event.security_code} onSelect={vi.fn()} />
        <Routes><Route path="/suggestions/:id" element={<SuggestionDetailPage />} /></Routes>
      </MemoryRouter>
    </AppProviders>,
  );

  const bottomPanel = within(screen.getByTestId('bottom-panel'));
  const eventMessage = await bottomPanel.findByText(event.message);
  const eventTime = eventMessage.closest('.event-row')?.firstElementChild;
  expect(eventTime?.textContent).toBe(clock);
  expect(eventTime?.getAttribute('title')).toBe(title);

  fireEvent.click(bottomPanel.getByRole('tab', { name: '盘后日报' }));
  const reportTime = await bottomPanel.findByText(`生成 ${clock}`);
  expect(reportTime.textContent).toBe(`生成 ${clock}`);
  expect(reportTime.getAttribute('title')).toBe(title);

  const reasonRow = await screen.findByTestId(`sg-reason-${reason.id}`);
  const reasonTimes = reasonRow.querySelector('.muted.small');
  const expectedReleaseText = releasedAt ? ` · 解除 ${releasedClock}` : '';
  expect(reasonTimes?.textContent).toBe(`检查时机：盘中每轮 · 系统自动检查 · 检出 ${clock}${expectedReleaseText}`);
  const timeSpans = reasonTimes?.querySelectorAll('span');
  expect(timeSpans).toHaveLength(releasedAt ? 2 : 1);
  expect(timeSpans?.[0]?.textContent).toBe(clock);
  expect(timeSpans?.[0]?.getAttribute('title')).toBe(title);
  if (releasedAt) {
    expect(timeSpans?.[1]?.textContent).toBe(releasedClock);
    expect(timeSpans?.[1]?.getAttribute('title')).toBe(releasedTitle);
  }
});

it.each([
  [null, '—', ''],
  [undefined, '—', ''],
  [123, '—', '—'],
])('事件、日报、检出时点运行时值 %s 的正文/title 符合空值约定', async (value, expectedText, expectedTitle) => {
  server.use(
    http.get('/api/v1/signals', () => HttpResponse.json({ items: [{ ...event, at: value }], next_cursor: null })),
    http.get('/api/v1/daily-reports', () => HttpResponse.json({ items: [{ ...dailyReport, generated_at: value }], next_cursor: null })),
    http.get('/api/v1/non-executable-reasons', () => HttpResponse.json({ items: [{
      ...reason,
      detected_at: value,
      released_at: value,
      release_condition: { ...reason.release_condition, check_on: ['tick'], machine_checkable: true },
    }] })),
  );
  render(
    <AppProviders client={makeQueryClient(true)}>
      <MemoryRouter initialEntries={[`/suggestions/${suggestion.id}`]}>
        <BottomPanel selected={event.security_code} onSelect={vi.fn()} />
        <Routes><Route path="/suggestions/:id" element={<SuggestionDetailPage />} /></Routes>
      </MemoryRouter>
    </AppProviders>,
  );

  const bottomPanel = within(screen.getByTestId('bottom-panel'));
  const eventMessage = await bottomPanel.findByText(event.message);
  const eventTime = eventMessage.closest('.event-row')?.firstElementChild;
  expect(eventTime?.textContent).toBe(expectedText);
  expect(eventTime?.getAttribute('title')).toBe(expectedTitle);

  fireEvent.click(bottomPanel.getByRole('tab', { name: '盘后日报' }));
  const reportTime = await bottomPanel.findByText(`生成 ${expectedText}`);
  expect(reportTime.textContent).toBe(`生成 ${expectedText}`);
  expect(reportTime.getAttribute('title')).toBe(expectedTitle);

  const reasonRow = await screen.findByTestId(`sg-reason-${reason.id}`);
  const reasonTimes = reasonRow.querySelector('.muted.small');
  const expectedRelease = value ? ` · 解除 ${expectedText}` : '';
  expect(reasonTimes?.textContent).toBe(`检查时机：盘中每轮 · 系统自动检查 · 检出 ${expectedText}${expectedRelease}`);
  const timeSpans = reasonTimes?.querySelectorAll('span');
  expect(timeSpans).toHaveLength(value ? 2 : 1);
  expect(timeSpans?.[0]?.textContent).toBe(expectedText);
  expect(timeSpans?.[0]?.getAttribute('title')).toBe(expectedTitle);
  if (value) {
    expect(timeSpans?.[1]?.textContent).toBe(expectedText);
    expect(timeSpans?.[1]?.getAttribute('title')).toBe(expectedTitle);
  }
});
