import { clearSessionQueries, sessionGeneration, signalSessionChange } from '../app/queryClient';
/**
 * T-F02 / T-F02a / T-F04 的查询与变更（TanStack Query）。路径与请求体对齐契约 v0.2.5 §7.1 / §7.2 / §7.9。
 */
import { QueryObserver, useIsMutating, useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { ApiError, apiGet, apiPatch, apiPost, apiPut, apiUpload, buildUrl, fetchUrl, request, setCsrfToken } from './client';
import { noteServerDate } from '../lib/serverClock';
import { useCursorPages } from '../lib/cursorPaging';
import type {
  AdminUser, AdminUserPatch, BrokerAccount, BrokerAccountCreate, ImportBatch, ImportBatchSummary, ImportConfirmRequest, ImportConfirmResponse,
  ImportCoverageOptions, ImportFinding, ImportOptions, ImportPreviewRow, ImportUploadResponse, LoginRequest, LoginResponse, Profile, ProfileInput, Reconciliation,
  RegisterRequest, RegisterResponse, ResolveFindingRequest, Trade, TradeCreate,
} from './accountTypes';
import type { AccountStatus } from './enums';
import type { Paged, RegistrationMeta } from './types';
import { ENUMS } from './enums';
import { qk, readVerifiedMe } from './queries';

export const ak = {
  registration: ['meta', 'registration'] as const,
  profile: ['me', 'profile'] as const,
  adminUsers: (status: string, q: string) => ['admin', 'users', status, q] as const,
  accounts: ['accounts'] as const,
  trades: (accountId: string) => ['trades', accountId] as const,
  imports: (accountId: string) => ['imports', accountId] as const,
  batch: (id: string) => ['import', id] as const,
  rows: (id: string, filter: string) => ['import', id, 'rows', filter] as const,
  reconciliation: (accountId: string) => ['reconciliation', accountId] as const,
};

// ---------------- §7.1 ----------------
export const useRegistrationMode = () =>
  useQuery({
    queryKey: ak.registration,
    // v0.2.8 #11：顺带按响应头 Date 校正时钟，供注册页的 form_started_at 使用
    queryFn: ({ signal }) => request<RegistrationMeta>('GET', '/meta/registration', { signal, onResponse: (res) => noteServerDate(res) }),
    staleTime: 60_000,
  });

function settleAuth(client: QueryClient, login?: LoginResponse, onLoggedOut?: () => void) {
  const user = login?.user;
  const seed = user && typeof user.id === 'string' && user.id && typeof user.username === 'string'
    && typeof user.display_name === 'string' && ENUMS.role.includes(user.role) && ENUMS.account_status.includes(user.status)
    && ENUMS.data_licence_status.includes(user.data_licence_status) && user.entitlements && typeof user.entitlements === 'object'
    && !Array.isArray(user.entitlements) ? user : undefined;
  clearSessionQueries(client, () => {
    const generation = sessionGeneration(client);
    if (seed) {
      setCsrfToken(login?.csrf_token ?? null);
      client.setQueryData(qk.me, seed);
    }
    // 与重挂后的 useMe 共用一次请求；响应头应用 Cookie 与读完登录正文可能逆序。
    const verification = new QueryObserver(client, {
      queryKey: qk.me, enabled: false, retry: false,
      queryFn: async ({ signal }) => {
        try {
          return await readVerifiedMe(client, signal, !seed);
        } catch (error) {
          if (!signal.aborted && generation === sessionGeneration(client) && error instanceof ApiError && error.status === 401) {
            onLoggedOut?.();
            if (seed) clearSessionQueries(client);
          }
          throw error;
        }
      },
    });
    // 登录导航可能卸载最后一个页面观察者。由本次结算持有复核，直到响应或代际清理。
    const release = verification.subscribe(() => {});
    void verification.refetch({ cancelRefetch: false }).finally(release);
  });
  signalSessionChange();
}

export function useLogin() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (b: LoginRequest) => apiPost<LoginResponse>('/auth/login', b, {
      onResponse: res => {
        if (res.ok && res.status !== 200) throw new Error('登录响应状态异常');
      },
    }),
    onSuccess: r => settleAuth(qc, r),
  });
}
export function useLogout(onLoggedOut?: () => void) {
  const qc = useQueryClient();
  return useMutation({
    onMutate: () => sessionGeneration(qc),
    mutationFn: () => apiPost<void>('/auth/logout', undefined, {
      onResponse: res => {
        if (res.ok && res.status !== 204) throw new Error('登出响应状态异常');
      },
    }),
    onSuccess: () => settleAuth(qc, undefined, onLoggedOut),
    onError: (error, _input, generation) => {
      if (generation !== sessionGeneration(qc) || error.name === 'AbortError') return;
      clearSessionQueries(qc);
      signalSessionChange();
      onLoggedOut?.();
    },
  });
}
/**
 * 改密（契约 §7.1、#25）：204 后服务端轮换 sid 与 csrf_token。内存兜底令牌作废，之后的写请求从 Cookie 重新读取。
 * 设置页修改密码表单复用此变更。
 */
