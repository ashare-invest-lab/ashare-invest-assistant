#!/bin/bash
# 滚动执行器：bash roll.sh "TAG:YYYY-MM-DD" ...  先等在跑批结束并复核，再逐批 dry→apply；任一停条件即停并写 STATE。
. /tmp/b1/common.sh
ST=$LOGD/roll-state.txt; exec > >(tee -a $LOGD/roll.log) 2>&1
ts() { echo "[$(date '+%F %T')] $*"; }
say() { echo "$(date '+%F %T') $*" >> $ST; ts "$*"; }
running() { echo "select count(*) from app.daily_bars_outbox o where o.kind='mairui_daily_bars' and o.status in ('pending','running');" | RO; }
. /tmp/b1/mon.sh
review() {  # TAG DAY N → 0 通过
  local tag=$1 day=$2 n=$3 r
  r=$(RO <<SQL
select o.status, coalesce(o.error_code,'-'), coalesce(r.stats->>'settled','0'), coalesce(r.stats->>'reserved','0'), coalesce(r.stats->>'inserted','0'), coalesce(r.stats->>'missing','0'), coalesce(r.stats->>'suspended','0'), coalesce(jsonb_array_length(r.stats->'issues'),0),
 to_char(o.attempted_at at time zone 'Asia/Shanghai','HH24:MI:SS'), to_char(o.finished_at at time zone 'Asia/Shanghai','HH24:MI:SS'),
 round((r.stats->>'settled')::numeric/nullif(extract(epoch from (o.finished_at-o.attempted_at))/60,0),1),
 (select count(*) from market.daily_bars b where b.source='mairui' and b.trade_date='$day' and b.fetched_at >= o.attempted_at and b.fetched_at <= o.finished_at),
 (select count(*) from market.daily_bars b where b.source='mairui' and b.trade_date<>'$day' and b.fetched_at >= o.attempted_at and b.fetched_at <= o.finished_at)
from app.daily_bars_outbox o join app.pipeline_runs r on r.id=o.pipeline_run_id where r.stats->'call_cap'->>'tag'='$tag';
SQL
)
  say "REVIEW $tag $day n=$n | status|err|settled|reserved|inserted|missing|susp|issues|start|end|rate|rows_day|rows_other = $r"
  IFS='|' read -r s e st rs ins mi su iss t0 t1 rate rd ro <<< "$r"
  [ "$s" = done ] && [ "$e" = - ] || { say "STOP review: 状态 $s/$e"; return 1; }
  [ "$iss" = 0 ] || { say "STOP review: issues=$iss"; return 1; }
  [ "$ro" = 0 ] || { say "STOP review: 其它日期行 $ro"; return 1; }
  [ "$st" = "$rs" ] && [ $((ins+su)) = "$st" ] && [ "$mi" = 0 ] && [ "$st" -le "$n" ] || { say "STOP review: 需 settled==reserved==inserted(+suspended)、missing=0（错误率/截断）"; return 1; }
  [ "$rd" -ge "$ins" ] || { say "STOP review: 行数<新增"; return 1; }
  return 0
}
prev=$(cat $LOGD/roll-prev.txt 2>/dev/null)
[ -n "$prev" ] || prev="FM1201-B2:2026-12-01"
say "ROLL start queue: $*"
for item in "$@"; do
  tag=${item%%:*}; day=${item##*:}; n=500
  grep -q "ENQUEUED $tag " $ST 2>/dev/null && { prev="$tag:$day"; continue; }
  # 等在跑批结束
  wait_idle || exit 11
  # 复核上一批
  if [ -n "$prev" ]; then review ${prev%%:*} ${prev##*:} 500 || exit 3; fi
  [ -n "$prev" ] && { hb_after_batch || exit 14; }
  pre_idle_checks || exit 15
  guard_start; g=$?; [ $g = 0 ] || { say "STOP 时间守卫 rc=$g（17:00-17:45 锁窗/22:45 后/跨日）"; exit 4; }
  bash /tmp/b1/batch.sh $tag $day $n dry > /tmp/b1/roll-dry.out 2>&1 || { say "STOP dry-run 失败 $tag：$(tail -2 /tmp/b1/roll-dry.out | tr '\n' ' ')"; exit 5; }
  grep -q 'outside_listed_pool=0' /tmp/b1/roll-dry.out && grep -q "capped_calls=$n" /tmp/b1/roll-dry.out || { say "STOP dry-run 校验不符 $tag"; exit 5; }
  bash /tmp/b1/batch.sh $tag $day $n apply > /tmp/b1/roll-apply.out 2>&1 || { say "STOP apply 失败 $tag：$(tail -2 /tmp/b1/roll-apply.out | tr '\n' ' ')"; exit 6; }
  say "ENQUEUED $tag $day $n at $(date '+%F %T') (北京)"
  prev="$tag:$day"; echo "$prev" > $LOGD/roll-prev.txt
  # 入队到消费者接手有延迟：等该 tag 的批可见（最多 150s），否则告警停，不盲目重发
  for i in $(seq 1 30); do [ "$(running)" -ge 1 ] && break; sleep 5; done
  [ "$(running)" -ge 1 ] || { alert "入队后 150s 无在途批 $tag"; exit 17; }
done
wait_idle || exit 11
review ${prev%%:*} ${prev##*:} 500 && say "ROLL done 队列跑完" || exit 3
