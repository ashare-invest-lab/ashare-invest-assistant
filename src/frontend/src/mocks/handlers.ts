import { withExampleReportExplanation } from './explanationFixtures';
import { phase2Handlers, resetPhase2 } from './phase2Handlers';
import { promotionHandlers, resetPromotions } from './promotionHandlers';
import { resetReviews, reviewHandlers } from './reviewHandlers';
/**
 * MSW 处理器：按契约 v0.2.8 §7 的路径与响应结构返回示例数据。只拦截同源 `/api/v1/*`。
 * 未实现的端点统一返回 404 + 契约错误信封（code=NOT_FOUND），便于发现漏接。
 */
import { http, HttpResponse, delay, matchRequestUrl } from 'msw';
import { resetIngestAlertsMock } from './ingestAlerts';
import { compareQuoteInstants } from '../api/httpQuoteValidation';
import type { DataStatusBlock, Gap, TerminalScope, TodayResponse } from '../api/types';
import type { SectorKind } from '../api/marketTypes';
import { accountHandlers } from './accountHandlers';
import { openQuoteMissingFor, quarantinedCodes, reconHandlers } from './reconMock';
import { resetStrategies, strategyHandlers } from './strategyHandlers';
import { reasonsNow, resetSignals, signalHandlers, signalsNow } from './signalHandlers';
import { draftsNow, planHandlers, resetPlanDrafts } from './planHandlers';
import { candidateHandlers, resetCandidates } from './candidateHandlers';
import { resetWatchlist, watchlistHandlers } from './watchlistHandlers';
import { planAlertHandlers, resetPlansAlerts } from './planAlertHandlers';
import { errorBody, jsonWithEtag, notFound, page, validation } from './handlerUtils';
import { allNotifications, findNotification, markAllNotificationsRead, markNotificationRead, resetNotificationStore } from './notificationStore';
import { resetStreamMock, streamHandlers } from './streamHandlers';
import { resetSuggestions, suggestionHandlers } from './suggestionHandlers';
import { currentUser, resetSession } from './session';
import { licenceState } from './licenceStore';
import { LICENCE_UNAVAILABLE } from '../i18n/licenceLabels';
import type { DataStatus } from '../api/enums';
import {
  ACCOUNT_ID, CONFIRMED_DAILY_SUSPENSION, DAILY_REPORTS, HORIZON_ASSESSMENTS, noviceAssessment, DAILY_REPORT_LIST, HEALTH_READY, NOW, PORTFOLIO, QUOTES,
  SIGNAL_EVENTS, TERMINAL_ACCOUNT, TERMINAL_ROWS, TRADE_DATE, dailyBars, intradayBars, SECURITY_CODES,
} from './fixtures';
import {
  ETF_QUOTES, INDEX_SPECS, MARKET_OVERVIEW, announcements, announcementsMeta, factors, financials, fundFlows, indexBars, searchSecurities, sectorFlows,
  etfNotApplicable, isEtf, securityProfile, toWeekly,
} from './marketFixtures';
import { ENUMS } from '../api/enums';
import { TODAY_EVIDENCE, riskEvents, todayAlerts, todayDataGaps, todayPlanTriggers, todaySamples, todayTView } from './todayFixtures';
import { resetRestrictions, restrictionHandlers } from './restrictionHandlers';

/**
 * T-F26（契约 v0.2.9 内 #33 ②，SecurityHit.quote_missing）：按当前用户本人证书给值。
 * 证书可用（示例里只把 active 当作可用，且视为已完成过对账）→ 有未关闭 quote_missing 差异为 true，否则 false；
 * 未设置或不可用 → null。ETF、指数在 searchSecurities 里恒为 null。示例数据中隔离区代码本来就不在证券池里。
 */
function quoteMissingForViewer(): (code: string) => boolean | null {
  const u = currentUser();
  if (!u || licenceState(u.id) !== 'active') return () => null;
  const missing = openQuoteMissingFor(u.id);
  const quarantined = quarantinedCodes();
  return (code) => (quarantined.has(code) ? null : missing.has(code));
}

