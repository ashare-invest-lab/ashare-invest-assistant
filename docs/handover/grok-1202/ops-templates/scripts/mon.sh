# 监控与守卫库（t1172/t1175）：被 roll.sh / rollq.sh / s615.sh source；依赖 common.sh 的 RO/LOGD
# 7 项告警（返回码）：11 进程退出｜12 reserved 超 180s 不涨｜13 批在途进入禁区｜14 批末 2 分钟无心跳｜15 空档无心跳｜16 17:50 后无例行日线批｜17 入队后 150s 无在途批
# 验证状态：见 tests/mon-selftest.sh，对应 11–17 逐项用伪造输入触发；通过项在 reports/FM1127-B1-health-t1170.md「## t1175 接续」登记
# 可注入点（测试时覆盖这些函数，不碰真实批/服务/DB）：epoch pause nowmin dow proc_running alive_age running_n reserved_now RO
alert() { echo "$(date '+%F %T') ALERT $*" | tee -a $LOGD/ALERT.txt >> $LOGD/roll-state.txt; echo "[$(date '+%F %T')] ALERT $*"; }
epoch() { date +%s; }
pause() { sleep "$1" 9>&-; }
dow() { date +%u; }
nowmin() { echo $((10#$(date +%H)*60+10#$(date +%M))); }
proc_running() { [ "$(docker inspect -f '{{.State.Running}}' aia-local-ingest-1 2>/dev/null)" = true ]; }
# 单批实测耗时（近 3 个已完成封顶批的最大值，分钟，向上取整）；无数据用 32
batch_dur() {
  local d; d=$(RO <<'SQL'
select coalesce(ceil(max(m)),32) from (select extract(epoch from (o.finished_at-o.attempted_at))/60 m from app.daily_bars_outbox o join app.pipeline_runs r on r.id=o.pipeline_run_id where r.stats ? 'call_cap' and o.status='done' and o.finished_at is not null and (r.stats->>'reserved')::int >= 100 order by o.finished_at desc limit 3) t;
SQL
); echo "${d:-32}"; }
# 禁区（北京分钟）：09:25-11:35、12:55-15:05、17:00-17:50
FORBID="565-695 775-905 1020-1070"
# 启动守卫：[now, now+DUR+10] 不得与禁区相交；22:45 后不启；不跨北京日。返回 0 可启；1 禁区；2 太晚/跨日
guard_start() {
  local now end w a z dur; now=$(nowmin); dur=$(batch_dur); end=$((now+dur+10))
  [ $now -ge 1365 ] && return 2
  [ $end -ge 1435 ] && return 2
  for w in $FORBID; do a=${w%-*}; z=${w#*-}; [ $now -lt $z ] && [ $end -gt $a ] && return 1; done
  return 0
}
# 禁区等待：到本次阻挡的禁区结束（z）还需的分钟数；禁区含起不含止，z 时刻即可启动（roller 另加 1 分钟缓冲）
next_slot_wait_min() {
  local now end w a z dur; now=$(nowmin); dur=$(batch_dur); end=$((now+dur+10))
  for w in $FORBID; do a=${w%-*}; z=${w#*-}; [ $now -lt $z ] && [ $end -gt $a ] && { echo $((z-now)); return; }; done
  echo 0
}
hm() { printf '%02d:%02d' $(($1/60)) $(($1%60)); }
# 今天各空档最晚启动时刻（北京）
latest_starts() {
  local dur; dur=$(batch_dur); local m=$((dur+10))
  echo "单批实测耗时(近3批最大)=${dur}分 + 余量10 = ${m}分"
  echo "空档 00:00–09:25：最晚启动 $(hm $((565-m)))"
  echo "空档 11:35–12:55：最早 11:35，最晚启动 $(hm $((775-m)))"
  echo "空档 15:05–17:00：最早 15:05，最晚启动 $(hm $((1020-m)))"
  echo "空档 17:50–次日：最早 17:50，最晚启动 22:45（且不跨北京日：$(hm $((1435-m))) 之前）→ 取 22:45"
}
reserved_now() { echo "select coalesce(max((r.stats->>'reserved')::int),0) from app.daily_bars_outbox o join app.pipeline_runs r on r.id=o.pipeline_run_id where o.kind='mairui_daily_bars' and o.status in ('pending','running');" | RO; }
running_n() { echo "select count(*) from app.daily_bars_outbox o where o.kind='mairui_daily_bars' and o.status in ('pending','running');" | RO; }
alive_age() { docker exec aia-local-ingest-1 sh -c 'echo $(( $(date +%s) - $(stat -c %Y /tmp/aia-ingest.alive) ))' 2>/dev/null; }
# 等批结束并监控：只容忍「有进展长批」（reserved 在涨）期间的无心跳/unhealthy；其它情形告警并停（返回非 0）
wait_idle() {
  local last=-1 lastt; lastt=$(epoch); local r t n w a z
  while :; do
    n=$(running_n); [ "$n" = 0 ] && break
    proc_running || { alert "ingest 进程已退出（批在途）"; return 11; }
    r=$(reserved_now); t=$(epoch)
    if [ "$r" != "$last" ]; then last=$r; lastt=$t; elif [ $((t-lastt)) -gt 180 ]; then alert "reserved 超 3 分钟不涨（卡在 $r）"; return 12; fi
    n=$(nowmin); for w in $FORBID; do a=${w%-*}; z=${w#*-}; [ $n -ge $a ] && [ $n -lt $z ] && { alert "批在途时进入禁区 $w（实时/例行将被挡）"; return 13; }; done
    pause 20
  done
  return 0
}
# 批末 2 分钟内心跳必须恢复（存活文件 ≤45s）
hb_after_batch() {
  local i a
  for i in $(seq 1 12); do a=$(alive_age); [ -n "$a" ] && [ "$a" -le 45 ] && { echo "[$(date '+%F %T')] 心跳恢复 alive_age=${a}s"; return 0; }; pause 10; done
  alert "批末 2 分钟后仍无心跳（alive_age=${a:-?}s）"; return 14
}
# 空档前置：不在批时 ingest 必须健康；17:50 后须已有今天的例行日线
pre_idle_checks() {
  local a; a=$(alive_age); [ -n "$a" ] && [ "$a" -le 45 ] || { alert "空档 ingest 无心跳 alive_age=${a:-?}s"; return 15; }
  if [ $(nowmin) -ge 1070 ] && [ "$(dow)" -le 5 ]; then
    local c; c=$(echo "select count(*) from app.daily_bars_outbox where batch_kind='daily' and (created_at at time zone 'Asia/Shanghai')::date=(now() at time zone 'Asia/Shanghai')::date;" | RO)
    [ "$c" -ge 1 ] || { alert "今天 17:50 后仍无例行日线批（例行错过计划？）"; return 16; }
  fi
  return 0
}
# 入队后消费者接手有延迟：等该批可见（最多 150s），否则告警停，不盲目重发
wait_visible() {
  local i; for i in $(seq 1 30); do [ "$(running_n)" -ge 1 ] && return 0; pause 5; done
  alert "入队后 150s 无在途批 $1"; return 17
}
