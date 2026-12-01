import { computeDevPct, computeVwap, parseVolumeUnit } from './min1VolumeUnit';

it.each(['share', ' share ', '\tshare\n'])('识别已核股量响应头 %j', (header) => {
  expect(parseVolumeUnit(header)).toBe('share');
});

it.each([null, undefined, '', 'unknown', 'lot', 'share, share', 'ShArE', 'SHARE', 'Share', '  ShArE '])('其余响应头 %j 均视为单位未核', (header) => {
  expect(parseVolumeUnit(header)).toBe('unverified');
});

it('100 股、成交额 1000 元、收盘 10 元时均价为 10 元且偏离为零', () => {
  const vwap = computeVwap('100', '1000', 'share');
  expect(vwap).toBe('10.00');
  expect(computeDevPct('10', vwap)).toBe('0.0000');
});

it('单位未核时均价与依赖它的偏离为空', () => {
  const vwap = computeVwap('100', '1000', 'unverified');
  expect(vwap).toBeNull();
  expect(computeDevPct('10', vwap)).toBeNull();
});

it('缺失、非法十进制或零分母返回空，合法零成交额仍有均价', () => {
  expect(computeVwap('0.00', '1000', 'share')).toBeNull();
  expect(computeVwap('1e2', '1000', 'share')).toBeNull();
  expect(computeVwap('100', '', 'share')).toBeNull();
  expect(computeVwap('100', null, 'share')).toBeNull();
  expect(computeVwap(undefined, '1000', 'share')).toBeNull();
  expect(computeVwap('100', '0', 'share')).toBe('0.00');
  expect(computeDevPct(null, '10')).toBeNull();
  expect(computeDevPct('10', '-0.00')).toBeNull();
  expect(computeDevPct('NaN', '10')).toBeNull();
  expect(computeDevPct('10', '1e1')).toBeNull();
});

it('大数、不同小数位与正负舍入中点均精确按 ROUND_HALF_UP 计算', () => {
  expect(computeVwap('0.2', '0.201', 'share')).toBe('1.01');
  expect(computeVwap('0.2', '0.2009999', 'share')).toBe('1.00');
  expect(computeVwap('1', '9007199254740993.005', 'share')).toBe('9007199254740993.01');
  expect(computeDevPct('10.000005', '10.00')).toBe('0.0001');
  expect(computeDevPct('9.999995', '10.00')).toBe('-0.0001');
  expect(computeDevPct('9.999996', '10.00')).toBe('0.0000');
  expect(computeDevPct('9007199254740993', '9007199254740992')).toBe('0.0000');
});
