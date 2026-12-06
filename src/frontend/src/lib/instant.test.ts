import { compareInstants, instantKey, parseInstant } from './instant';

it('不同偏移、分钟精度和 UTC 写法映射到同一个瞬时键', () => {
  const times = ['2024-02-29T10:00Z', '2024-03-01T00:00+14:00',
    '2024-02-29T10:00:00-00:00', '2024-02-29T10:00:00.00000000000z'];
  for (const time of times) {
    expect(parseInstant(time)?.milliseconds).toBe(Date.UTC(2024, 1, 29, 10));
    expect(instantKey(time)).toBe(instantKey(times[0]));
    expect(compareInstants(parseInstant(time), parseInstant(times[0]))).toBe(0);
  }
});

it('毫秒后的前导零和前缀决定先后，末尾补零保持等价', () => {
  const time = (fraction: string) => '2026-11-06T18:04:05.' + fraction + 'Z';
  const fractions = ['123', '12300000000001', '1230000000001', '12301', '12301001', '124'];
  for (const [i, a] of fractions.entries()) {
    for (const [j, b] of fractions.entries()) {
      const left = time(a);
      const right = time(b + '000');
      expect(Math.sign(compareInstants(parseInstant(left), parseInstant(right)))).toBe(Math.sign(i - j));
      expect(instantKey(left) === instantKey(right)).toBe(i === j);
    }
  }
});

it.each(['2025-02-29T02:00Z', '2024-04-31T10:00+14:00', '2024-01-01T23:59:60Z',
  '2024-02-29T10:00', '2024-02-29T10:00+14:60'])('拒绝无效输入 %s', value => {
  expect(parseInstant(value)).toBeNull();
  expect(instantKey(value)).toBeNull();
});