export const useChangePassword = () =>
  useMutation({
    mutationFn: (b: { old_password: string; new_password: string }) => apiPost<void>('/auth/password', b),
    onSuccess: () => setCsrfToken(null),
  });
export const useRegister = () => useMutation({ mutationFn: (b: RegisterRequest) => apiPost<RegisterResponse>('/auth/register', b) });

/** 还没有画像时后端返回 404，这里转为 null（评审裁定 T-F02 #4 已确认） */
export const useProfile = () =>
  useQuery({
    queryKey: ak.profile,
    queryFn: async ({ signal }) => {
      try {
        return await apiGet<Profile>('/me/profile', undefined, signal);
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) return null;
        throw e;
      }
    },
  });
export function useSaveProfile() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (b: ProfileInput) => apiPut<Profile>('/me/profile', b), onSuccess: (p) => qc.setQueryData(ak.profile, p) });
}

// ---------------- §7.9 管理端 ----------------
/** 按 §1.2 游标分页，“加载更多”取下一页（评审 m10；T-F21 改用通用 useCursorPages） */
const adminUserId = (u: AdminUser) => u.id;
export const useAdminUsers = (status: AccountStatus | '', q: string, limit = 50) =>
  useCursorPages<AdminUser>({ queryKey: ak.adminUsers(status, q), path: '/admin/users', params: { status, q }, limit, retry: false, idOf: adminUserId });
export function usePatchAdminUser() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...b }: AdminUserPatch & { id: string }) => apiPatch<AdminUser>(`/admin/users/${encodeURIComponent(id)}`, b),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['admin', 'users'] }),
  });
}

// ---------------- §7.2 账户、成交 ----------------
export const useAccounts = (enabled = true) =>
  useQuery({ queryKey: ak.accounts, queryFn: ({ signal }) => apiGet<Paged<BrokerAccount>>('/accounts', { limit: 50 }, signal), enabled });
export function useCreateAccount() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (b: BrokerAccountCreate) => apiPost<BrokerAccount>('/accounts', b), onSuccess: () => qc.invalidateQueries({ queryKey: ak.accounts }) });
}
export interface TradeFilter { security_code?: string; from?: string; to?: string; include_voided?: boolean }
const tradeId = (t: Trade) => t.id;
export const useTrades = (accountId: string | undefined, f: TradeFilter = {}, owner?: string) =>
  useCursorPages<Trade>({
    queryKey: [...ak.trades(accountId ?? ''), f, ...(owner ? [owner] : [])],
    path: '/trades',
    params: { account_id: accountId, ...f },
    limit: 200,
    idOf: tradeId,
    enabled: !!accountId,
  });
/** 手工录入：Idempotency-Key 由调用方持有，重复点击或重试复用同一个，成功后再换新（评审 s1） */
export function useCreateTrade() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ body, key }: { body: TradeCreate; key: string }) => apiPost<Trade>('/trades', body, { idempotencyKey: key }),
    onSuccess: (t) => {
      void qc.invalidateQueries({ queryKey: ak.trades(t.account_id) });
      void qc.invalidateQueries({ queryKey: ak.reconciliation(t.account_id) });
    },
  });
}