export { errorBody };

const API = '/api/v1';

// 会话内可变状态：通知已读 / SSE 推送新增（notificationStore，T-F14）
const notifications = allNotifications;
export function resetMockState() {
  resetPhase2();
  resetNotificationStore();
  resetStreamMock();
  resetSuggestions();
  resetSession();
  resetStrategies();
  resetPromotions();
  resetSignals();
  resetPlanDrafts();
  resetCandidates();
  resetWatchlist();
  resetPlansAlerts();
  resetIngestAlertsMock();
  resetRestrictions();
  resetReviews();
}

/** 浏览器里加一点延迟让加载态可见；测试（node）里不延迟 */
const lag = () => (typeof window !== 'undefined' && import.meta.env.MODE !== 'test' ? delay(80) : Promise.resolve());

const isIndex = (code: string) => INDEX_SPECS.some((x) => x.code === code);
/** 指数没有财务、资金流：200 + 空列表 + unavailable + no_source（§7.3 v0.2.7） */
const indexEmpty = (code: string, key: string) => ({
  security_code: code, name: INDEX_SPECS.find((x) => x.code === code)!.name, items: [], sources: [],
  data_status: 'unavailable' as DataStatus, data_as_of: NOW, gaps: [{ key, reason: 'no_source', message: '指数没有该项数据（示例）' }] as Gap[],
});

const LEVEL: Record<string, number> = { info: 1, warning: 2, critical: 3 };

/**
 * 契约 v0.2.6：用户数据证书不可用时，行情读取接口仍返回缓存，但 data_status 为 stale / unavailable，
 * gaps 带 reason=data_licence_unavailable（评审 T-F22a M2）。用 setMockLicence(uid, {status:'expired'}) 等切换。
 */
function licenceOut(): boolean {
  const u = currentUser();
  return !!u && LICENCE_UNAVAILABLE.includes(licenceState(u.id));
}
const licenceGap = (key: string): Gap => ({ key, reason: 'data_licence_unavailable', message: '你的数据证书不可用，展示的是缓存数据（示例）' });
type Block = { data_status: DataStatus; gaps: Gap[] };
/** stale：保留缓存内容；unavailable：清空列表（没有可用缓存） */
function degrade<T extends Block>(body: T, key: string, mode: 'stale' | 'unavailable' = 'stale'): T {
  if (!licenceOut()) return body;
  const out = { ...body, data_status: mode, gaps: [...body.gaps, licenceGap(key)] };
  return mode === 'unavailable' && 'items' in out ? { ...out, items: [] } : out;
}


/**
 * F-08：旧代码 → 新代码。对齐后端 B-04（bars_read.PlaceholderBarsReader 查 security_code_history）。
 * 从示例证券档案的 code_history 推导，不手写编造。
 * 惰性构建：模块顶层求值会撞上 fixtures 的导入初始化顺序，导致表为空。
 */
let oldCodeMap: Record<string, string> | null = null;
function oldCodeToNew(): Record<string, string> {
  if (!oldCodeMap) {
    oldCodeMap = Object.fromEntries(
      SECURITY_CODES.flatMap((code) => {
        const p = securityProfile(code);
        return (p?.code_history ?? []).map((h) => [h.security_code, code] as const);
      }),
    );
  }
  return oldCodeMap;
}

