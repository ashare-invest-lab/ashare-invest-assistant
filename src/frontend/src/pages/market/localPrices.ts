/** Device-local, unadjusted price reference. This type never enters the quote cache. */
export type Bar = [number, number, number, number, number];

export type PriceBook = {
  dates: string[];
  symbols: Map<string, Bar[]>;
  digest: string;
  count: number;
};

function record(obj: unknown): obj is Record<string, unknown> {
  return typeof obj === 'object' && obj !== null && !Array.isArray(obj);
}

export function parsePrices(data: unknown): PriceBook {
  function bad(): never { throw new Error('invalid_local_prices'); }
  if (!record(data) || data.schema !== 'tdx-price-v1' || data.usage !== 'historical_reference_only'
    || data.source !== 'tdx_local' || data.adjustment !== 'raw'
    || typeof data.snapshot_sha256 !== 'string' || !/^[a-f\d]{64}$/.test(data.snapshot_sha256)
    || !Array.isArray(data.dates) || data.dates.length < 1 || data.dates.length > 125
    || !record(data.symbols)) return bad();
  const dates: string[] = [];
  for (const date of data.dates) {
    if (typeof date !== 'string' || !/^\d{4}-\d\d-\d\d$/.test(date)
      || Number.isNaN(Date.parse(date)) || new Date(date).toISOString().slice(0, 10) !== date
      || (dates.length > 0 && date <= dates[dates.length - 1])) return bad();
    dates.push(date);
  }
  const codes = Object.keys(data.symbols);
  if (codes.length < 1 || codes.length > 7000) return bad();
  const symbols = new Map<string, Bar[]>();
  let count = 0;
  for (const code of codes.sort()) {
    const rows = data.symbols[code];
    if (!/^\d{6}\.(SH|SZ)$/.test(code) || !Array.isArray(rows)
      || rows.length > dates.length) return bad();
    let prev = -1;
    for (const row of rows) {
      if (!Array.isArray(row) || row.length !== 5 || !row.every(Number.isSafeInteger)) return bad();
      const [i, open, high, low, close] = row;
      if (i <= prev || i >= dates.length || low <= 0 || high > 4_294_967_295
        || Math.min(open, close) < low || Math.max(open, close) > high) return bad();
      prev = i;
    }
    symbols.set(code, rows as Bar[]);
    count += rows.length;
  }
  if (count === 0) return bad();
  return { dates, symbols, count, digest: data.snapshot_sha256 };
}

const MiB = 1024 ** 2;

/** The digest detects damaged copies. It does not certify authenticity or permission. */
export async function readFile(file: File): Promise<PriceBook> {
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
  return parsePrices(JSON.parse(chunks.join('')));
}

export function findCode(book: PriceBook, input: string): string | undefined {
  const q = input.trim().toUpperCase();
  if (book.symbols.has(q)) return q;
  if (!/^\d{6}$/.test(q)) return undefined;
  const matches = ['.SH', '.SZ'].map(ex => q + ex).filter(code => book.symbols.has(code));
  return matches.length === 1 ? matches[0] : undefined;
}
