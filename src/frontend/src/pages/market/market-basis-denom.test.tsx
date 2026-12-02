import { render, screen } from '@testing-library/react';
import type { MarketBasis as MarketBasisData } from '../../api/types';
import { MARKET_OVERVIEW } from '../../mocks/marketFixtures';
import { MarketBasis } from './MarketBasis';

const closeBasis: MarketBasisData = {
  ...MARKET_OVERVIEW.basis!,
  mode: 'close',
  eligible: 2,
  observed: 1,
  trading: 0,
  suspended: 1,
  missing: 0,
};

function renderPanel(overrides: Partial<MarketBasisData> = {}) {
  render(<MarketBasis m={{ ...MARKET_OVERVIEW, indices: [], basis: { ...closeBasis, ...overrides } }} />);
  return screen.getByTestId('market-basis');
}

describe('MarketBasis 覆盖率', () => {
  it('收盘计入停牌达到完整覆盖，并保留后端原始计数', () => {
    const panel = renderPanel();
    expect(panel).toHaveTextContent('覆盖率：100.0%');
    expect(panel).toHaveTextContent('资格池家数：2');
    expect(panel).toHaveTextContent('已观察家数：1');
    expect(panel).toHaveTextContent('成交家数：0');
    expect(panel).toHaveTextContent('停牌家数：1');
    expect(panel).toHaveTextContent('缺失家数：0');
  });

  it('收盘停牌数缺失时显示占位符', () => {
    const panel = renderPanel({ suspended: null });
    expect(panel).toHaveTextContent('覆盖率：—');
    expect(panel).not.toHaveTextContent(/NaN|undefined|Infinity/);
  });

  const cases: [string, Partial<MarketBasisData>, string][] = [
    ['收盘部分覆盖', { eligible: 5, observed: 2, trading: 2, suspended: 1, missing: 2 }, '60.0%'],
    ['收盘无停牌', { eligible: 3, observed: 3, trading: 3, suspended: 0, missing: 0 }, '100.0%'],
    ['盘中停牌已计入已观察', { mode: 'intraday', eligible: 4, observed: 3, trading: 2, suspended: 1, missing: 1 }, '75.0%'],
    ['模式为空时沿用已观察', { mode: null, eligible: 4, observed: 2, missing: 2 }, '50.0%'],
    ['未知模式沿用已观察', { mode: 'future_mode' as MarketBasisData['mode'], eligible: 4, observed: 2, missing: 2 }, '50.0%'],
    ['收盘覆盖家数超过资格池', { observed: 2 }, '—'],
    ['收盘覆盖家数为负', { observed: -2 }, '—'],
    ['收盘覆盖家数非有限', { observed: Infinity }, '—'],
    ['收盘已观察数缺失', { observed: null }, '—'],
    ['资格池为零', { eligible: 0, observed: 0, suspended: 0 }, '—'],
    ['资格池缺失', { eligible: null }, '—'],
    ['收盘全停牌仍完整覆盖', { observed: 0, trading: 0, suspended: 2, missing: 0 }, '100.0%'],
  ];

  it.each(cases)('%s', (_name, overrides, percentage) => {
    expect(renderPanel(overrides)).toHaveTextContent(`覆盖率：${percentage}`);
  });
});