/** v0.2.3 #12：/today 首页聚合 mock（契约 §7.3；每个列表 ≤ 50，more 表示是否截断） */
function todayBody(): TodayResponse & DataStatusBlock & { stale_threshold_s: number } {
  const more = <T,>(items: T[]) => ({ items: items.slice(0, 50), more: items.length > 50 });
  const report = DAILY_REPORTS[0];
  const samples = todaySamples();
  const events = riskEvents().filter((e) => e.status === 'active');
  const u = currentUser();
  const licOut = !!u && (licenceOut() || licenceState(u.id) === 'not_set');
  // T-F36/T-F36b：持仓行一律带 t_view，非持仓行为 null（契约 intraday-bars.md §3.7 ①）
  const focus = more(TERMINAL_ROWS.filter((r) => r.focus).map((r, i) => ({ ...r, t_view: todayTView(r, i) })));
  const dataGaps = todayDataGaps(licOut).slice(0, 50);
  const gaps = dataGaps.map(({ key, reason, message }) => ({ key, reason, message }));
  const dataTimes = focus.items.flatMap(({ data_as_of }) => data_as_of === null ? [] : [data_as_of]);
  const statuses = [TERMINAL_ACCOUNT, ...focus.items].map(({ data_status }) => data_status);
  const hasMissingData = gaps.length > 0 || statuses.includes('partial') || statuses.includes('unavailable');
  const alerts = todayAlerts();
  const triggers = todayPlanTriggers();
  // 只带被引用到的 evidence（契约：alerts、plan_triggers 的 evidence_ids 都能在 evidence[] 找到）
  const used = new Set([...alerts, ...triggers].flatMap((x) => x.evidence_ids));
  return {
    account_id: TERMINAL_ACCOUNT.account_id, server_time: NOW, trade_date: TRADE_DATE, session: 'morning',
    data_as_of: dataTimes.sort(compareQuoteInstants)[0] ?? null,
    data_status: hasMissingData ? 'partial' : statuses.includes('stale') ? 'stale' : 'fresh',
    gaps,
    stale_threshold_s: 2 * 15, // config/realtime.yaml 默认阈值为 null，取 2 × quote_interval_s
    market: { regime: TERMINAL_ACCOUNT.regime, regime_position_range: TERMINAL_ACCOUNT.regime_position_range, data_status: 'fresh' },
    focus,
    // T-F18：取自计划草案 mock 的当前状态（待确认 + 条件已变）
    pending_plan_drafts: more(draftsNow().filter((d) => d.status === 'pending' || d.status === 'stale').map((d) => ({
      id: d.id, security_code: d.security_code, name: d.name, action: d.action, valid_until: d.valid_until, status: d.status,
    }))),
    released_reasons: more([...reasonsNow().filter((r) => r.status === 'released' && r.released_at).map((r) => {
      const cs = signalsNow().find((c) => c.id === r.signal_id);
      return { reason_id: r.id, signal_id: r.signal_id, code: r.code, security_code: cs?.security_code ?? '', name: cs?.name ?? '', released_at: r.released_at! };
    }), ...samples.released]),
    // v0.2.7：risk_event_id 指向 /risk-controls/events 中 status=active 的事件
    risk_flags: more(events.map(({ control, level, message, gated_actions, quantity_cap, evidence_ids, security_code, name, id }) => ({
      control, level, message, gated_actions, quantity_cap, evidence_ids, security_code, name, risk_event_id: id,
    })).sort((a, b) => LEVEL[b.level] - LEVEL[a.level])),
    invalidations_today: more(samples.invalidations),
    daily_report: { date: TRADE_DATE, status: 'not_yet' },
    reconciliation: report.reconciliation,
    unread_notifications: notifications().filter((n) => n.read_at === null).length,
    alerts: more(alerts),
    plan_triggers: more(triggers),
    data_gaps: { items: dataGaps, more: false },
    evidence: TODAY_EVIDENCE.filter((e) => used.has(e.id)),
  };
}

