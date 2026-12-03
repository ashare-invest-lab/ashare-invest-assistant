import { render, screen } from '@testing-library/react';
import type { TView } from '../../api/types';
import { TViewCell } from './tView';

const code = '999991.SH';
const emptyMetrics: TView = {
  vwap: null, dev_pct: null, volume_ratio: null, base_qty: '1000', sellable_qty: '800',
  data_status: 'partial', as_of: '2042-03-18T09:34:00+08:00', gaps: [],
};

it('做 T 量比格显示历史 5 日无成交原文', () => {
  render(<TViewCell code={code} t={{
    ...emptyMetrics,
    gaps: [{ key: 't_view.volume_ratio', reason: 'no_source', message: '历史 5 日无成交' }],
  }} />);
  expect(screen.getByTestId(`t-view-${code}-vr`)).toHaveTextContent(/^历史 5 日无成交$/);
});

it('做 T 均价和量比格各自显示单位待核，偏离格显示破折号', () => {
  render(<TViewCell code={code} t={{
    ...emptyMetrics,
    gaps: [
      { key: 't_view.vwap', reason: 'no_source', message: '单位待核' },
      { key: 't_view.volume_ratio', reason: 'no_source', message: '单位待核' },
    ],
  }} />);
  expect(screen.getByTestId(`t-view-${code}-vwap`)).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId(`t-view-${code}-vr`)).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId(`t-view-${code}-dev`)).toHaveTextContent(/^—$/);
});

it('做 T 无指标缺口时均价、偏离和量比保留数值', () => {
  render(<TViewCell code={code} t={{
    ...emptyMetrics, vwap: '12.5001', dev_pct: '0.5900', volume_ratio: '1.30', data_status: 'fresh',
  }} />);
  expect(screen.getByTestId(`t-view-${code}-vwap`)).toHaveTextContent(/^12\.5001$/);
  expect(screen.getByTestId(`t-view-${code}-dev`)).toHaveTextContent(/^\+0\.59%$/);
  expect(screen.getByTestId(`t-view-${code}-vr`)).toHaveTextContent(/^1\.30$/);
});