/** POST /trades/{id}/void（v0.2.4 #12）：reason 1–200 字；已作废 → 409 */
export function useVoidTrade() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, reason }: { id: string; reason: string }) => apiPost<Trade>(`/trades/${encodeURIComponent(id)}/void`, { reason }),
    onSuccess: (t) => {
      void qc.invalidateQueries({ queryKey: ak.trades(t.account_id) });
      void qc.invalidateQueries({ queryKey: ak.reconciliation(t.account_id) });
    },
  });
}

// ---------------- §7.2 导入 ----------------
const importBatchId = (b: ImportBatchSummary) => b.batch_id;
export const useImports = (accountId: string | undefined) =>
  useCursorPages<ImportBatchSummary>({
    queryKey: ak.imports(accountId ?? ''),
    path: '/imports',
    params: { account_id: accountId },
    limit: 50,
    enabled: !!accountId,
    idOf: importBatchId,
  });

type UploadImportRequest = { file: File; account_id: string } & (
  | { kind: 'trades' }
  | { kind: 'positions'; snapshot_as_of: string | null }
  | ({ kind: 'cash_movements' } & ImportCoverageOptions)
);
export const useUploadImport = () =>
  useMutation({
    mutationFn: (v: UploadImportRequest) => {
      const f = new FormData();
      f.append('file', v.file);
      f.append('account_id', v.account_id);
      f.append('kind', v.kind);
      if (v.kind === 'positions' && v.snapshot_as_of) f.append('snapshot_as_of', v.snapshot_as_of);
      if (v.kind === 'cash_movements' && v.coverage_from && v.coverage_to) {
        f.append('coverage_from', v.coverage_from);
        f.append('coverage_to', v.coverage_to);
      }
      return apiUpload<ImportUploadResponse>('/imports', f);
    },
  });

type CachedImportBatch = ImportBatch & { verifyingOptions?: true };
/** 批次详情：uploaded/parsing 时每秒轮询，终态停止 */
export const useImportBatch = (id: string | null) =>
  useQuery<CachedImportBatch>({
    queryKey: ak.batch(id ?? ''),
    queryFn: ({ signal }) => apiGet<ImportBatch>(`/imports/${encodeURIComponent(id!)}`, undefined, signal),
    enabled: !!id,
    staleTime: 0,
    refetchInterval: (q) => (q.state.data && (q.state.data.status === 'uploaded' || q.state.data.status === 'parsing') ? 1000 : false),
  });

export interface RowFilter { status?: string; code?: string; dedup_status?: string }
/**
 * 契约 v0.2.9 #35：批次转为 discarded / failed 时服务端删除全部预览行（/rows 恒为空、errors.csv 只有表头），
 * 前端对这两种状态不再请求逐行预览，计数一律取批次头 stats。只有 previewed 才有可看的预览行。
 */
export const rowsAvailable = (status: ImportBatch['status']) => status === 'previewed';
const importRowId = (row: ImportPreviewRow) => String(row.row_no);
export const useImportRows = (id: string | null, enabled: boolean, f: RowFilter) =>
  useCursorPages<ImportPreviewRow>({
    queryKey: ak.rows(id ?? '', JSON.stringify(f)),
    path: `/imports/${encodeURIComponent(id ?? '')}/rows`,
    params: { ...f },
    limit: 200,
    enabled: !!id && enabled,
    idOf: importRowId,
  });

