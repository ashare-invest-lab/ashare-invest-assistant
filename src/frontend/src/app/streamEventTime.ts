const maxFutureMs = 5 * 60 * 1000;
const zonedTime = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})(?::(\d{2})(?:\.(\d+))?)?(?:Z|[+-]\d{2}:\d{2})$/;

/** 校验 SSE 入站时点；调用方始终保留发布端的原串。 */
export function isTrustedEventTime(value: unknown, nowMs: number): value is string {
  if (typeof value !== 'string') return false;
  const match = zonedTime.exec(value);
  if (!match) return false;
  const wallTime = `${match[1]}:${match[2] ?? '00'}`;
  if (new Date(wallTime + 'Z').toJSON()?.slice(0, 19) !== wallTime) return false;
  const eventMs = Date.parse(value);
  const limit = nowMs + maxFutureMs;
  // Date.parse 截去亚毫秒。恰在上界的毫秒内，只有尾数全零才是等号。
  return eventMs < limit || (eventMs === limit && !/[1-9]/.test((match[3] ?? '').slice(3)));
}
