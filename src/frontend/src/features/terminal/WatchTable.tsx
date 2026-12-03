import { labelOf, tagOf } from '../../lib/explanations';
import { useMemo } from 'react';
import { Segmented, Tooltip } from 'antd';
import { StarFilled } from '@ant-design/icons';
import { securityTypeOf, type TerminalAccount, type TerminalQuote, type TerminalRow, type TerminalScope } from '../../api/types';
import { DataGrid, type DataColumn } from '../../components/DataGrid';
import { ActionBadge, ConsensusBadge, DataStatusTag } from '../../components/common';
import { DATA_STATUS, EXECUTABILITY, REGIME, RISK_LEVEL } from '../../i18n/labels';
import { fmtAmount, fmtNum, fmtPrice, fmtTime, pctClass, signed } from '../../lib/format';
import { closedSessionQuoteDate, isQuoteStale, quoteClockText, quoteCloseTag, quoteTime } from '../../lib/quoteDisplay';
import type { QuoteFreshnessOptions } from '../../lib/quoteDisplay';

const SCOPES: { label: string; value: TerminalScope }[] = [
  { label: '全部', value: 'all' },
  { label: '持仓', value: 'holdings' },
  { label: '自选', value: 'watchlist' },
];

export function AccountStrip({ account, gaps = [] }: { account: TerminalAccount | null | undefined; gaps?: { key: string; message: string }[] }) {
  if (!account) return <div className="acct-strip muted small">未选择账户</div>;
  const r = account.regime_position_range;
  const cashBasis = account.cash_available_basis;
  const messages = [...new Set(gaps.filter(g => ['cash', 'positions.quantity', 'account.cash_available', 'account.pnl_day'].includes(g.key)).map(g => g.message))];
  return (
    <div className="acct-strip" data-testid="account-strip">
      <div><label>总资产</label><b className="mono">{fmtNum(account.total_assets, 0)}</b></div>
      <div><label>可用资金</label><b className="mono">{fmtNum(account.cash_available, 0)}</b>
        {cashBasis === 'trade_balance' || cashBasis === 'snapshot_balance' ? (
          <span className="muted small">{cashBasis === 'trade_balance' ? '按成交末余额参考' : '按快照余额参考'}</span>
        ) : null}
      </div>
      <div><label>总仓位</label><b className="mono">{account.position_pct === null ? '—（缺少资产分母）' : `${fmtNum(account.position_pct, 1)}%`}</b></div>
      <div><label>当日盈亏</label><b className={`mono ${pctClass(account.pnl_day)}`}>{account.pnl_day === null ? '—（缺少计算基准）' : signed(account.pnl_day, 0)}</b></div>
      <div>
        <label>大盘环境</label>
        <b>{account.regime ? (labelOf(REGIME, account.regime) ?? '未知') : '—'}</b>
        {r ? <span className="muted small"> 参考区间 {fmtNum(r.min_pct, 0)}–{fmtNum(r.max_pct, 0)}%</span> : null}
      </div>
      <div><label>数据</label><DataStatusTag status={account.data_status} /></div>
      {messages.map(message => <span className="muted small" key={message}>{message}</span>)}
    </div>
  );
}

/** 行 id 用稳定引用（批量事务按 id 对齐） */
const rowIdOf = (r: TerminalRow) => r.security_code;

function finiteDecimal(value: unknown): number | null {
  if (typeof value !== 'number' && (typeof value !== 'string' || value.trim() === '')) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

const weightOf = (r: TerminalRow) => finiteDecimal(r.holding?.weight_pct);
const amountOf = (r: TerminalRow) => finiteDecimal(r.quote?.amount);
const weightFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, useGrouping: false });

function closingQuoteTime(quote: TerminalQuote | null): number | null {
  // SSE 可以原位更新报价，只有仍绑定在同一报价时点的证据才有效。
  return quote && quote.closing_snapshot_at === quote.t ? quoteTime(quote.t) : null;
}

function quoteDisplayState(row: TerminalRow, freshness: QuoteFreshnessOptions) {
  const { now, session, tradeDate } = freshness;
  const t = row.quote?.t;
  const closingAt = closingQuoteTime(row.quote);
  const observedAt = typeof now === 'string' ? quoteTime(now) : null;
  const verifiedClosing = closingAt !== null;
  const pendingClose = closingAt !== null && observedAt !== null && closingAt <= observedAt
    && session === 'closed' && tradeDate !== undefined
    && fmtTime(t).slice(0, 10) === tradeDate && fmtTime(now).slice(0, 10) === tradeDate;
  const aged = now !== undefined && isQuoteStale(t, freshness);
  const stale = !pendingClose && (verifiedClosing || row.data_status === 'stale' || (row.data_status === 'fresh' && aged));
  return { verifiedClosing, pendingClose, aged, stale };
}