function useBatchMutation<V, R>(fn: (id: string, v: V) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, v }: { id: string; v: V }) => fn(id, v),
    onSettled: (_r, _e, { id }) => {
      void qc.invalidateQueries({ queryKey: ['import', id] });
      void qc.invalidateQueries({ queryKey: ['imports'] });
    },
  });
}
const p = (id: string, rest = '') => `/imports/${encodeURIComponent(id)}${rest}`;
export function useImportOptions(id: string) {
  const qc = useQueryClient();
  const batchKey = ak.batch(id);
  const mutationKey = [...batchKey, 'options'];
  // 返回同一批次时仍需等待已有的选项提交和核实请求。
  const updating = useIsMutating({ mutationKey, exact: true }) > 0;
  const mutation = useMutation({
    mutationKey,
    mutationFn: (v: ImportOptions) => apiPut<{ status: 'parsing' }>(p(id, '/options'), v),
    onSettled: async (response) => {
      // PUT 结束后丢弃旧请求，避免复用提交前开始的 GET。
      await qc.cancelQueries({ queryKey: batchKey, exact: true });
      // 取消或替换 GET 时保留待核实标记，成功写入的 GET 响应会替换它。
      qc.setQueryData<CachedImportBatch>(batchKey, (old) => old && { ...old, status: response?.status ?? old.status, verifyingOptions: true });
      if (response) {
        const rows = { queryKey: [...batchKey, 'rows'] };
        void qc.cancelQueries(rows);
        qc.removeQueries(rows);
      }
      void qc.invalidateQueries({ queryKey: ['imports'] });
      // 等待结果写入页面使用的缓存。失败走批次页原有错误态；离开页面时仍完成这次核实。
      await qc.prefetchQuery({ queryKey: batchKey, queryFn: () => apiGet<ImportBatch>(p(id)), staleTime: 0 });
    },
  });
  return { ...mutation, isPending: mutation.isPending || updating };
}
export const useResolveFinding = () =>
  useBatchMutation((id, v: ResolveFindingRequest & { finding_id: string }) =>
    apiPost<ImportFinding>(p(id, `/findings/${encodeURIComponent(v.finding_id)}/resolve`), { choice: v.choice, reason: v.reason }));
/** 确认写入：同一次确认的重试复用同一个 Idempotency-Key（调用方保存 key） */
export function useConfirmImport() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body, key }: { id: string; body: ImportConfirmRequest; key: string }) => apiPost<ImportConfirmResponse>(p(id, '/confirm'), body, { idempotencyKey: key }),
    onSuccess: ({ status }, { id }) => {
      if (status === 'committed') qc.setQueryData<ImportBatch>(ak.batch(id), (old) => old ? { ...old, status } : old);
    },
    onSettled: (_r, _e, { id }) => {
      void qc.invalidateQueries({ queryKey: ak.batch(id), exact: true });
      void qc.invalidateQueries({ queryKey: ['imports'] });
      void qc.invalidateQueries({ queryKey: ['trades'] });
      void qc.invalidateQueries({ queryKey: ['reconciliation'] });
    },
  });
}
/**
 * 放弃批次（#35）：服务端在同一事务里删掉预览行。成功后先把缓存里的批次头置为 discarded（页面随即不再挂行查询），
 * 再移除本批次的行缓存；只让批次头与列表失效，不让 /rows 被失效重拉。
 */
export function useDiscardImport() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id }: { id: string; v: null }) => apiPost<{ status: 'discarded' }>(p(id, '/discard')),
    onSuccess: (_r, { id }) => {
      qc.setQueryData<ImportBatch>(ak.batch(id), (old) => (old ? { ...old, status: 'discarded' } : old));
      void qc.cancelQueries({ queryKey: [...ak.batch(id), 'rows'] });
      qc.removeQueries({ queryKey: [...ak.batch(id), 'rows'] });
    },
    onSettled: (_r, _e, { id }) => {
      void qc.invalidateQueries({ queryKey: ak.batch(id), exact: true });
      void qc.invalidateQueries({ queryKey: ['imports'] });
    },
  });
}
export function useRevertImport() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => apiPost<{ status: 'reverted' }>(p(id, '/revert')),
    onSettled: () => {
      for (const k of ['imports', 'import', 'trades', 'reconciliation', 'portfolio']) void qc.invalidateQueries({ queryKey: [k] });
    },
  });
}

/** errors.csv：用 fetch 取回再存为文件（MSW 不拦截页面跳转，且这样能带上凭据与错误处理） */
export async function downloadErrorsCsv(batchId: string) {
  const res = await fetch(fetchUrl(buildUrl(p(batchId, '/errors.csv'))), { credentials: 'same-origin' });
  if (!res.ok) throw new ApiError(res.status, 'HTTP_ERROR', `下载失败（HTTP ${res.status}）`, null, res.headers.get('X-Request-Id'));
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `import-${batchId.slice(0, 8)}-errors.csv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ---------------- 对账 ----------------
export const useReconciliation = (accountId: string | undefined) =>
  useQuery({
    queryKey: ak.reconciliation(accountId ?? ''),
    queryFn: ({ signal }) => apiGet<Reconciliation>('/reconciliation', { account_id: accountId }, signal),
    enabled: !!accountId,
  });
