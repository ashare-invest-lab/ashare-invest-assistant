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
    expect(panel).toHaveTextContent('收盘已核实比例（含停牌）：100.0%');
    expect(panel).toHaveTextContent('有效收盘覆盖率：—（缺少分交易所统计）');
    expect(panel).toHaveTextContent('资格池家数：2');
    expect(panel).toHaveTextContent('已观察家数：1');
    expect(panel).toHaveTextContent('成交家数：0');
    expect(panel).toHaveTextContent('停牌家数：1');
    expect(panel).toHaveTextContent('缺失家数：0');
  });

  it('分列北交所有价与整根齐备家数', () => {
    const panel = renderPanel({ bj_priced: 3, bj_complete: 1 });
    expect(panel).toHaveTextContent('北交所有价 3 只 · 整根齐备 1 只');
  });

  it('收盘停牌数缺失时显示占位符', () => {
    const panel = renderPanel({ suspended: null });
    expect(panel).toHaveTextContent('收盘已核实比例（含停牌）：—');
    expect(panel).not.toHaveTextContent(/NaN|undefined|Infinity/);
  });

  const cases: [string, Partial<MarketBasisData>, string][] = [
    ['收盘部分覆盖', { eligible: 5, observed: 2, trading: 2, suspended: 1, missing: 2 }, '60.0%'],
    ['收盘无停牌', { eligible: 3, observed: 3, trading: 3, suspended: 0, missing: 0 }, '100.0%'],
    ['收盘观察家数超过资格池', { observed: 3 }, '—'],
    ['收盘覆盖家数为负', { observed: -2 }, '—'],
    ['负停牌和正观察数不可抵消', { eligible: 5, observed: 3, suspended: -1, missing: 3 }, '—'],
    ['旧收盘快照停牌已在观察内', { eligible: 5, observed: 3, trading: 2, suspended: 1, missing: 2 }, '60.0%'],
    ['新旧两种口径都不吻合', { eligible: 5, observed: 3, suspended: 1, missing: 3 }, '—'],
    ['不能区分停牌是否已计入时不推算', { eligible: 5, observed: 3, suspended: 1, missing: null }, '—'],
    ['缺失未报但确认无停牌', { eligible: 4, observed: 2, trading: 2, suspended: 0, missing: null }, '50.0%'],
    ['缺失未报但交易与停牌确定分列', { eligible: 4, observed: 2, trading: 2, suspended: 1, missing: null }, '75.0%'],
    ['事后归档未列来源', { source: null }, '—'],
    ['成交数大于观察数', { eligible: 4, observed: 2, trading: 5, suspended: 0, missing: 2 }, '—'],
    ['资格池非有限', { eligible: Infinity }, '—'],
    ['收盘覆盖家数非有限', { observed: Infinity }, '—'],
    ['收盘已观察数缺失', { observed: null }, '—'],
    ['资格池为零', { eligible: 0, observed: 0, suspended: 0 }, '—'],
    ['资格池缺失', { eligible: null }, '—'],
    ['收盘全停牌仍完整覆盖', { observed: 0, trading: 0, suspended: 2, missing: 0 }, '100.0%'],
  ];

  it.each(cases)('%s', (_name, overrides, percentage) => {
    const panel = renderPanel(overrides);
    expect(panel).toHaveTextContent(`收盘已核实比例（含停牌）：${percentage}`);
    expect(panel).toHaveTextContent('有效收盘覆盖率：—');
  });

  it('盘中停牌只算一次', () => {
    const panel = renderPanel({ mode: 'intraday', eligible: 4, observed: 3, trading: 2, suspended: 1, missing: 1 });
    expect(panel).toHaveTextContent('盘中观察覆盖率：75.0%');
    expect(panel).not.toHaveTextContent('有效收盘覆盖率');
  });

  it('盘中成交与停牌之和超过观察家数时不显示比例', () => {
    const panel = renderPanel({ mode: 'intraday', eligible: 4, observed: 2, trading: 2, suspended: 4, missing: 2 });
    expect(panel).toHaveTextContent('盘中观察覆盖率：—');
  });

  it.each([null, 'future_mode', 'toString'])('未知或缺失的模式 %s 保留原数，比例待核', mode => {
    const panel = renderPanel({ mode: mode as MarketBasisData['mode'], eligible: 4, observed: 2, missing: 2 });
    expect(panel).toHaveTextContent('已观察家数：2');
    expect(panel).toHaveTextContent('快照覆盖率：—');
    expect(panel).not.toHaveTextContent(/%/);
  });
});
