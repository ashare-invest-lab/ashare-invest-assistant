import { render, screen, within } from '@testing-library/react';
import type { TView } from '../api/types';
import { TViewCell } from './today/tView';
import { tViewHints } from './today/tViewModel';

const code = '999993.SH';
const testId = `t-view-${code}`;
const view: TView = {
  vwap: '10.00',
  dev_pct: '0.0000',
  volume_ratio: '3.00',
  base_qty: '100',
  sellable_qty: '100',
  data_status: 'fresh',
  as_of: '2041-05-07T15:00:00+08:00',
  gaps: [],
};

it('已核股量的合成均价和零偏离展示为 10.00 和 0.00%', () => {
  render(<TViewCell code={code} t={view} volumeUnit="share" />);

  expect(screen.getByTestId(`${testId}-vwap`)).toHaveTextContent(/^10\.00$/);
  expect(screen.getByTestId(`${testId}-dev`)).toHaveTextContent(/^0\.00%$/);
});

it('单位待核隐藏均价与偏离的数字，并关闭全部达标提示', () => {
  const reached = { ...view, vwap: '1000.00', dev_pct: '-99.0000', volume_ratio: '1234.50', dev_pct_threshold: '2', volume_ratio_threshold: '2' };
  expect(tViewHints(reached, 'share')).toHaveLength(2);
  expect(tViewHints(reached)).toHaveLength(2);
  render(<TViewCell code={code} t={reached} volumeUnit="unverified" />);

  expect(screen.getByTestId(`${testId}-vwap`)).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId(`${testId}-dev`)).toHaveTextContent(/^单位待核$/);
  expect(screen.getByTestId(`${testId}-vr`)).toHaveTextContent(/^1,234\.50$/);
  expect(screen.queryByTestId(`${testId}-hint`)).not.toBeInTheDocument();
  expect(tViewHints(reached, 'unverified')).toEqual([]);
});

it('缺分钟时量比单显缺项及后端原因，同一行保留收盘价、成交额和已有指标', () => {
  const message = '示例后端消息：缺少分钟数据';
  const partial: TView = {
    ...view,
    volume_ratio: null,
    data_status: 'partial',
    gaps: [{ key: 't_view.volume_ratio', reason: 'no_source', message }],
  };
  render(
    <table>
      <tbody>
        <tr>
          <td>收盘价 10.00</td>
          <td>成交额 1000</td>
          <td><TViewCell code={code} t={partial} /></td>
        </tr>
      </tbody>
    </table>,
  );

  const row = screen.getByRole('row');
  expect(within(row).getByText('收盘价 10.00')).toBeVisible();
  expect(within(row).getByText('成交额 1000')).toBeVisible();
  expect(within(row).getByTestId(`${testId}-vwap`)).toHaveTextContent(/^10\.00$/);
  expect(within(row).getByTestId(`${testId}-dev`)).toHaveTextContent(/^0\.00%$/);
  expect(within(row).getByTestId(`${testId}-avail`)).toHaveTextContent('今日可用底仓 100 股');
  const ratio = within(row).getByTestId(`${testId}-vr`);
  expect(ratio).toHaveTextContent(/^—$/);
  const gap = within(row).getByTestId(`${testId}-gaps`);
  expect(gap).toBeVisible();
  expect(gap).toHaveTextContent(message);
  expect(ratio.parentElement).toContainElement(gap);
  expect(row).not.toHaveTextContent(/部分数据缺失|数据暂不可用/);
  expect(within(row).queryByTestId(`${testId}-status`)).not.toBeInTheDocument();
});
