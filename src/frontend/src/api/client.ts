import type { ApiErrorBody } from './types';
import { ERROR_CODES, isErrorCode, type AnyErrorCode } from './errorCodes';

/** 后端基础路径（契约 §1）。只走同源相对路径；开发/测试由 MSW 拦截，生产由 nginx 反代到后端。 */
export const API_BASE = '/api/v1';

/** 契约 §4 错误信封映射成的异常；`code` 为带类型的错误码（未知码保留原值，按 HTTP 状态归类） */
export class ApiError extends Error {
  readonly status: number;
  readonly code: AnyErrorCode;
  readonly details: Record<string, unknown> | null;
  readonly requestId: string | null;
  /** 发出请求的相对地址（含 /api/v1 与查询串），用于区分“路由未实现”的 404（T-F20）；测试里手工构造时可为 null */
  readonly url: string | null;

  constructor(status: number, code: string, message: string, details: Record<string, unknown> | null, requestId: string | null, url: string | null = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code as AnyErrorCode;
    this.details = details;
    this.requestId = requestId;
    this.url = url;
  }
  /** 契约里登记过的码（未登记的码多半是前后端版本不一致） */
  get known(): boolean {
    return isErrorCode(this.code);
  }
  /** 契约 §4 规定的 HTTP 状态（未登记的码为 null） */
  get contractStatus(): number | null {
    return isErrorCode(this.code) ? ERROR_CODES[this.code] : null;
  }
}

/**
 * 弱 ETag 缓存（契约 §7.3、§9：`/terminal`、`/today` 带 If-None-Match，未变返回 304）。
 * 304 时返回上一次 200 的响应体，而不是 undefined（评审 M1：否则 TanStack Query 会把空值写进缓存，表格瞬间变空）。
 * 键为完整 URL（含查询参数）；登出时调用 clearEtagCache()。
 */
let etagCache = new Map<string, { etag: string; data: unknown }>();
const etagGenerations = new Map<string, symbol>();
// 一个 URL 只允许最后发起的校验请求登记或清除条件实体。
const latestValidatedRequests = new Map<string, symbol>();
export function clearEtagCache(paths?: readonly string[]) {
  if (!paths) {
    etagCache = new Map();
    etagGenerations.clear();
    latestValidatedRequests.clear();
    return;
  }
  const urls = new Set(paths.map(path => buildUrl(path)));
  for (const url of urls) etagGenerations.set(url, Symbol());
  for (const key of etagCache.keys()) {
    if (urls.has(key.split('?')[0])) etagCache.delete(key);
  }
}

function isErrorBody(x: unknown): x is ApiErrorBody {
  if (typeof x !== 'object' || x === null || !('error' in x)) return false;
  const e = (x as { error: unknown }).error;
  return typeof e === 'object' && e !== null && typeof (e as { code?: unknown }).code === 'string';
}

export type QueryParams = Record<string, string | number | boolean | null | undefined>;

/** 拼出同源 URL：路径恒为 `/api/v1/...`，不允许绝对地址（防止误连外网）。 */
export function buildUrl(path: string, params?: QueryParams): string {
  if (!path.startsWith('/') || path.startsWith('//')) throw new Error(`API path must be relative to ${API_BASE}: ${path}`);
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params ?? {})) if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
  const q = qs.toString();
  return `${API_BASE}${path}${q ? `?${q}` : ''}`;
}

let memoryCsrf: string | null = null;
/** 登录响应里的 csrf_token；v0.2.4 #13 双提交、以 Cookie 为准，Cookie 读不到时才用它兜底 */
export function setCsrfToken(t: string | null) {
  memoryCsrf = t;
}
function csrfToken(): string | null {
  const m = typeof document !== 'undefined' ? document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/) : null;
  return m ? decodeURIComponent(m[1]) : memoryCsrf;
}

export interface RequestOptions<T = unknown> {
  params?: QueryParams;
  /** JSON 请求体；传 FormData 时按 multipart 发送（不手写 Content-Type，交给浏览器带 boundary） */
  body?: unknown;
  signal?: AbortSignal;
  cache?: RequestCache;
  /** 查询归属切换后，旧实体及其条件头一起失效。 */
  canRevalidate?: (entity: T) => boolean;
  /** 登记 ETag 或复用 304 实体前校验原体。部分接收时只返回投影。 */
  validateResponse?: (body: unknown, nowMs: number) => { data: T; cacheable: boolean } | null;
  /** 契约 §1：写操作可带 Idempotency-Key，重试时复用同一个值 */
  idempotencyKey?: string;
  /** 拿到响应后（解析响应体之前）回调，用于读取响应头，例如注册页按 Date 校正时钟 */
  onResponse?: (res: Response) => void;
}

/** 相对地址转成可 fetch 的地址（jsdom/Node 需要绝对 URL，取当前页面同源） */
export const fetchUrl = (rel: string) => (typeof window !== 'undefined' ? new URL(rel, window.location.origin).toString() : rel);

type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export async function request<T>(method: Method, path: string, opts: RequestOptions<T> = {}): Promise<T> {
  const rel = buildUrl(path, opts.params);
  const validate = method === 'GET' ? opts.validateResponse : undefined;
  if (!validate) return sendRequest(method, rel, opts);

  const id = Symbol();
  latestValidatedRequests.set(rel, id);
  try {
    return await sendRequest(method, rel, opts, { id, validate });
  } finally {
    if (latestValidatedRequests.get(rel) === id) latestValidatedRequests.delete(rel);
  }
}

