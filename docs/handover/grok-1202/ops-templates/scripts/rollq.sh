#!/bin/bash
# rollq.sh —— 滚动执行器 v2（t1175）：bash rollq.sh [显式首批 TAG:YYYY-MM-DD ...]
# 显式首批用完后按轮转自动选批：交易日（11-13…12-01，来自 market.trading_calendar）降序循环，接着上一批的目标日往前一天；
#   某日沪深缺口=0 则跳过；tag=FM<MMDD>-B<该日已用tag数+1>；≤500；沪深交替、去重由 batch-list.sql 保证；北交所排除；11-13 之前不发（可恢复队列）。
# 守卫：t1172（mon.sh guard_start）；遇禁区则等到该禁区止点后继续；22:45 后/将跨日 → 退出（次日由编排者续派）。
# 单进程：flock；同一时刻只有一个在途批（入队前 wait_idle）。
# 监控 7 项见 mon.sh；告警即停（不盲目重跑）。批末自动写 ledger（PC 侧文件，见 LEDGER）。
. /tmp/b1/common.sh
ST=$LOGD/roll-state.txt
LEDGER=${TEAM_REPORTS:?请设置 TEAM_REPORTS}/G-OPS-MAIRUI-FULLMKT-1201-work/ledger.md; mkdir -p "$(dirname $LEDGER)"
LEDGER_MIRROR=$OBS/ledger-auto.md
LOW=2026-11-13; HIGH=2026-12-01
ts() { echo "[$(date '+%F %T')] $*"; }
say() { echo "$(date '+%F %T') $*" >> $ST; ts "$*"; }
ledger_add() { printf '%s\n' "$*" | tee -a "$LEDGER" >> "$LEDGER_MIRROR"; }
running() { echo "select count(*) from app.daily_bars_outbox o where o.kind='mairui_daily_bars' and o.status in ('pending','running');" | RO; }
. /tmp/b1/mon.sh
# 同一 tag 可能有多行（网络错误后系统自动续跑，新增一行 outbox/run）：按 tag 汇总；最后一行必须 done，前面各行只允许 failed 且错误码为 network/daily_bars_resume_pending
tag_rows() { RO <<SQL
select o.status, coalesce(o.error_code,'-') from app.daily_bars_outbox o join app.pipeline_runs r on r.id=o.pipeline_run_id where r.stats->'call_cap'->>'tag'='$1' order by o.created_at desc limit 1;
SQL
}
# 批末若最后一行是可续跑的失败（network/resume_pending），系统会在约 60s 后自动续跑：最多等 5 分钟让续跑行出现，再回到 wait_idle；最多续 3 次
await_resume() {  # TAG → 0 无需再等/已续完；非0 停
  local tag=$1 k i st e
  for k in 1 2 3 4; do
    IFS='|' read -r st e <<< "$(tag_rows $tag)"
    case "$st/$e" in
      failed/network|failed/daily_bars_resume_pending)
        [ $k -le 3 ] || { say "STOP 续跑已 3 次仍失败 $tag"; return 1; }
        say "$tag 最后一行 failed/$e，等系统自动续跑（≤300s）"
        for i in $(seq 1 30); do [ "$(running)" -ge 1 ] && break; pause 10; done
        [ "$(running)" -ge 1 ] || { say "STOP $tag 失败后 300s 未见自动续跑"; return 1; }
        wait_idle || return $? ;;
      *) return 0 ;;
    esac
  done
  return 0
}
review() {  # TAG DAY N → 0 通过；设置 R_* 供 ledger
  local tag=$1 day=$2 n=$3 r
  r=$(RO <<SQL
with x as (select o.status, o.error_code, o.created_at, o.attempted_at, o.finished_at, r.stats from app.daily_bars_outbox o join app.pipeline_runs r on r.id=o.pipeline_run_id where r.stats->'call_cap'->>'tag'='$tag'),
 l as (select * from x order by created_at desc limit 1),
 a as (select count(*) nrows, count(*) filter (where status='failed' and error_code in ('network','daily_bars_resume_pending')) okfail, count(*) filter (where status<>'done') notdone,
   sum(coalesce((stats->>'settled')::int,0)) st, sum(coalesce((stats->>'reserved')::int,0)) rs, sum(coalesce((stats->>'inserted')::int,0)) ins, sum(coalesce((stats->>'missing')::int,0)) mi, sum(coalesce((stats->>'suspended')::int,0)) su,
   min(attempted_at) t0, max(finished_at) t1 from x)
select l.status, coalesce(l.error_code,'-'), a.st, a.rs, a.ins, a.mi, a.su, coalesce(jsonb_array_length(l.stats->'issues'),0),
 to_char(a.t0 at time zone 'Asia/Shanghai','HH24:MI:SS'), to_char(a.t1 at time zone 'Asia/Shanghai','HH24:MI:SS'),
 round(a.st::numeric/nullif(extract(epoch from (a.t1-a.t0))/60,0),1),
 (select count(*) from market.daily_bars b where b.source='mairui' and b.trade_date='$day' and b.fetched_at >= a.t0 and b.fetched_at <= a.t1),
 (select count(*) from market.daily_bars b where b.source='mairui' and b.trade_date<>'$day' and b.fetched_at >= a.t0 and b.fetched_at <= a.t1),
 a.nrows, a.okfail
from l, a;
SQL
)
  say "REVIEW $tag $day n=$n | status|err|settled|reserved|inserted|missing|susp|issues(last)|start|end|rate|rows_day|rows_other|rows|auto_resumed_fails = $r"
  IFS='|' read -r s e st rs ins mi su iss t0 t1 rate rd ro nr okf <<< "$r"
  R_ST=$st R_RS=$rs R_INS=$ins R_MI=$mi R_SU=$su R_T0=$t0 R_T1=$t1 R_RATE=$rate R_NR=$nr R_OKF=$okf
  [ "$s" = done ] && [ "$e" = - ] || { say "STOP review: 最后一行状态 $s/$e"; return 1; }
  [ $((nr-1)) = "$okf" ] || { say "STOP review: 前序行含非 network/resume_pending 的失败"; return 1; }
  [ "$iss" = 0 ] || { say "STOP review: 最后一行 issues=$iss"; return 1; }
  [ "$ro" = 0 ] || { say "STOP review: 其它日期行 $ro"; return 1; }
  [ "$st" = "$rs" ] && [ $((ins+su)) = "$st" ] && [ "$mi" = 0 ] && [ "$st" -le "$n" ] || { say "STOP review: 需 settled==reserved、inserted+suspended==settled、missing=0（错误率/截断）"; return 1; }
  [ "$rd" -ge "$ins" ] || { say "STOP review: 行数<新增"; return 1; }
  return 0
}
# 各交易日沪深缺口（无 mairui 不复权行）：输出 "MMDD|SH缺|SZ缺"
all_gaps() { RO <<SQL
with days as (select date d from market.trading_calendar where is_open and date between date '$LOW' and date '$HIGH'),
elig as (select d.d, s.code, s.exchange from days d join market.securities s on s.type='stock' and s.exchange in ('SH','SZ') and (s.list_date is null or s.list_date<=d.d) and (s.delist_date is null or s.delist_date>d.d)
  left join market.security_listing_status_history h on h.code=s.code and h.valid_from<=d.d and (h.valid_until is null or h.valid_until>d.d)
  where coalesce(h.listing_status,s.listing_status)='listed' group by d.d, s.code, s.exchange)
select to_char(d,'MMDD'), count(*) filter (where exchange='SH' and not exists (select 1 from market.daily_bars b where b.code=e.code and b.trade_date=e.d and b.adj_type='none' and b.source='mairui')),
 count(*) filter (where exchange='SZ' and not exists (select 1 from market.daily_bars b where b.code=e.code and b.trade_date=e.d and b.adj_type='none' and b.source='mairui'))
from elig e group by d order by d desc;
SQL
}
days_desc() { echo "select date::text from market.trading_calendar where is_open and date between date '$LOW' and date '$HIGH' order by date desc;" | RO; }
# 目标日沪/深 收盘/停牌/缺口（历史读）
cov_day() { RO <<SQL
with elig as (
  select s.code, s.exchange from market.securities s
  left join market.security_listing_status_history h on h.code=s.code and h.valid_from <= date '$1' and (h.valid_until is null or h.valid_until > date '$1')
  where s.type='stock' and s.exchange in ('SH','SZ') and (s.list_date is null or s.list_date <= date '$1')
    and (s.delist_date is null or s.delist_date > date '$1') and coalesce(h.listing_status, s.listing_status)='listed'
  group by s.code, s.exchange
), j as (select e.exchange, bool_or(b.source='mairui' and b.is_suspended is false and b.close is not null and b.pre_close is not null) ok, bool_or(b.source='mairui' and b.is_suspended is true) susp
  from elig e left join market.daily_bars b on b.code=e.code and b.trade_date=date '$1' and b.adj_type='none' group by e.code, e.exchange)
select exchange||' '||count(*) filter (where ok)||'/'||count(*) filter (where not coalesce(ok,false) and coalesce(susp,false))||'/'||count(*) filter (where not coalesce(ok,false) and not coalesce(susp,false)) from j group by exchange order by exchange;
SQL
}
ledger_done() {  # TAG DAY
  local cv gp
  cv=$(cov_day $2 | paste -sd' ' -); gp=$(all_gaps | awk -F'|' '{printf "%s:沪%s/深%s ", $1,$2,$3}')
  ledger_add "批末｜$1｜目标日 $2｜实发 $R_ST｜入库 $R_INS｜停牌 $R_SU｜settled==reserved 校验 OK（$R_ST==$R_RS）｜missing $R_MI｜含自动续跑 ${R_OKF:-0} 次（网络错误后系统自动续跑）｜$R_T0–$R_T1 北京｜$R_RATE 次/分｜目标日 沪深 收盘/停牌/缺口 $cv｜各日剩余缺口(沪/深) $gp｜北交所排除（无回补路由）"
}
pick_next() {  # 由 prev 的目标日往前一天循环；设 TAG DAY N；无缺口返回 1
  local last=${prev##*:} G days i start k cand g used mm
  G=$(all_gaps); mapfile -t days < <(days_desc); [ ${#days[@]} -gt 0 ] || return 1
  start=0; for i in "${!days[@]}"; do [ "${days[$i]}" = "$last" ] && start=$((i+1)); done
  for ((k=0;k<${#days[@]};k++)); do
    cand=${days[$(((start+k)%${#days[@]}))]}; mm=${cand:5:2}${cand:8:2}
    g=$(echo "$G" | awk -F'|' -v m=$mm '$1==m{print $2+$3}'); [ "${g:-0}" -ge 1 ] && break; g=0
  done
  [ "${g:-0}" -ge 1 ] || return 1
  used=$(echo "select count(*) from app.pipeline_runs where stats->'call_cap'->>'tag' like 'FM${mm}-B%';" | RO)
  TAG=FM${mm}-B$((used+1)); DAY=$cand; N=$(( g>500 ? 500 : g )); return 0
}
sleep_until_slot() {  # 在禁区等待，每 ≤300s 做一次空档健康检查（心跳）
  local w rem; w=$(next_slot_wait_min); rem=$(( (w+1)*60 ))
  say "守卫：当前不可启（禁区/余量不足），等 $((w+1)) 分后重试"
  while [ $rem -gt 0 ]; do pre_idle_checks || return 15; s=$(( rem>300?300:rem )); sleep $s 9>&-; rem=$((rem-s)); done
}
[ -n "$ROLLQ_LIB" ] && return 0   # 测试时 source 只加载函数
exec > >(tee -a $LOGD/roll.log) 2>&1
exec 9>$LOGD/roll.lock; flock -n 9 || { echo "已有滚动进程持锁，退出"; exit 20; }
prev=$(cat $LOGD/roll-prev.txt 2>/dev/null); [ -n "$prev" ] || prev="FM1127-B1:2026-11-27"
reviewed=""; EXPL=("$@")
say "ROLLQ start prev=$prev explicit: ${EXPL[*]:-无}"
while :; do
  wait_idle || exit 11
  if [ -n "$prev" ] && [ "$reviewed" != "$prev" ]; then
    await_resume ${prev%%:*} || exit 3
    review ${prev%%:*} ${prev##*:} 500 || { ledger_add "STOP｜${prev%%:*}｜复核未过，见 roll-state.txt"; exit 3; }
    ledger_done ${prev%%:*} ${prev##*:}; reviewed=$prev
    hb_after_batch || exit 14
  fi
  pre_idle_checks || exit 15
  guard_start; g=$?
  if [ $g = 1 ]; then sleep_until_slot || exit $?; continue; fi
  [ $g = 2 ] && { say "STOP 时间守卫：22:45 后或将跨北京日，不再启新批（次日由编排者续派）"; ledger_add "停点｜$(date '+%F %T') 北京｜守卫：22:45 后/将跨日，滚动进程退出，待次日续派"; exit 4; }
  # 选批：显式首批优先
  TAG=""; while [ ${#EXPL[@]} -gt 0 ]; do it=${EXPL[0]}; EXPL=("${EXPL[@]:1}"); t=${it%%:*}
    grep -q "ENQUEUED $t " $ST 2>/dev/null && continue; TAG=$t; DAY=${it##*:}; N=500; break; done
  if [ -z "$TAG" ]; then pick_next || { say "ROLLQ done：各日沪深缺口均为 0"; ledger_add "完成｜$(date '+%F %T') 北京｜11-13…12-01 沪深缺口全部为 0"; exit 0; }; fi
  bash /tmp/b1/batch.sh $TAG $DAY $N dry > /tmp/b1/roll-dry.out 2>&1 || { say "STOP dry-run 失败 $TAG：$(tail -2 /tmp/b1/roll-dry.out | tr '\n' ' ')"; exit 5; }
  grep -q 'outside_listed_pool=0' /tmp/b1/roll-dry.out && grep -q "capped_calls=$N" /tmp/b1/roll-dry.out || { say "STOP dry-run 校验不符 $TAG"; exit 5; }
  bash /tmp/b1/batch.sh $TAG $DAY $N apply > /tmp/b1/roll-apply.out 2>&1 || { say "STOP apply 失败 $TAG：$(tail -2 /tmp/b1/roll-apply.out | tr '\n' ' ')"; exit 6; }
  say "ENQUEUED $TAG $DAY $N at $(date '+%F %T') (北京)"
  prev="$TAG:$DAY"; echo "$prev" > $LOGD/roll-prev.txt
  li=$(grep "LIST $TAG " $LOGD/list-info.txt 2>/dev/null | tail -1 | sed 's/^LIST [^ ]* [^ ]* //')
  ledger_add "当前批｜$TAG｜入队 $(date '+%F %T') 北京｜目标日 $DAY｜$N 只（清单 $li）｜沪深交替｜t1172 守卫通过"
  wait_visible $TAG || exit 17
done
