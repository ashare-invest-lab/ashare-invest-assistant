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
type ConditionalEntity = { etag: string; data: unknown };
const etagCache = new Map<string, ConditionalEntity>();
// 同一 URL 的旧请求不能覆盖较新请求登记的实体。
let latestValidatedRequests = new Map<string, symbol>();
export function clearEtagCache() {
  etagCache.clear();
  latestValidatedRequests = new Map();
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
  /** 契约 §1：写操作可带 Idempotency-Key，重试时复用同一个值 */
  idempotencyKey?: string;
  /** 拿到响应后（解析响应体之前）回调，用于读取响应头，例如注册页按 Date 校正时钟 */
  onResponse?: (res: Response) => void;
  /** GET 原体在登记 ETag 前校验，304 复用时重新校验。部分可用的投影可返回数据，但原体不进缓存。 */
  validateResponse?: (body: unknown, nowMs: number) => { data: T; cacheable: boolean } | null;
}

/** 相对地址转成可 fetch 的地址（jsdom/Node 需要绝对 URL，取当前页面同源） */
export const fetchUrl = (rel: string) => (typeof window !== 'undefined' ? new URL(rel, window.location.origin).toString() : rel);

type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export async function request<T>(method: Method, path: string, opts: RequestOptions<T> = {}): Promise<T> {
  const rel = buildUrl(path, opts.params);
  const validate = method === 'GET' ? opts.validateResponse : undefined;
  if (!validate) return sendRequest(method, rel, opts);

  const session = latestValidatedRequests;
  const id = Symbol();
  session.set(rel, id);
  try {
    return await sendRequest(method, rel, opts, {
      validate,
      checkActive: () => {
        opts.signal?.throwIfAborted();
        if (session !== latestValidatedRequests) throw new DOMException('行情请求会话已结束', 'AbortError');
      },
      ownsEtag: () => session.get(rel) === id,
    });
  } finally {
    if (session.get(rel) === id) session.delete(rel);
  }
}

interface ResponseValidation<T> {
  validate: NonNullable<RequestOptions<T>['validateResponse']>;
  checkActive: () => void;
  ownsEtag: () => boolean;
}

async function sendRequest<T>(method: Method, rel: string, opts: RequestOptions<T>, validation?: ResponseValidation<T>): Promise<T> {
  const url = fetchUrl(rel);
  const headers: Record<string, string> = { Accept: 'application/json' };
  const cached = method === 'GET' ? etagCache.get(rel) : undefined;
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
    });
  } catch (e) {
    if ((e as Error)?.name === 'AbortError') throw e;
    throw new ApiError(0, 'NETWORK_ERROR', '网络连接失败，请检查网络或稍后重试', null, null);
  }
  const nowMs = validation ? Date.now() : 0;
  validation?.checkActive();
  opts.onResponse?.(res);
  if (res.status === 304) {
    if (cached && (!validation || etagCache.get(rel) === cached)) {
      return validation ? acceptValidated(cached.data, nowMs, validation, rel, res, cached) : cached.data as T;
    }
    throw new ApiError(304, 'NOT_MODIFIED', '服务端返回 304，但本地没有可复用的数据', null, res.headers.get('X-Request-Id'));
  }
  if (res.status === 204 && !validation) return undefined as T;
  const text = await res.text();
  validation?.checkActive();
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
  if (validation) return acceptValidated(data, nowMs, validation, rel, res, cached);
  const etag = method === 'GET' ? res.headers.get('ETag') : null;
  if (etag) etagCache.set(rel, { etag, data });
  return data as T;
}

function acceptValidated<T>(
  body: unknown, nowMs: number, validation: ResponseValidation<T>, rel: string, res: Response, cached: ConditionalEntity | undefined,
): T {
  validation.checkActive();
  const result = validation.validate(body, nowMs);
  if (!result?.cacheable) {
    // 畸形原体可以作废本次所引用的实体，后续请求登记的新实体不受影响。
    if (validation.ownsEtag() || etagCache.get(rel) === cached) etagCache.delete(rel);
  } else if (res.status !== 304 && validation.ownsEtag()) {
    const etag = res.headers.get('ETag');
    if (etag) etagCache.set(rel, { etag, data: body });
    else etagCache.delete(rel);
  }
  if (!result || (res.status === 304 && !result.cacheable)) {
    throw new ApiError(res.status, 'INVALID_RESPONSE', '行情响应格式无效', null, res.headers.get('X-Request-Id'), rel);
  }
  return result.data;
}

export const apiGet = <T>(
  path: string, params?: QueryParams, signal?: AbortSignal, onResponse?: RequestOptions['onResponse'],
  validateResponse?: RequestOptions<T>['validateResponse'],
) => request<T>('GET', path, { params, signal, onResponse, validateResponse });
export const apiPost = <T>(path: string, body?: unknown, opts: Omit<RequestOptions, 'body' | 'validateResponse'> = {}) =>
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