async function sendRequest<T>(
  method: Method, rel: string, opts: RequestOptions<T>, validation?: { id: symbol; validate: NonNullable<RequestOptions<T>['validateResponse']> },
): Promise<T> {
  const url = fetchUrl(rel);
  const headers: Record<string, string> = { Accept: 'application/json' };
  const sessionCache = etagCache;
  const resource = rel.split('?')[0];
  const generation = etagGenerations.get(resource);
  const previous = method === 'GET' ? sessionCache.get(rel) : undefined;
  const cached = previous && opts.canRevalidate?.(previous.data as T) !== false ? previous : undefined;
  const target = new URL(url, typeof window === 'undefined' ? 'http://localhost' : window.location.origin);
  const sameOrigin = typeof window === 'undefined' || target.origin === window.location.origin;
  const checkGeneration = (status?: number) => {
    opts.signal?.throwIfAborted();
    if (method === 'POST' && sameOrigin && (
      (target.pathname === '/api/v1/auth/login' && status === 200)
      || (target.pathname === '/api/v1/auth/logout' && status === 204)
    )) return;
    if (sessionCache !== etagCache || (method === 'GET' && generation !== etagGenerations.get(resource))) {
      throw new DOMException('Request cache invalidated', 'AbortError');
    }
  };
  if (cached) headers['If-None-Match'] = cached.etag;
  const isForm = typeof FormData !== 'undefined' && opts.body instanceof FormData;
  if (opts.body !== undefined && !isForm) headers['Content-Type'] = 'application/json';
  if (method !== 'GET') {
    const t = csrfToken();
    if (t) headers['X-CSRF-Token'] = t;
  }
  if (opts.idempotencyKey) headers['Idempotency-Key'] = opts.idempotencyKey;
  let res: Response;
  try {
    res = await fetch(url, {
      method,
      headers,
      body: opts.body === undefined ? undefined : isForm ? (opts.body as FormData) : JSON.stringify(opts.body),
      credentials: 'same-origin',
      signal: opts.signal,
      cache: opts.cache,
    });
  } catch (e) {
    checkGeneration();
    if ((e as Error)?.name === 'AbortError') throw e;
    throw new ApiError(0, 'NETWORK_ERROR', '网络连接失败，请检查网络或稍后重试', null, null);
  }
  checkGeneration(res.status);
  const validate = validation?.validate;
  const validationId = validation?.id;
  const nowMs = validate ? Date.now() : 0;
  opts.onResponse?.(res);
  if (res.status === 304) {
    if (cached && !validate) return cached.data as T;
    if (validate) checkGeneration(res.status);
    if (cached && sessionCache.get(rel) === cached) return accept(cached.data);
    throw new ApiError(304, 'NOT_MODIFIED', '服务端返回 304，但本地没有可复用的数据', null, res.headers.get('X-Request-Id'));
  }
  if (res.status === 204 && !validate) {
    if (method === 'GET') sessionCache.delete(rel);
    return undefined as T;
  }
  const text = await res.text();
  checkGeneration(res.status);
  let data: unknown;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!res.ok) {
    if (isErrorBody(data)) {
      const e = data.error;
      throw new ApiError(res.status, e.code, e.message, e.details, e.request_id ?? res.headers.get('X-Request-Id'), rel);
    }
    throw new ApiError(res.status, 'HTTP_ERROR', `HTTP ${res.status}`, null, res.headers.get('X-Request-Id'), rel);
  }
  return accept(data);

  function accept(body: unknown): T {
    const result = validate?.(body, nowMs);
    const cacheable = !validate || result?.cacheable === true;
    if (method === 'GET' && (!validationId || latestValidatedRequests.get(rel) === validationId)) {
      if (!cacheable) sessionCache.delete(rel);
      else if (res.status !== 304) {
        const etag = res.status === 200 ? res.headers.get('ETag') : null;
        if (etag) sessionCache.set(rel, { etag, data: body });
        else sessionCache.delete(rel);
      }
    }
    if (!validate) return body as T;
    if (!result || (res.status === 304 && !cacheable)) {
      throw new ApiError(res.status, 'INVALID_RESPONSE', '行情响应格式无效', null, res.headers.get('X-Request-Id'), rel);
    }
    return result.data;
  }
}

export const apiGet = <T>(
  path: string, params?: QueryParams, signal?: AbortSignal, onResponse?: RequestOptions['onResponse'],
  validateResponse?: RequestOptions<T>['validateResponse'],
) => request<T>('GET', path, { params, signal, onResponse, validateResponse });
export const apiPost = <T>(path: string, body?: unknown, opts: Omit<RequestOptions<T>, 'body' | 'validateResponse'> = {}) =>
  request<T>('POST', path, { ...opts, body });
export const apiPut = <T>(path: string, body?: unknown) => request<T>('PUT', path, { body });
export const apiPatch = <T>(path: string, body?: unknown) => request<T>('PATCH', path, { body });
export const apiDelete = <T>(path: string) => request<T>('DELETE', path);
/** multipart 上传（POST /imports） */
export const apiUpload = <T>(path: string, form: FormData) => request<T>('POST', path, { body: form });

/** 生成幂等键；不依赖外部库，环境不支持 randomUUID 时退化为时间戳 + 随机数 */
export function newIdempotencyKey(): string {
  const c = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto;
  return c?.randomUUID ? c.randomUUID() : `idem-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}
