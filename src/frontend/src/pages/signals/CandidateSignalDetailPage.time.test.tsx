import { render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { qk } from '../../api/queries';
import { sgk } from '../../api/signalQueries';
import { AppProviders } from '../../app/AppProviders';
import { makeQueryClient } from '../../app/queryClient';
import { CANDIDATE_SIGNALS, REASONS, uid } from '../../mocks/fixtures';
import { CandidateSignalDetailPage } from './CandidateSignalDetailPage';

const signal = { ...CANDIDATE_SIGNALS[0], security_code: '999991.SH', name: '合成候选' };
function reason(id: number, detected_at?: string, status = 'active') {
  return { ...REASONS[0], signal_id: signal.id, security_code: signal.security_code, name: signal.name,
    id: uid(id), detected_at, status };
}

function mountReasons(items: ReturnType<typeof reason>[]) {
  const client = makeQueryClient(true);
  client.setQueryData(qk.candidateSignal(signal.id), signal);
  client.setQueryData(sgk.reasonsAll(signal.id), { items });
  client.setQueryData(qk.candidateSignals(signal.security_code), { items: [] });
  render(<AppProviders client={client}><MemoryRouter initialEntries={['/candidate-signals/' + signal.id]}>
    <Routes><Route path="/candidate-signals/:id" element={<CandidateSignalDetailPage />} /></Routes>
  </MemoryRouter></AppProviders>);
  return within(screen.getByTestId('signal-reasons'));
}

it('T-M1206-TZ-01 FE2 状态优先，同状态按微秒倒序，等价和畸形值各自稳定', () => {
  const items = [
    reason(1, '2026-11-07T02:04:05.123456+08:00'), reason(2, '2026-11-06T18:04:05.123457Z'),
    reason(3, '2026-11-06T18:04:05.1Z'), reason(4, '2026-11-07T02:04:05.100000+08:00'),
    reason(5, 'bad-time'), reason(6, '2026-11-06T18:04:05.123456'),
    reason(7, '2026-11-08T00:00:00Z', 'obsolete'), reason(8, '2026-11-09T00:00:00Z', 'released'),
  ];
  const cards = mountReasons(items).getAllByTestId(/^reason-/);
  expect(cards.map(card => card.dataset.testid)).toEqual([2, 1, 3, 4, 5, 6, 8, 7].map(i => 'reason-' + uid(i)));
});

it('T-M1206-TZ-01 FE2 缺失时点置于同状态末尾', () => {
  const cards = mountReasons([reason(1, '2026-11-06T18:04:05Z'), reason(2)]).getAllByTestId(/^reason-/);
  expect(cards.map(card => card.dataset.testid)).toEqual([1, 2].map(i => 'reason-' + uid(i)));
});

it('T-M1206-TZ-01 FE2 空原因列表', () => {
  expect(mountReasons([]).getByText('没有不可执行原因')).toBeVisible();
});
