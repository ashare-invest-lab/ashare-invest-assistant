/** Device-local, unadjusted price reference. This type never enters the quote cache. */
export type Bar = [number, number, number, number, number];

export type PriceBook = {
  dates: string[];
  symbols: Map<string, Bar[]>;
  digest: string;
  count: number;
  bj?: {
    base: string;
    whitelist: string;
    files: Map<string, { digest: string; days: Set<number> }>;
  };
};

const CSI300 = '000300.SH';
const HASH = /^[a-f\d]{64}$/;

type IndexPriceBook = PriceBook & {
  bj?: never;
  index: { code: typeof CSI300; registeredAt: string; latestDay: number; calendarDigest: string };
};

export type HistoryBook = (PriceBook & { index?: never }) | IndexPriceBook;

function record(obj: unknown): obj is Record<string, unknown> {
  return typeof obj === 'object' && obj !== null && !Array.isArray(obj);
}

function bad(): never { throw new Error('invalid_local_prices'); }

function readDates(value: unknown): string[] {
  if (!Array.isArray(value) || value.length < 1 || value.length > 125) return bad();
  const dates: string[] = [];
  for (const date of value) {
    if (typeof date !== 'string' || !/^\d{4}-\d\d-\d\d$/.test(date)
      || Number.isNaN(Date.parse(date)) || new Date(date).toISOString().slice(0, 10) !== date
      || (dates.length > 0 && date <= dates[dates.length - 1])) return bad();
    dates.push(date);
  }
  return dates;
}

function readSeries(value: unknown, days: number, allowed?: ReadonlySet<number>): Bar[] {
  if (!Array.isArray(value) || value.length > days) return bad();
  let prev = -1;
  for (const row of value) {
    if (!Array.isArray(row) || row.length !== 5 || !row.every(Number.isSafeInteger)) return bad();
    const [i, open, high, low, close] = row;
    if (allowed && !allowed.has(i)) return bad();
    if (i <= prev || i >= days || low <= 0 || high > 4_294_967_295
      || Math.min(open, close) < low || Math.max(open, close) > high) return bad();
    prev = i;
  }
  return value as Bar[];
}

function digest(value: unknown): string {
  if (typeof value !== 'string' || !HASH.test(value) || /^0+$/.test(value)) return bad();
  return value;
}

export function parsePrices(data: unknown): PriceBook {
  if (!record(data) || (data.schema !== 'tdx-price-v1' && data.schema !== 'tdx-price-v2')
    || data.usage !== 'historical_reference_only'
    || data.source !== 'tdx_local' || data.adjustment !== 'raw'
    || typeof data.snapshot_sha256 !== 'string' || !HASH.test(data.snapshot_sha256)
    || !record(data.symbols)) return bad();
  const dates = readDates(data.dates);
  const codes = Object.keys(data.symbols);
  if (codes.length < 1 || codes.length > 7000) return bad();
  let bj: PriceBook['bj'];
  if (data.schema === 'tdx-price-v2') {
    const origin = data.bj;
    if (Object.keys(data).length !== 8 || !record(origin) || Object.keys(origin).length !== 7
      || !record(origin.files) || Object.keys(origin.files).length > 1000) return bad();
    digest(data.snapshot_sha256);
    for (const field of ['calendar', 'generator', 'reference', 'decoder']) digest(origin[field + '_sha256']);
    bj = { base: digest(origin.base_sha256), whitelist: digest(origin.whitelist_sha256), files: new Map() };
    for (const [code, source] of Object.entries(origin.files)) {
      if (!/^920\d{3}\.BJ$/.test(code) || !record(source) || Object.keys(source).length !== 2
        || !Array.isArray(source.days) || !source.days.length || source.days.length > dates.length) return bad();
      let prev = -1;
      for (const i of source.days) {
        if (!Number.isSafeInteger(i) || i <= prev || i >= dates.length) return bad();
        prev = i;
      }
      bj.files.set(code, { digest: digest(source.sha256), days: new Set(source.days) });
    }
    if (!codes.some(code => code.endsWith('.BJ')) || !codes.some(code => !code.endsWith('.BJ'))) return bad();
  } else if ('bj' in data) return bad();
  const symbols = new Map<string, Bar[]>();
  let count = 0;
  for (const code of codes.sort()) {
    const origin = bj?.files.get(code);
    if ((!/^\d{6}\.(SH|SZ)$/.test(code) && !origin) || code === CSI300 || code === '399300.SZ') return bad();
    const rows = readSeries(data.symbols[code], dates.length, origin?.days);
    if (bj && !rows.length) return bad();
    symbols.set(code, rows);
    count += rows.length;
  }
  if (count === 0) return bad();
  return { dates, symbols, count, digest: data.snapshot_sha256, bj };
}

