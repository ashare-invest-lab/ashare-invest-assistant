import { fireEvent, render, screen, within } from '@testing-library/react';
import type { DailyReportStock, Gap } from '../../api/types';
import { DailyDimensions } from './DailyDimensions';

const code = '999991.SH';

function renderGaps(gaps: Gap[]) {
  const stock: DailyReportStock = {
    security_code: code, name: '合成股票', close: null, change_pct: null,
    data_status: 'unavailable', max_risk_level: null, suggestion_id: null,
    suggestion: null, change_from_previous: null, change_fields: [],
    highlights: [], invalidation: [], next_watch: [], analysis_snapshot_id: 'synthetic-snapshot',
    dimensions: [{
      dimension: 'technical', data_as_of: null, data_status: 'unavailable',
      facts: [], feature_refs: [], gaps,
    }],
  };
  render(<DailyDimensions stock={stock} evidence={[]} />);
  const disclosure = screen.getByTestId('dimensions-' + code);
  fireEvent.click(within(disclosure).getByText('六维事实与缺口（不是策略结论）'));
  return within(disclosure).getByTestId('dimension-' + code + '-technical');
}

it.each([
  ['adjust_no_bars', '没有行情：当日没有可用的最终日线'],
  ['adjust_calendar_incomplete', '日历未齐：窗口里的交易日历不完整'],
  ['adjust_board_missing', '板块映射缺失：证券主数据里没有这个代码的板块'],
  ['adjust_licence_unbound', '证照未绑定：当日行情不属于本次报告可用的证照'],
  ['adjust_reader_refused', '读者拒冻：复权证明未通过核验'],
  ['adjust_proof_missing', '证明缺失：麦蕊权息记录与后复权日线的双证未能互证'],
  ['adjust_held', '按设计保留缺口'],
  ['adjust_not_run', '功能或调度未做：当日未完成复权放行'],
])('显示 %s 的文案并省略通用后缀', (issue, detail) => {
  const section = renderGaps([{
    key: 'f.close_qfq', reason: 'no_source', message: '六维事实缺口：' + issue,
  }]);
  expect(within(section).getByText('缺口 · 前复权收盘价：' + detail)).toBeVisible();
  expect(section).not.toHaveTextContent('（无数据源）');
});

it('RSI 预热仍显示原有缺口', () => {
  const section = renderGaps([{
    key: 'f.rsi14', reason: 'no_source', message: '六维事实缺口：missing_input_or_warmup',
  }]);
  expect(within(section).getByText(
    '缺口 · 14日相对强弱指标（RSI）：缺少输入数据或历史数据不足（无数据源）',
  )).toBeVisible();
});
