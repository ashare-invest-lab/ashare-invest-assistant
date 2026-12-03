import { useState } from 'react';
import { Button } from 'antd';
import { ak, useTrades } from '../../api/accountQueries';
import type { BrokerAccount, Trade } from '../../api/accountTypes';
import { usePlan } from '../../api/planAlertQueries';
import { useMe } from '../../api/queries';
import { TRADE_SIDE } from '../../i18n/importLabels';
import { useCursorPages } from '../../lib/cursorPaging';

export type TradePick = { id: string; scope?: string; text?: string };
type Subject = { plan_id: string | null; security_code: string | null; period_start: string; period_end: string };
const describe = (t: Trade) =>
  `${t.trade_date} ${t.trade_time ?? ''} · ${t.security_code} · ${TRADE_SIDE[t.side].text} ${t.qty} 股 × ${t.price} 元 · 费用 ${t.fee_total == null ? '未知' : t.fee_total + ' 元'} · 编号末段 ${t.id.slice(-8)}`;

// Only new picks require a fresh matching query. A version's saved references
// must survive pagination, empty results and failures until explicitly removed.
export function useReviewTrades(subject: Subject | null, picks: TradePick[], update: (picks: TradePick[]) => void, saving: boolean) {
  const me = useMe();
  const owner = me.isSuccess ? me.data.id : undefined;
  const [chosen, setChosen] = useState('');
  const from = subject?.period_start ?? '';
  const to = subject?.period_end ?? '';
  const planId = subject?.plan_id?.trim() ?? '';
  const typed = subject?.security_code?.trim().toUpperCase();
  const lookup = !!owner && /^[a-f0-9-]{36}$/i.test(planId);
  const plan = usePlan(lookup ? planId : '', owner);
  const selectedPlan = lookup && plan.isSuccess && plan.data.id === planId ? plan.data : undefined;
  const code = typed || selectedPlan?.security_code || '';
  const mismatch = selectedPlan && code !== selectedPlan.security_code;
  const ready = !!owner && (!planId || !!selectedPlan) && !mismatch
    && /^[0-9]{6}\.(SH|SZ|BJ)$/.test(code) && !!from && !!to && from <= to;
  const accounts = useCursorPages<BrokerAccount>({
    queryKey: [...ak.accounts, 'review', owner], path: '/accounts', enabled: ready, idOf: (a) => a.id,
  });
  const available = accounts.items.filter((a) => !selectedPlan?.account_id || a.id === selectedPlan.account_id);
  const account = ready && accounts.isSuccess ? available.find((a) => a.id === chosen) : undefined;
  const trades = useTrades(account?.id, { security_code: code, from, to, include_voided: false }, owner);
  const scope = JSON.stringify([owner, planId, code, from, to, chosen]);
  const rows = new Map((account && trades.isSuccess ? trades.items : []).filter((t) =>
    t.account_id === chosen && t.security_code === code && from <= t.trade_date && t.trade_date <= to
    && t.voided === false && (t.side === 'buy' || t.side === 'sell'),
  ).map((t) => [t.id, t]));
  const ids = [...new Set(picks.map((p) => p.id))];
  const verified = (p: TradePick) => {
    const t = rows.get(p.id);
    return !p.scope || (p.scope === scope && !!t && p.text === account?.alias + ' · ' + describe(t));
  };
  const stale = picks.some((p) => !verified(p));
  const checking = trades.isFetching || accounts.isFetching || (lookup && plan.isFetching);
  const blocked = !owner || stale || (checking && picks.some((p) => !!p.scope)) || ids.length > 100;
  const remove = (id: string) => update(picks.filter((p) => p.id !== id));

  const field = <fieldset disabled={saving} style={{ minWidth: 0, margin: 0, padding: 10, overflowWrap: 'anywhere' }}>
    <legend>关联已有成交（可选）</legend>
    <div className="muted small">可以只写笔记。选择成交不会下单，实际计入情况以本版证据为准。</div>
    {!owner && <div role="alert">尚未确认登录身份，请刷新后重试。</div>}
    {picks.some((p) => !p.scope) && <div className="small">切换账户只筛选可添加的成交。原版引用保留，移除后只影响新版本。</div>}
    {planId && <div className="small">只选已关联此计划的成交。保存时会核对计划归属。</div>}
    {lookup && plan.isError && <div role="alert">计划加载失败 <Button onClick={() => void plan.refetch()}>重试</Button></div>}
    {mismatch && <div role="alert">证券与计划不一致，请核对。</div>}
    <div aria-live="polite">已选 {ids.length} 笔，最多 100 笔</div>
    {ids.length > 0 && <ul aria-label="已选成交" style={{ paddingLeft: 18, maxHeight: 180, overflowY: 'auto' }}>
      {picks.map((p) => {
        const row = rows.get(p.id);
        return <li key={p.id} style={{ marginBottom: 6 }}>
          {p.text ?? (row ? `原版 · ${account?.alias} · ${describe(row)}` : `原版引用 · ${p.id}`)}
          {!verified(p) && '（待核对）'}{' '}
          <Button size="small" disabled={saving} aria-label={`移除成交 ${p.id}`} onClick={() => remove(p.id)}>移除</Button>
        </li>;
      })}
    </ul>}
    {stale && <div className="small gap-note" role="alert">新选成交与当前账户、复盘范围或查询结果不符。请恢复原条件并重新加载，或移除待核对项后保存。</div>}
    {!ready ? <div className="muted small">{lookup && plan.isFetching ? '正在读取计划证券…' : '请填写证券代码或有效计划，以及起止日期，再选择成交。'}</div> : <>
      <label>成交账户{' '}
        <select value={account?.id ?? ''} onChange={(e) => setChosen(e.target.value)} style={{ maxWidth: '100%', minHeight: 36 }}>
          <option value="">请选择账户</option>
          {available.map((a) => <option key={a.id} value={a.id}>{a.alias}{a.broker_name && ' · ' + a.broker_name}</option>)}
        </select>
      </label>
      {accounts.isError ? <div role="alert">账户加载失败 <Button onClick={() => void accounts.refetch()}>重试</Button></div>
        : accounts.isPending ? <div>正在加载账户…</div> : !available.length && <div>已加载的账户中暂无可选项，可直接保存笔记。</div>}
      {accounts.hasNextPage && <Button loading={accounts.isFetching} onClick={() => void accounts.fetchNextPage()}>加载更多账户</Button>}
      {account && <>
        <div className="muted small">{code} · {from} ～ {to}</div>
        {trades.isError ? <div role="alert">成交加载失败，已选项保留。<Button onClick={() => void trades.refetch()}>重试</Button></div>
          : trades.isPending ? <div>正在加载成交…</div> : <>
            {!rows.size && <div>已加载的记录里没有可选成交。</div>}
            <div style={{ maxHeight: 240, overflowY: 'auto' }}>
              {[...rows.values()].map((t) => {
                const checked = ids.includes(t.id);
                const text = describe(t);
                return <label key={t.id} style={{ display: 'flex', alignItems: 'center', gap: 8, minHeight: 44 }}>
                  <input type="checkbox" style={{ width: 'auto' }} checked={checked}
                    disabled={checking || (!checked && (stale || ids.length >= 100))}
                    onChange={() => checked ? remove(t.id) : update([...picks, { id: t.id, scope, text: account.alias + ' · ' + text }])} />
                  {text}
                </label>;
              })}
            </div>
            {trades.hasNextPage && <Button loading={trades.isFetching} onClick={() => void trades.fetchNextPage()}>加载更多成交</Button>}
          </>}
      </>}
    </>}
  </fieldset>;
  return { field, blocked, ids, owner, reset: () => setChosen('') };
}