export function WatchTable({ rows, loading, scope, onScope, selected, onSelect, onOpen, serverTime, session, tradeDate, staleThresholdS }: {
  rows: TerminalRow[];
  loading: boolean;
  scope: TerminalScope;
  onScope: (s: TerminalScope) => void;
  selected: string | null;
  onSelect: (r: TerminalRow) => void;
  onOpen: (r: TerminalRow) => void;
  serverTime?: string;
  session?: string;
  tradeDate?: string;
  staleThresholdS?: number | null;
}) {
  const freshness = useMemo(() => ({ now: serverTime, session, tradeDate, staleThresholdS }), [serverTime, session, tradeDate, staleThresholdS]);
  const columns = useMemo<DataColumn<TerminalRow>[]>(() => [
    {
      key: 'name', header: '简称 / 代码', width: 162, pinned: 'left', value: (r) => r.security_code,
      render: (r) => (
        <div className="cell-name">
          {r.focus ? <StarFilled className="star" /> : null}{r.name}
          {r.holding ? <span className="hold-mark">持</span> : null}
          <span className="mono muted small" style={{ marginLeft: 4 }}>{r.security_code}</span>
        </div>
      ),
    },
    {
      key: 'price', header: '现价', width: 132, numeric: true, value: (r) => (r.quote?.price != null && r.quote.price !== '' ? Number(r.quote.price) : null),
      refreshOnRowUpdate: true,
      render: (r) => {
        const q = r.quote;
        if (!q) return <span className="muted">—</span>;
        const { verifiedClosing, pendingClose, stale } = quoteDisplayState(r, freshness);
        const formalClose = q.formal_close_at === q.t;
        const quoteDate = fmtTime(q.t).slice(0, 10);
        const priorSession = tradeDate !== undefined && quoteDate < tradeDate;
        const closeTag = !verifiedClosing && (formalClose || priorSession)
          ? quoteCloseTag(r.data_status, q.t, r.data_as_of, freshness) : null;
        const currentCloseDate = closedSessionQuoteDate(q.t, freshness);
        const showPersonalCloseTime = currentCloseDate !== null && !formalClose;
        const formattedTime = pendingClose || showPersonalCloseTime || (stale && !closeTag) ? fmtTime(q.t) : '';
        const clock = formattedTime ? quoteClockText(formattedTime) : null;
        const date = clock && clock !== '—' ? formattedTime.slice(0, 10) : null;
        const hasPrice = q.price != null && q.price !== '';
        const freshCloseDate = hasPrice && formalClose && r.data_status === 'fresh' && !stale ? currentCloseDate : null;
        return (
          <div className="watch-quote">
            <div className="watch-quote-main">
              <span className={hasPrice ? pctClass(q.change_pct) : 'muted'}>{fmtPrice(q.price, securityTypeOf(r))}</span>
              {clock ? <span className="muted small mono" title={formattedTime}>{clock}</span> : null}
            </div>
            {stale ? (
              <div className="watch-quote-meta small">
                <span className="watch-quote-stale">{DATA_STATUS.stale.text}{closeTag || date ? ' ·' : ''}</span>
                {closeTag ? <span data-testid="quote-stale-tag">{closeTag}</span> : date ? <span>{date}</span> : null}
              </div>
            ) : null}
            {pendingClose ? <div className="watch-quote-meta small muted">盘后报价／待日线终值</div> : null}
            {freshCloseDate ? <div className="watch-quote-meta small muted">收盘·{freshCloseDate}</div> : null}
          </div>
        );
      },
    },
    {
      key: 'chg', header: '涨跌%', width: 66, numeric: true, value: (r) => (r.quote?.change_pct != null ? Number(r.quote.change_pct) : null),
      render: (r) => (r.quote?.change_pct != null ? <span className={pctClass(r.quote.change_pct)}>{signed(r.quote.change_pct)}%</span> : <span className="muted">—</span>),
    },
    {
      key: 'amount', header: '成交额', width: 90, numeric: true, value: amountOf,
      render: (r) => {
        const amount = amountOf(r);
        return amount === null ? '—' : `${fmtAmount(amount)}元`;
      },
    },
    {
      key: 'weight', header: '持仓占比', width: 70, numeric: true, value: weightOf,
      tooltip: (r) => (r.holding ? `持仓 ${r.holding.qty} 股 · 可卖 ${r.holding.sellable_qty} · 成本 ${r.holding.cost_price}` : undefined),
      render: (r) => {
        const weight = weightOf(r);
        if (weight === null) return <span className="muted">—</span>;
        return <span className={weight > 20 ? 'warn' : undefined}>{weightFormat.format(weight)}%</span>;
      },
    },
    {
      key: 'pnl', header: '浮盈%', width: 64, numeric: true, value: (r) => (r.holding?.pnl_pct != null ? Number(r.holding.pnl_pct) : null),
      // v0.2.9 #3：无行情的持仓 pnl_pct 为 null，显示“—”并标“估算”
      render: (r) => (r.holding?.pnl_pct == null
        ? <span className="muted">—{r.holding?.estimated ? <span className="small"> 估算</span> : null}</span>
        : <span className={pctClass(r.holding.pnl_pct)}>{signed(r.holding.pnl_pct)}%</span>),
    },
    {
      key: 'actions', header: '各策略候选信号', width: 170, sortable: false,
      render: (r) => r.suggestion && r.suggestion.actions.length ? (
        <div className="badges">{r.suggestion.actions.map((a) => <ActionBadge key={a.strategy_key} action={a.action} strategyName={a.strategy_name} tLeg={a.t_leg} lifecycle={a.lifecycle} />)}</div>
      ) : <span className="muted small">无启用实例</span>,
    },
    { key: 'consensus', header: '共识', width: 56, sortable: false, render: (r) => (r.suggestion ? <ConsensusBadge status={r.suggestion.consensus} /> : <ConsensusBadge status="none" />) },
    { key: 'score', header: '满足度', width: 60, numeric: true, value: (r) => r.suggestion?.top_score ?? null, render: (r) => r.suggestion?.top_score ?? '—' },
    {
      key: 'exec', header: '可执行性', width: 86, sortable: false,
      render: (r) => {
        if (!r.suggestion) return <span className="muted">—</span>;
        const e = tagOf(EXECUTABILITY, r.suggestion.executability_status);
        return (
          <Tooltip title={r.active_reason_count ? `${r.active_reason_count} 项不可执行原因（见右侧卡片的解除条件）` : undefined}>
            <span style={{ color: e.color === 'orange' ? '#f0883e' : e.color === 'green' ? '#3fb950' : '#7d8794' }}>
              {e.text}{r.active_reason_count ? ` ·${r.active_reason_count}` : ''}
            </span>
          </Tooltip>
        );
      },
    },
    {
      key: 'risk', header: '风控', width: 50, sortable: false,
      render: (r) => (r.max_risk_level ? <span style={{ color: tagOf(RISK_LEVEL, r.max_risk_level).color === 'red' ? '#ff7b72' : tagOf(RISK_LEVEL, r.max_risk_level).color === 'orange' ? '#f0b429' : labelOf(RISK_LEVEL, r.max_risk_level) ? '#58a6ff' : '#7d8794' }}>{tagOf(RISK_LEVEL, r.max_risk_level).text}</span> : <span className="muted">—</span>),
    },
    {
      key: 'ds', header: '数据', width: 72, sortable: false,
      render: (r) => {
        const { pendingClose, stale } = quoteDisplayState(r, freshness);
        return pendingClose
          ? <span className="muted small">盘后报价</span>
          : <DataStatusTag status={stale ? 'stale' : r.data_status} asOf={r.data_as_of} />;
      },
    },
  ], [freshness, tradeDate]);

  return (
    <>
      <div className="panel-head">
        <span className="panel-title">自选 / 持仓</span>
        <Segmented size="small" options={SCOPES} value={scope} onChange={(v: string | number) => onScope(v as TerminalScope)} />
        <span className="muted small" style={{ marginLeft: 'auto' }}>{rows.length} 只</span>
      </div>
      <DataGrid<TerminalRow>
        testId="watch-table"
        rows={rows}
        columns={columns}
        rowHeight={36}
        loading={loading}
        getRowId={rowIdOf}
        batchUpdates
        selectedId={selected}
        onRowClick={onSelect}
        onRowDoubleClick={onOpen}
        rowClass={(r) => {
          const { pendingClose, stale, aged } = quoteDisplayState(r, freshness);
          return !pendingClose && (stale || aged || r.data_status === 'unavailable') ? 'row-stale' : undefined;
        }}
        emptyText="暂无自选或持仓"
      />
      <div className="table-foot muted small">单击切换图表与右侧卡片 · 双击进入候选信号卡详情 · 过期行情在现价列标记「已过期」，不可用见数据列</div>
    </>
  );
}
