// Date.parse 只保留毫秒。将余下的小数位单独保存，忽略末尾不影响数值的零。
const awareTime = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})(?::(\d{2})(?:\.(\d+))?)?([Zz]|[+-]\d{2}:\d{2})$/;

export function parseInstant(value: unknown) {
  if (typeof value !== 'string') return null;
  const match = awareTime.exec(value);
  if (!match) return null;
  const wallTime = match[1] + ':' + (match[2] ?? '00');
  const fraction = match[3] ?? '';
  const offset = match[4].toUpperCase();
  const milliseconds = Date.parse(wallTime + '.' + fraction.slice(0, 3).padEnd(3, '0') + offset);
  const wall = Date.parse(wallTime + 'Z');
  // Date.parse 会自动进位 2 月 30 日等非法日期。
  if (!Number.isFinite(milliseconds) || !Number.isFinite(wall)
      || new Date(wall).toISOString().slice(0, 19) !== wallTime) return null;
  return { milliseconds, tail: fraction.slice(3).replace(/0+$/, '') };
}

type Instant = NonNullable<ReturnType<typeof parseInstant>>;

export function instantKey(value: unknown): string | null {
  const instant = parseInstant(value);
  return instant && `${instant.milliseconds}:${instant.tail}`;
}

// 升序；非法或缺失时点比所有有效时点早。等价时返回 0，保留稳定排序。
export function compareInstants(a: Instant | null, b: Instant | null): number {
  if (!a || !b) return Number(!!a) - Number(!!b);
  if (a.milliseconds !== b.milliseconds) return a.milliseconds - b.milliseconds;
  if (a.tail === b.tail) return 0;
  return a.tail < b.tail ? -1 : 1;
}
