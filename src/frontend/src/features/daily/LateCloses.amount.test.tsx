import { fireEvent, render, screen, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { apiGet } from '../../api/client';
import type { DailyReport } from '../../api/types';
import { LateCloses } from './LateCloses';

vi.mock('../../api/client', () => ({ apiGet: vi.fn() }));

it('labels the late amount separately and preserves its decimal text, zero and missing value', async () => {
  const day = '2042-02-07';
  const received = day + 'T20:00:40+08:00';
  const amounts = ['1234.5678', '0.0000', null];
  const stocks = amounts.map((_, i) => ({
    security_code: `99999${i}.SH`, name: `合成证券 ${i}`, close: null, change_from_previous: null,
  }));
  const report = { date: day, generated_at: day + 'T17:30:04+08:00', account_id: null, stocks } as DailyReport;
  vi.mocked(apiGet).mockResolvedValue({
    checked_at: received, licence_available: true,
    items: stocks.map((stock, i) => ({
      security_code: stock.security_code, close: '13.4000', fetched_at: received, amount: amounts[i],
    })),
  });
  render(<LateCloses report={report} owner="synthetic" />);
  fireEvent.click(screen.getByRole('button', { name: '查看定稿后正式收盘价' }));
  const table = await screen.findByRole('table', { name: '定稿后正式价格对照' });
  expect(within(table).getByRole('columnheader', { name: '成交额（单位待核）' })).toBeInTheDocument();
  expect(within(table).getByText('1234.5678')).toBeInTheDocument();
  expect(within(table).getByText('0.0000')).toBeInTheDocument();
  expect(within(table).getByRole('row', { name: /合成证券 2/ })).toHaveTextContent('—');
  expect(screen.getByText(/日报缺口与盈亏沿用定稿值/)).toBeInTheDocument();
});
