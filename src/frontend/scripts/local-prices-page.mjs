// The file:// edition runs the same read-only component. Build output never goes in dist/.
// node scripts/local-prices-page.mjs <digest>.json.gz <absolute-output.html>
import { createHash } from 'node:crypto';
import { readFileSync, statSync, writeFileSync } from 'node:fs';
import { basename, isAbsolute, resolve } from 'node:path';
import { build } from 'vite';

const [src, dest] = process.argv.slice(2);
const gzipDigest = src && /^([a-f0-9]{64})\.json\.gz$/.exec(basename(src))?.[1];
if (!gzipDigest || !isAbsolute(src) || !dest || !isAbsolute(dest)
  || !dest.endsWith('.html') || statSync(src).size > 24 * 1024 ** 2) {
  throw new Error('Expected absolute input and output paths.');
}
const data = readFileSync(src);
if (createHash('sha256').update(data).digest('hex') !== gzipDigest) throw new Error('Hash mismatch.');

const result = await build({
  configFile: false, publicDir: false, envDir: false, logLevel: 'warn',
  define: { 'process.env.NODE_ENV': JSON.stringify('production') },
  build: {
    write: false, target: 'es2022', minify: true,
    lib: { entry: resolve('scripts/local-prices-reader.tsx'), name: 'LocalArchive', formats: ['iife'] },
  },
});
const files = (Array.isArray(result) ? result : [result]).flatMap(r => r.output);
const js = files.filter(f => f.type === 'chunk');
const css = files.filter(f => f.fileName.endsWith('.css'));
if (js.length !== 1 || css.length !== 1) throw new Error('Unexpected assets.');
const code = js[0].code.replace(/<\/script/gi, '<\\/script').replace(/\r\n/g, '\n');
const style = Buffer.from(css[0].source).toString('utf8');
const scriptHash = createHash('sha256').update(code, 'utf8').digest('base64');
const html = `<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-${scriptHash}'; style-src 'unsafe-inline'; connect-src 'none'; base-uri 'none'; form-action 'none'">
<title>本机历史行情 · 交易助手</title>
<style>body{margin:0;background:#0a111e;color:white}${style}</style></head>
<body><main id="root">正在核对本机行情…</main>
<template id="pack" data-sha="${gzipDigest}">${data.toString('base64')}</template>
<script>${code}</script></body></html>`;
writeFileSync(dest, html, { flag: 'wx', mode: 0o600 });
