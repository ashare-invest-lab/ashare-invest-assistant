#!/usr/bin/env bash
# 本机同步 S2 固定入口（P5/P6）：按单据批准清单重启，ingest 紧前做 Q7 复查。只 docker restart，不重建。
# 取代单据内联脚本 s2-restart.sh（原 :19–21 直接枚举 api worker beat 并逐个 docker restart）。
# 范围只经 lib/sync-guard.sh sg_restart_plan：第一次重启前一次性比对，计划含批准外服务 → 返回 9，零重启。
# 参数（单据 env）：
#   SYNC_LIVE SYNC_TARGET SYNC_DIRTY SYNC_MERGED_SHA   运行树、目标 sha、合入文件及其 sha256（S1 的 merged_sha）
#   SYNC_APPROVED  批准清单（空格分隔，字面服务名）   SYNC_PLAN  计划顺序（空格分隔）
#   SYNC_RUNTIME/SYNC_ORDER  日志目录
# 可替换（自检用）：S2_EXEC（重启执行器，默认 sg_exec_docker）、S2_WAIT（健康等待，默认 docker inspect 轮询）、
#   S2_Q7（输出「A|B」，默认只读 psql）、S2_TAG（回滚点 tag 命令，默认 docker tag）、S2_HM（HHMM，默认当前北京时间）
# 退出码：0 完成；1 前置停止；4 执行器失败（已重启项不回滚）；7 Q7 阻断（ingest 未执行）；9 范围偏差（零重启）
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/sync-guard.sh
. "$HERE/lib/sync-guard.sh"
export TZ=Asia/Shanghai
for v in SYNC_LIVE SYNC_TARGET SYNC_DIRTY SYNC_MERGED_SHA SYNC_APPROVED SYNC_PLAN SYNC_RUNTIME SYNC_ORDER; do
  [ -n "${!v:-}" ] || { echo "缺少 $v" >&2; exit 1; }
done
work=$SYNC_RUNTIME/sync-$SYNC_ORDER; mkdir -p "$work" || exit 1
log=$work/s2-$(date +%H%M%S).log
exec > >(tee -a "$log") 2>&1
ts() { echo "[$(date '+%F %T')] $*"; }
die() { ts "停止：$*"; exit 1; }
case $SYNC_PLAN$SYNC_APPROVED in *$'\n'*) echo "停止：计划或批准清单含换行（只认单行），零重启" >&2; exit 9 ;; esac
read -r -a plan <<< "$SYNC_PLAN"

# 1) 范围：第一次重启之前一次性比对（无副作用执行器）
SG_EXEC=: sg_restart_plan "$SYNC_APPROVED" -- "${plan[@]}"; rc=$?
[ $rc = 0 ] || { ts "停止：范围偏差或空计划 rc=$rc，零重启"; exit 9; }

# 2) 前置
hm=${S2_HM:-$(date +%H%M)}
for w in 0329-0346 1709-1746 1759-1816 1854-1906; do
  [[ $hm > ${w%-*} && $hm < ${w#*-} ]] && die "避让窗口 $w"
done
cd "$SYNC_LIVE" || die "无法进入运行树"
[ "$(git rev-parse HEAD)" = "$SYNC_TARGET" ] || die "HEAD 非 TARGET"
[ "$(sha256sum -- "$SYNC_DIRTY" | cut -c1-64)" = "$SYNC_MERGED_SHA" ] || die "合入 sha 变"
tagcmd() { if [ -n "${S2_TAG:-}" ]; then $S2_TAG "$@"; else docker tag "$@"; fi; }
tagcmd aia-backend:aia-local "aia-backend:aia-local-bak-pre-$SYNC_ORDER" || die "回滚点 tag 失败"
ts "回滚点 tag aia-backend:aia-local-bak-pre-$SYNC_ORDER"

q7_psql() {
  docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on' aia-local-postgres-1 \
    sh -c 'psql -X -At -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
SELECT count(*) FILTER (WHERE o.status IN ('pending','running')) || '|' || count(*) FILTER (WHERE o.status IN ('done','failed') AND o.error_code = 'daily_bars_resume_pending') FROM app.daily_bars_outbox o JOIN app.pipeline_runs p ON p.id = o.pipeline_run_id WHERE o.kind = 'mairui_daily_bars' AND p.stats ? 'recovery';
SQL
}
wait_docker() { local c="aia-local-$1-1" s; for _ in $(seq 1 40); do s=$(docker inspect -f '{{.State.Status}}/{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$c"); [ "$s" = running/healthy ] && return 0; sleep 5; done; return 1; }
q7_block=0
step() {  # sg_restart_plan 的执行器：ingest 紧前 Q7 复查；B≥1 或读失败 → 不执行 ingest
  local s=$1 q rc qf ok7
  if [ "$s" = ingest ]; then
    qf=$(mktemp) || { q7_block=1; return 1; }
    ${S2_Q7:-q7_psql} > "$qf"; rc=$?
    q=
    if [ "$(wc -c < "$qf")" -le 64 ] 2>/dev/null; then IFS= read -r q < "$qf" || [ -n "$q" ] || q=; fi
    # 原始字节必须恰为「A|0」或「A|0\n」：NUL、多行、尾部空行、其它字符都不放行
    if [ $rc = 0 ] && [[ $q =~ ^[0-9]+\|0$ ]] && { cmp -s "$qf" <(printf '%s\n' "$q") || cmp -s "$qf" <(printf '%s' "$q"); }; then ok7=1; else ok7=0; fi
    rm -f "$qf"
    ts "Q7 复核（ingest 紧前）A|B=$q rc=$rc 原样=$ok7"
    if [ $ok7 != 1 ]; then q7_block=1; ts "Q7 B≥1、读取失败或输出异常，不重启 ingest"; return 1; fi
  fi
  ts "restart $s"
  "${S2_EXEC:-sg_exec_docker}" "$s" || { ts "restart $s 失败"; return 1; }
  "${S2_WAIT:-wait_docker}" "$s" || { ts "$s 未转 healthy"; return 1; }
  ts "$s healthy"
}
# 3) 执行：同一守卫按计划顺序调用 step
SG_EXEC=step sg_restart_plan "$SYNC_APPROVED" -- "${plan[@]}"; rc=$?
case $rc in
  0) ts "P5/P6 完成" ; exit 0 ;;
  4) [ $q7_block = 1 ] && { ts "停止：Q7 阻断"; exit 7; }; ts "停止：执行器失败"; exit 4 ;;
  *) ts "停止：rc=$rc"; exit "$rc" ;;
esac
