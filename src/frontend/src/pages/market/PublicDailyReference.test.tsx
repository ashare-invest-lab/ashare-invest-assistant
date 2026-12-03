import { act, fireEvent, render, screen } from '@testing-library/react';
import { apiGet } from '../../api/client';
import { PublicDailyReference } from './PublicDailyReference';

vi.mock('../../api/client', () => ({ apiGet: vi.fn() }));

it('按单只单日查询，四价与首次登记可读，切日期会丢弃迟到结果', async () => {
  const get = vi.mocked(apiGet);
  const price = { code: '999991.SH', trade_date: '2026-12-03',
    reference: { source: 'tdx_local', adj_type: 'none', open: '5.0501', high: '5.1502',
      low: '4.9503', close: '5.1204', first_registered_at: '2026-12-05T02:30:00Z' } };
  get.mockResolvedValueOnce(price);
  render(<PublicDailyReference back={() => {}} />);
  const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
  const submit = () => fireEvent.click(screen.getByRole('button', { name: '查询日线' }));
  expect(get).not.toHaveBeenCalled();
  change('证券代码', '999991'); change('交易日', '2026-12-03'); submit();
  expect(await screen.findByText('5.1204')).toBeVisible();
  for (const value of ['5.0501', '5.1502', '4.9503', '2026-12-05 10:30']) expect(screen.getByText(value)).toBeVisible();
  expect(get).toHaveBeenCalledWith('/market/local-daily-reference', { code: '999991.SH', day: '2026-12-03' }, expect.any(AbortSignal));

  let complete!: (v: unknown) => void;
  get.mockImplementationOnce(() => new Promise(resolve => { complete = resolve; }));
  change('交易日', '2026-12-02'); submit(); change('市场', 'SZ');
  expect(get.mock.calls[1][2]?.aborted).toBe(true);
  await act(async () => complete(price));
  expect(screen.queryByText('5.1204')).toBeNull();
  get.mockResolvedValueOnce({ code: '999991.SZ', trade_date: '2026-12-02', reference: null });
  submit();
  expect(await screen.findByText(/没有可核的公共通达信日线/)).toBeVisible();
  expect(screen.getByText(/999991.SZ · 2026-12-02/)).toBeVisible();
});