export function parseHistoryPrices(data: unknown): HistoryBook {
  if (!record(data) || data.schema !== 'tdx-index-price-v1') return parsePrices(data);
  if (Object.keys(data).length !== 10 || data.source !== 'tdx_local'
    || data.usage !== 'historical_reference_only' || data.unit !== 'points' || data.code !== CSI300) return bad();
  const dates = readDates(data.dates);
  const rows = readSeries(data.bars, dates.length);
  const latest = rows.at(-1);
  const registeredAt = data.registered_at;
  if (!latest || typeof registeredAt !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(registeredAt)
    || !Number.isFinite(Date.parse(registeredAt))
    || new Date(registeredAt).toISOString() !== registeredAt.replace('Z', '.000Z')
    || registeredAt.slice(0, 10) < dates[latest[0]]) return bad();
  return {
    dates, symbols: new Map([[CSI300, rows]]), count: rows.length, digest: digest(data.source_sha256),
    index: { code: CSI300, registeredAt, latestDay: latest[0], calendarDigest: digest(data.calendar_sha256) },
  };
}

const MiB = 1024 ** 2;

/** The digest detects damaged copies. It does not certify authenticity or permission. */
async function unpackFile(file: File): Promise<unknown> {
  const expected = /^([0-9a-f]{64})\.json\.gz$/.exec(file.name);
  if (!expected || file.size === 0 || file.size > 24 * MiB) throw new Error('file');
  const bytes = await file.arrayBuffer();
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  const hex = Array.from(hash, n => n.toString(16).padStart(2, '0')).join('');
  if (hex !== expected[1]) throw new Error('digest');
  const reader = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip')).getReader();
  const chunks: string[] = [];
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let size = 0;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > 48 * MiB) {
      await reader.cancel();
      throw new Error('size');
    }
    chunks.push(decoder.decode(value, { stream: true }));
  }
  chunks.push(decoder.decode());
  return JSON.parse(chunks.join(''));
}

export async function readFile(file: File): Promise<PriceBook> {
  return parsePrices(await unpackFile(file));
}

export async function readHistoryFile(file: File): Promise<HistoryBook> {
  return parseHistoryPrices(await unpackFile(file));
}

export function startDay(dates: string[], location?: Pick<Location, 'protocol' | 'hash'>, fallback = dates.length - 1) {
  const i = location?.protocol === 'file:' ? dates.findIndex(d => location.hash === '#day=' + d) : -1;
  return i >= 0 ? i : fallback;
}

export function findCode(book: PriceBook, input: string, evidenceCodes?: ReadonlySet<string>): string | undefined {
  const q = input.trim().toUpperCase();
  const known = (code: string) => book.symbols.has(code) || book.bj?.files.has(code) || evidenceCodes?.has(code);
  if (known(q)) return q;
  if (!/^\d{6}$/.test(q)) return undefined;
  const matches = ['.SH', '.SZ', '.BJ'].map(ex => q + ex).filter(known);
  return matches.length === 1 ? matches[0] : undefined;
}
