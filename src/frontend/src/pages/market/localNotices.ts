import { reviewedNoticeDigests } from './reviewedNoticeDigests';

const labels = {
  full_day_suspended: '全天停牌',
  delisting_no_normal_trade: '退市相关 · 当日无正常交易',
  intraday_halt: '盘中临时停牌',
  resumed: '已复牌',
  planned_resumption: '公告安排复牌',
} as const;
export type Status = keyof typeof labels;
export const statusLabel = (status: Status) => labels[status];
type Source = {
  publisher: 'exchange' | 'issuer'; title: string; url: string; sha256: string; published: string | null;
};
export type Notice = {
  code: string; day: string; status: Status; sources: Source[];
  resume?: { day: string; at: string; confirmed: boolean };
};
export type NoticeBook = { reviewedAt: string; entries: Notice[] };
const sha = /^[a-f0-9]{64}$/;
const dayPattern = /^\d{4}-\d\d-\d\d$/;
function day(s: unknown): s is string {
  if (typeof s !== 'string' || !dayPattern.test(s)) return false;
  const t = Date.parse(s);
  return Number.isFinite(t) && new Date(t).toISOString().slice(0, 10) === s;
}
function stamp(s: unknown): s is string {
  return typeof s === 'string' && /^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(s)
    && day(s.slice(0, 10)) && Number.isFinite(Date.parse(s));
}
export const chinaDate = (s: string) => new Date(Date.parse(s) + 8 * 3600000).toISOString().slice(0, 10);
function object(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}
function invalid(): never { throw new Error('invalid_exchange_reference'); }
const official: Record<string, string[]> = {
  SH: ['www.sse.com.cn', 'query.sse.com.cn', 'static.sse.com.cn'],
  SZ: ['www.szse.cn', 'disc.static.szse.cn', 'disc.szse.cn'],
  BJ: ['www.bse.cn'],
};
function source(v: unknown, exchange: string): Source {
  if (!object(v) || !['exchange','issuer'].includes(String(v.publisher)) || typeof v.title !== 'string'
    || !v.title.trim() || v.title.length > 400 || typeof v.url !== 'string' || typeof v.sha256 !== 'string'
    || !sha.test(v.sha256) || /^0+$/.test(v.sha256)
    || !(v.published === null || day(v.published) || stamp(v.published))) return invalid();
  const url = new URL(v.url);
  if (url.protocol !== 'https:' || url.username || url.password || url.port
    || ![...official[exchange], 'static.cninfo.com.cn', 'www.cninfo.com.cn'].includes(url.hostname)) return invalid();
  return { publisher: v.publisher as Source['publisher'], title: v.title, url: url.href, sha256: v.sha256, published: v.published };
}
function visible(s: Source, reviewedAt: string): boolean {
  if (s.published === null) return true;
  return day(s.published) ? s.published <= chinaDate(reviewedAt) : Date.parse(s.published) <= Date.parse(reviewedAt);
}
function parse(v: unknown): NoticeBook {
  if (!object(v) || v.schema !== 'exchange-reference-v1' || !stamp(v.reviewedAt) ||
    !Array.isArray(v.entries) || !v.entries.length || v.entries.length > 25000) return invalid();
  const reviewedAt = v.reviewedAt;
  const entries: Notice[] = [];
  const keys = new Set<string>();
  for (const row of v.entries) {
    if (!object(row) || typeof row.code !== 'string' || !/^(?:\d{6}\.(?:SH|SZ)|920\d{3}\.BJ)$/.test(row.code)
      || !day(row.day) || typeof row.status !== 'string' || !Object.prototype.hasOwnProperty.call(labels, row.status)
      || !Array.isArray(row.sources) || !row.sources.length || row.sources.length > 12) return invalid();
    const key = row.code + '/' + row.day;
    if (keys.has(key)) return invalid();
    keys.add(key);
    const exchange = row.code.slice(-2);
    const sources = row.sources.map((x: unknown) => source(x, exchange));
    let resume: Notice['resume'];
    if (row.resume !== undefined) {
      const r = row.resume;
      if (!object(r) || !day(r.day) || r.day < row.day || typeof r.at !== 'string'
        || !/^(?:open|unknown|(?:[01]\d|2[0-3]):[0-5]\d)$/.test(r.at) || typeof r.confirmed !== 'boolean'
        || (r.confirmed && r.day > chinaDate(reviewedAt))
        || (row.status === 'full_day_suspended' && r.day === row.day)) return invalid();
      const time = r.at === 'open' ? '09:30' : r.at;
      if (r.confirmed && time !== 'unknown' &&
        Date.parse(r.day + 'T' + time + ':00+08:00') > Date.parse(reviewedAt)) return invalid();
      resume = { day: r.day, at: r.at, confirmed: r.confirmed };
    }
    // A future source cannot complete a chain of supporting originals. Omit the whole claim.
    if (sources.some(s => !visible(s, reviewedAt))) continue;
    if (row.status !== 'planned_resumption' && row.day > chinaDate(reviewedAt)) continue;
    if (row.status === 'full_day_suspended' && Date.parse(reviewedAt) < Date.parse(row.day + 'T15:00:00+08:00')) continue;
    entries.push({ code: row.code, day: row.day, status: row.status as Status, sources, resume });
  }
  return { reviewedAt, entries };
}
export async function readNotices(file: File): Promise<NoticeBook> {
  const expected = /^([a-f0-9]{64})\.notices\.json$/.exec(file.name)?.[1];
  if (!expected || !reviewedNoticeDigests.has(expected) || !file.size || file.size > 4 * 1024 * 1024) return invalid();
  const bytes = await file.arrayBuffer();
  const actual = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  if (Array.from(actual, n => n.toString(16).padStart(2, '0')).join('') !== expected) return invalid();
  return parse(JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes)));
}