const routeHandlers = [
  // SSE /stream（契约 §8，T-F14，见 streamHandlers.ts；全部在本地生成，不发外网请求）
  ...streamHandlers,
  // 鉴权、账号、券商账户、成交、导入、对账（T-F02/T-F02a/T-F04，见 accountHandlers.ts）
  ...accountHandlers,
  ...phase2Handlers,
  // 证券主数据对账（T-F25，见 reconMock.ts；管理员校验在 accountHandlers 前置处理里）
  ...reconHandlers,
  // 策略库最小模拟（T-F22，见 strategyHandlers.ts）
  ...promotionHandlers,
  ...strategyHandlers,
  http.get(`${API}/health/ready`, () => HttpResponse.json(HEALTH_READY)),

  http.get(`${API}/terminal`, async ({ request }) => {
    await lag();
    const scope = (new URL(request.url).searchParams.get('scope') ?? 'all') as TerminalScope;
    if (!['all', 'watchlist', 'holdings'].includes(scope)) return validation('scope', 'scope 取值为 all|watchlist|holdings');
    const rows = TERMINAL_ROWS.filter((r) => (scope === 'all' ? true : scope === 'holdings' ? r.holding !== null : r.in_watchlist));
    // v0.2.3 #16：trade_date 由服务端给出；弱 ETag，If-None-Match 未变时 304
    const shown = rows.slice(0, 300);
    // 契约 T-A169：顶层 data_as_of 取实际返回行中最早的非空时点，全空为 null
    const asOf = shown.flatMap(({ data_as_of }) => data_as_of === null ? [] : [data_as_of]).sort(compareQuoteInstants)[0] ?? null;
    return jsonWithEtag(request, {
      account_id: TERMINAL_ACCOUNT.account_id, server_time: NOW, trade_date: TRADE_DATE, session: 'morning', data_as_of: asOf, account: TERMINAL_ACCOUNT, rows: shown, truncated: rows.length > 300,
      stale_threshold_s: 2 * 15, // 同 todayBody，config/realtime.yaml 默认阈值为 null，取 2 × quote_interval_s
      unread_notifications: notifications().filter((n) => n.read_at === null).length,
    });
  }),
  http.get(`${API}/today`, async ({ request }) => {
    await lag();
    return jsonWithEtag(request, todayBody());
  }),
  // v0.2.7 §7.5 风控事件：?status=active|cleared&control=&security_code=，triggered_at desc, id desc
  http.get(`${API}/risk-controls/events`, ({ request }) => {
    const url = new URL(request.url);
    const st = url.searchParams.get('status');
    if (st && !['active', 'cleared'].includes(st)) return validation('status', 'status 取值为 active|cleared');
    const control = url.searchParams.get('control');
    const code = url.searchParams.get('security_code');
    const since = url.searchParams.get('since');
    if (since && !Number.isFinite(Date.parse(since))) return validation('since', 'since必须是日期时间');
    if (control && !(ENUMS.risk_control as readonly string[]).includes(control)) return validation('control', '未知风控项');
    return HttpResponse.json(page(riskEvents().filter((e) => (!st || e.status === st) && (!control || e.control === control) && (!code || e.security_code === code) && (!since || Date.parse(e.triggered_at) >= Date.parse(since))), url));
  }),
  // IS_MOCK 由 lib/env.ts 按 VITE_USE_MOCK 控制；关闭 MSW 后 useMarketOverview 走同源 GET /market/overview，供 T-B210 真接口接入。
  http.get(`${API}/market/overview`, () => HttpResponse.json(degrade(MARKET_OVERVIEW, 'market.overview'))),
  // 自选股 GET/POST/DELETE（T-F33，见 watchlistHandlers.ts）
  ...watchlistHandlers,
  http.get(`${API}/horizon-assessments`, async ({ request }) => {
    await lag();
    const code = new URL(request.url).searchParams.get('security_code');
    if (!code) return validation('security_code', 'security_code 必填');
    const a = HORIZON_ASSESSMENTS[code];
    if (!a) return notFound('周期分类结果');
    return HttpResponse.json(currentUser()?.username === 'novice_user' ? noviceAssessment(a) : a);
  }),
  // v0.2.4 #14：account_id 可选；示例数据的持仓都在主账户，其他账户为空
  http.get(`${API}/portfolio`, ({ request }) => {
    const id = new URL(request.url).searchParams.get('account_id');
    if (id === ACCOUNT_ID) return HttpResponse.json(PORTFOLIO);
    // 备用账户没有资金凭据；合并时保留主账户已知持仓。
    // v0.2.9 #31 ①：除 exposure.sector 外任一缺口（含 cash）使 data_status=partial（评审 5969886 m1）
    return HttpResponse.json({
      ...PORTFOLIO, total_assets: null, cash: null, positions: id ? [] : PORTFOLIO.positions.map(p => ({ ...p, weight_pct: null })), exposure: { sector: [] }, data_status: 'partial',
      gaps: [{ key: 'cash', reason: 'user_input_missing', message: '该账户还没有现金记录（示例）' }],
    });
  }),
  http.get(`${API}/quotes`, ({ request }) => {
    const codes = (new URL(request.url).searchParams.get('codes') ?? '').split(',').filter(Boolean);
    if (codes.length > 200) return validation('codes', 'codes 最多 200 个');
    // ETF 只在明确请求时返回（示例自选里没有 ETF）
    const items = codes.length ? [...QUOTES, ...ETF_QUOTES].filter((q) => codes.includes(q.security_code)) : QUOTES;
    const quotes: typeof QUOTES = licenceOut()
      ? items.map(({ security_code, name }) => ({
        security_code,
        name,
        price: null,
        change_pct: null,
        volume: null,
        amount: null,
        t: null,
        data_as_of: null,
        data_status: 'unavailable',
        gaps: [{ key: 'quotes', reason: 'data_licence_unavailable', message: '你的数据证书不可用（示例）' }],
      }))
      : items.map((q) => degrade(q, `quote.${q.security_code}`));
    return jsonWithEtag(request, { items: quotes });
  }),
  http.get(`${API}/securities/:code/bars`, async ({ params, request }) => {
    await lag();
    const url = new URL(request.url);
    // 评审 T-F22a m16：契约规定 freq 必填
    const freq = url.searchParams.get('freq');
    if (!freq) return validation('freq', 'freq 必填');
    const adjust = url.searchParams.get('adjust') ?? (freq === '1m' ? 'none' : 'qfq');
    if (!['1m', 'd', 'w'].includes(freq)) return validation('freq', 'freq 取值为 1m|d|w');
    if (freq === '1m' && adjust !== 'none') return validation('adjust', '1m 只支持 adjust=none');
    const code = String(params.code);
    // F-08 对齐后端 B-04（bars_read.PlaceholderBarsReader）：
    // ① 旧代码 → 404 且带 details.superseded_by（契约 §7.3，前端 isSuperseded() 据此提示改用新代码）
    const oldCode = oldCodeToNew()[code];
    if (oldCode) {
      return HttpResponse.json(errorBody('NOT_FOUND', '证券代码已停用', { superseded_by: oldCode }), { status: 404 });
    }
    // 个股用 fixtures 规格，指数用 marketFixtures；周线由日线聚合（T-F03）
    const day = dailyBars(code) ?? indexBars(code, 'd');
    const res = freq === '1m' ? intradayBars(code) ?? indexBars(code, '1m') : freq === 'w' ? day && toWeekly(day) : day;
    if (!res) return notFound('证券');
    // 契约：before + limit 向前翻页，limit 默认 500、最大 2000；截取后 next_before 指向更早一页
    const limit = Number(url.searchParams.get('limit') ?? 500);
    if (!Number.isInteger(limit) || limit < 1 || limit > 2000) return validation('limit', 'limit 取值 1–2000');
    const before = url.searchParams.get('before');
    // F-08：补 from/to 日期窗过滤（契约 §7.3 bars 支持 from/to，原 mock 未实现）
    const from = url.searchParams.get('from');
    const to = url.searchParams.get('to');
    let pool = before ? res.items.filter((b) => b.t < before) : res.items;
    // from/to 为包含端点的交易日期；1m 的 t 是 +08:00 datetime，不能直接与 to 日期比较。
    if (from) pool = pool.filter((b) => b.t.slice(0, 10) >= from);
    if (to) pool = pool.filter((b) => b.t.slice(0, 10) <= to);
    const rawDaily = freq === 'd' && adjust === 'none';
    const { code: suspendedCode, date: suspendedDate, owner } = CONFIRMED_DAILY_SUSPENSION;
    const confirmedSuspension = rawDaily && code === suspendedCode
      && currentUser()?.id === owner && licenceState(owner) === 'active'
      && (!from || from <= suspendedDate) && (!to || to >= suspendedDate) && (!before || suspendedDate < before);
    const suspendedGap: Gap | undefined = confirmedSuspension
      ? { key: `bars.${suspendedDate}`, reason: 'suspended', message: '当日停牌（示例）' }
      : undefined;
    // 空窗按证书状态与明确停牌证据区分，其余沿用无源说明。
    if (pool.length === 0) {
      const gap = suspendedGap ?? (rawDaily && licenceOut() ? licenceGap('bars') :
        { key: 'bars', reason: 'no_source', message: '行情读取源尚未接入（示例数据）' });
      return HttpResponse.json({
        security_code: res.security_code, name: res.name, freq: res.freq, adjust: rawDaily ? 'none' : res.adjust,
        pre_close: null, adjust_as_of: null, next_before: null, items: [],
        data_status: 'unavailable', data_as_of: null, gaps: [gap],
      });
    }
    const items = pool.slice(-limit);
    const body = { ...res, items, next_before: pool.length > items.length ? items[0].t : null };
    if (suspendedGap) return HttpResponse.json({ ...body, adjust: 'none', adjust_as_of: null, gaps: [suspendedGap] });
    // 证书不可用：分时没有可用缓存 → unavailable；日/周保留缓存 → stale
    return HttpResponse.json(degrade(body, `bars.${code}.${freq}`, freq === '1m' ? 'unavailable' : 'stale'));
  }),

  // ---- T-F03 个股档案 / 市场概览 ----
  // 契约 §7.3（v0.2.7）：证券搜索（不分页）；/securities?q= 为别名，结构保持 [{security_code, name}]
  http.get(`${API}/securities/search`, async ({ request }) => {
    await lag();
    const url = new URL(request.url);
    const q = (url.searchParams.get('q') ?? '').normalize('NFKC').replace(/\s+/g, '');
    if (q.length < 1 || q.length > 20) return validation('q', 'q 归一化后长度 1–20');
    const limit = Number(url.searchParams.get('limit') ?? 20);
    if (!Number.isInteger(limit) || limit < 1 || limit > 50) return validation('limit', 'limit 取值 1–50');
    const types = (url.searchParams.get('types') ?? '').split(',').filter(Boolean);
    if (types.some((t) => !['stock', 'cdr', 'etf', 'index'].includes(t))) return validation('types', 'types 取值 stock|cdr|etf|index');
    // v0.2.9 内 #33 ② ⑥：include_delisted 只收 true|false（示例数据没有 delisted 证券，取值只做校验）
    const inc = url.searchParams.get('include_delisted');
    if (inc !== null && inc !== 'true' && inc !== 'false') return validation('include_delisted', 'include_delisted 取值 true|false');
    return HttpResponse.json(searchSecurities(q, { types, limit, quoteMissing: quoteMissingForViewer() }));
  }),
  http.get(`${API}/securities`, async ({ request }) => {
    await lag();
    const q = new URL(request.url).searchParams.get('q') ?? '';
    if (!q.trim()) return validation('q', 'q 必填');
    return HttpResponse.json(searchSecurities(q).items.map(({ security_code, name }) => ({ security_code, name })));
  }),
  http.get(`${API}/securities/:code`, async ({ params }) => {
    await lag();
    // v0.2.9 内 #33 ②：隔离区（未关闭的 vendor_unknown）的代码不在主数据里 → 404
    if (quarantinedCodes().has(String(params.code))) return notFound('证券');
    const p = securityProfile(String(params.code));
    return p ? HttpResponse.json(degrade(p, `profile.${p.security_code}`)) : notFound('证券');
  }),
  // 指数：财务、资金流返回 200 空列表 + unavailable + no_source（§7.3 v0.2.7）
  http.get(`${API}/securities/:code/financials`, async ({ params, request }) => {
    await lag();
    const code = String(params.code);
    const limit = Number(new URL(request.url).searchParams.get('limit') ?? 8);
    if (!Number.isInteger(limit) || limit < 1 || limit > 40) return validation('limit', 'limit 取值 1–40');
    if (isIndex(code)) return HttpResponse.json(indexEmpty(code, 'financials'));
    if (isEtf(code)) return HttpResponse.json(etfNotApplicable(code, 'financials'));
    const f = financials(code, limit);
    return f ? HttpResponse.json(degrade(f, 'financials')) : notFound('证券');
  }),
  http.get(`${API}/securities/:code/fund-flows`, async ({ params, request }) => {
    await lag();
    const code = String(params.code);
    const days = Number(new URL(request.url).searchParams.get('days') ?? 60);
    if (!Number.isInteger(days) || days < 1 || days > 250) return validation('days', 'days 取值 1–250');
    if (isIndex(code)) return HttpResponse.json(indexEmpty(code, 'fund_flows'));
    if (isEtf(code)) return HttpResponse.json(etfNotApplicable(code, 'fund_flows'));
    const f = fundFlows(code, days);
    return f ? HttpResponse.json(degrade(f, 'fund_flows')) : notFound('证券');
  }),
  http.get(`${API}/securities/:code/factors`, async ({ params, request }) => {
    await lag();
    // F-12 / #71：后端强制 `value.trade_date === query.trade_date`——请求带合法 trade_date 时原样透传，
    // 不带则为 null。mock 必须同口径，否则联调时看不出「透传」这条契约。
    const requestedDate = new URL(request.url).searchParams.get('trade_date');
    if (requestedDate !== null && !/^\d{4}-\d{2}-\d{2}$/.test(requestedDate)) {
      return validation('trade_date', 'trade_date 须为 YYYY-MM-DD');
    }
    if (isEtf(String(params.code))) {
      // F-10 / T-A158：ETF 同形空态，gap=not_applicable；两个字段为 null，不下发合成版本
      // F-14 / A-12：ETF 没有因子数据 → 不存在「截至」时点，data_as_of 也置 null（不沿用 etfNotApplicable 的 NOW 占位）
      return HttpResponse.json({
        ...etfNotApplicable(String(params.code), 'factors'), trade_date: requestedDate, factor_set_version: null,
        counts: { total: 0, by_category: {} }, data_as_of: null,
      });
    }
    const f = factors(String(params.code));
    if (!f) return notFound('证券');
    // 空态（无因子批次）：透传请求日期；有数据时同样以请求日期为准（后端如此）
    if (!f.items.length) return HttpResponse.json({ ...f, trade_date: requestedDate });
    return HttpResponse.json(degrade({ ...f, trade_date: requestedDate ?? f.trade_date }, 'factors'));
  }),
  http.get(`${API}/securities/:code/announcements`, async ({ params, request }) => {
    await lag();
    if (isEtf(String(params.code))) {
      return HttpResponse.json({ ...page([], new URL(request.url)), ...announcementsMeta(), ...etfNotApplicable(String(params.code), 'announcements') });
    }
    const list = announcements(String(params.code));
    if (!list) return notFound('证券');
    return HttpResponse.json(degrade({ ...page(list, new URL(request.url)), ...announcementsMeta() }, 'announcements'));
  }),
  http.get(`${API}/market/sector-flows`, async ({ request }) => {
    await lag();
    const url = new URL(request.url);
    const kind = url.searchParams.get('kind') as SectorKind | null;
    if (!kind || !['industry', 'concept'].includes(kind)) return validation('kind', 'kind 必填，取值为 industry|concept');
    const sort = url.searchParams.get('sort') ?? 'main_net_desc';
    if (!(ENUMS.sector_sort as readonly string[]).includes(sort)) return validation('sort', 'sort 取值见 sector_sort');
    const limit = Number(url.searchParams.get('limit') ?? 20);
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) return validation('limit', 'limit 取值 1–100');
    return jsonWithEtag(request, degrade(sectorFlows(kind, limit, sort), `sector_flows.${kind}`, 'unavailable'));
  }),

  // 候选信号卡：列表 / 详情 / 刷新 / 用户动作 / 跟踪（T-F12，见 suggestionHandlers.ts）
  ...suggestionHandlers,
  // 候选信号与不可执行原因（T-F17，见 signalHandlers.ts）
  ...signalHandlers,
  // 计划草案（T-F18，见 planHandlers.ts）
  ...planHandlers,
  // 研究候选（T-F23，见 candidateHandlers.ts）
  ...candidateHandlers,
  // 操作计划与提醒（T-F23 裁定跟进，§7.7B，见 planAlertHandlers.ts）
  ...planAlertHandlers,
  ...restrictionHandlers,
  // 复盘页面虚构夹具（T-F69；后端 V1 路由尚未实现）
  ...reviewHandlers,
  http.get(`${API}/signals`, ({ request }) => {
    const url = new URL(request.url);
    const code = url.searchParams.get('security_code');
    const since = url.searchParams.get('since');
    const sinceMs = since ? Date.parse(since) : NaN;
    if (since && Number.isNaN(sinceMs)) return validation('since', 'since 须为 ISO 8601 时间');
    const items = SIGNAL_EVENTS.filter((e) => (!code || e.security_code === code) && (!since || Date.parse(e.at) >= sinceMs)).sort((a, b) => b.at.localeCompare(a.at));
    return HttpResponse.json(page(items, url));
  }),

  http.get(`${API}/notifications/unread-count`, () => HttpResponse.json({ count: notifications().filter((n) => n.read_at === null).length })),
  http.get(`${API}/notifications`, ({ request }) => {
    const url = new URL(request.url);
    const unreadRaw = url.searchParams.get('unread');
    if (unreadRaw !== null && unreadRaw !== 'true' && unreadRaw !== 'false') return validation('unread', 'unread 取值为 true|false');
    const kind = url.searchParams.get('kind');
    if (kind !== null && !(ENUMS.notification_kind as readonly string[]).includes(kind)) return validation('kind', 'kind 不是有效的通知类型');
    const unread = unreadRaw === 'true';
    return HttpResponse.json(page(notifications().filter((n) => (!unread || n.read_at === null) && (!kind || n.kind === kind)), url));
  }),
  // §7.8：已读 / 全部已读幂等，204；重复调用不改已读时间
  http.post(`${API}/notifications/read-all`, () => {
    markAllNotificationsRead();
    return new HttpResponse(null, { status: 204 });
  }),
  http.post(`${API}/notifications/:id/read`, ({ params }) => {
    if (!findNotification(String(params.id))) return notFound('通知');
    markNotificationRead(String(params.id));
    return new HttpResponse(null, { status: 204 });
  }),

  http.get(`${API}/daily-reports`, ({ request }) => HttpResponse.json(page(DAILY_REPORT_LIST, new URL(request.url)))),
  http.get(`${API}/daily-reports/:date`, ({ params }) => {
    const d = DAILY_REPORTS.find((x) => x.date === params.date);
    return d ? HttpResponse.json(withExampleReportExplanation(d)) : notFound('日报');
  }),

];

/** 路径存在但方法不对时的允许方法（评审 m2）；/admin/* 例外，按契约 §1.3 对外一律 404 */
function allowedMethods(url: URL): string[] {
  const out = new Set<string>();
  for (const h of routeHandlers) {
    const { method, path } = h.info;
    if (typeof method !== 'string' || typeof path !== 'string') continue;
    if (matchRequestUrl(url, path, url.origin).matches) out.add(method.toUpperCase());
  }
  return [...out];
}

export const handlers = [
  ...routeHandlers,
  // 兜底：方法不对 → 405 + Allow；其余 /api/v1/* → 404 信封（示例数据未覆盖）
  http.all(`${API}/*`, ({ request }) => {
    const url = new URL(request.url);
    const allow = url.pathname.startsWith(`${API}/admin/`) ? [] : allowedMethods(url);
    if (allow.length) {
      return HttpResponse.json(errorBody('METHOD_NOT_ALLOWED', `该端点不支持 ${request.method}`, { allowed: allow }), { status: 405, headers: { Allow: allow.join(', ') } });
    }
    return HttpResponse.json(errorBody('NOT_FOUND', `示例数据未覆盖该端点：${url.pathname}`), { status: 404 });
  }),
];
