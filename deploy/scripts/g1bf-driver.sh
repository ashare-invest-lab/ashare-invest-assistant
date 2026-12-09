#!/usr/bin/env bash
# G1BF-1209 逐批预览/apply/readback 驱动（修复版）。
# 设计要点：
#   - CLI 输出必须是正常 plan 字段集；任何非正常输出（整批拒绝、空响应、超时、缺字段）一律 FAILED，非零退出。
#   - NOOP 只允许「成功解析且 estimated_pages=0」。
#   - 拆小批：--batch-size N（默认 30）；.BJ 码在切分前排除；tag 全大写并带小批序号。
#   - 清单落点：源是 $D/<批>.txt 或 $D/batches/<批>.txt；小批文件一律写 $D/batches/<批><序号>.txt。
#     容器 /tmp/g1bf 不是 bind mount（inode 与宿主 $D/batches 不同；先前 mtime 一致只是 docker cp 保留所致）；
#     process_chunk 在预览前必须由 push_codes() 用 docker cp 显式送入，并按行数和首行回读校验，失败即 FAILED。
#   - 门禁原样保留并补强：停止信号、22:45 截止、apply 后 90 分钟终态、R1/R2/R3 读回存在性、空响应/错误码、429/103。
# 只读/只预览由调用方决定；本脚本不跑补采、不清闩、不改库结构。
set -u
D=/mnt/f/workspace/team/cli-queue/tmp-tb01/g1bf
CONTAINER=${G1BF_CONTAINER:-aia-local-ingest-1}
BATCH_SIZE=${BATCH_SIZE:-30}
BATCHES=${BATCHES:-"C00 C01 C02 C03 C04 C05 C06 C07 C08 C09 C10 C11 C12 C13 C14 C15 C16 C17 C18 C19 C20 C21 C22 C23 C24 C25"}
while [ $# -gt 0 ]; do
  case "$1" in
    --work-dir) D=$2; shift 2 ;;
    --batch-size) BATCH_SIZE=$2; shift 2 ;;
    --batches) BATCHES=$2; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
LOG=${G1BF_LOG:-$D/run.log}
RES=${G1BF_RESULTS:-$D/results.tsv}
BOARD=/mnt/f/workspace/team/cli-queue/BOARD.md
TAG_RE='^[A-Z0-9][A-Z0-9_-]{0,31}$'
PLAN_KEYS='missing estimated_pages max_calls remaining_calls enqueued protected uncertain_days page_days provider_page_limit'

say(){ echo "[$(TZ=Asia/Shanghai date '+%F %T')] $*" | tee -a "$LOG"; }
board_append(){ printf '%s\n' "$1" >> "$BOARD"; }

valid_tag(){ [[ "$1" =~ $TAG_RE ]]; }

parse_plan(){
  local out=$1 k miss=0
  PLAN_MISSING=""; PLAN_PAGES=""; PLAN_ENQ=""; PLAN_PROT=""; PLAN_UNC=""; PLAN_PAGEDAYS=""; PLAN_REASON=""; PLAN_IDENT=""
  if [ -z "$(printf '%s' "$out" | tr -d '[:space:]')" ]; then
    PLAN_REASON="输出不可解析：空响应或超时（无正常字段）"; return 1
  fi
  PLAN_IDENT=$(printf '%s\n' "$out" | grep -oE 'daily_bars_multiday_[a-z_]+' | head -1 || true)
  for k in $PLAN_KEYS; do
    printf '%s\n' "$out" | grep -qE "(^|[[:space:]])${k}=" || miss=1
  done
  if [ "$miss" -ne 0 ]; then
    if [ -n "$PLAN_IDENT" ]; then PLAN_REASON="CLI 整批拒绝：$PLAN_IDENT"; else PLAN_REASON="输出不可解析：缺少正常 plan 字段集"; fi
    return 1
  fi
  PLAN_MISSING=$(printf '%s\n' "$out" | grep -oE '(^|[[:space:]])missing=[0-9][0-9]*' | head -1 | cut -d= -f2)
  PLAN_PAGES=$(printf '%s\n' "$out" | grep -oE '(^|[[:space:]])estimated_pages=[0-9][0-9]*' | head -1 | cut -d= -f2)
  PLAN_ENQ=$(printf '%s\n' "$out" | grep -oE '(^|[[:space:]])enqueued=[0-9][0-9]*' | head -1 | cut -d= -f2)
  PLAN_PROT=$(printf '%s\n' "$out" | grep -oE '(^|[[:space:]])protected=[0-9][0-9]*' | head -1 | cut -d= -f2)
  PLAN_UNC=$(printf '%s\n' "$out" | grep -oE '(^|[[:space:]])uncertain_days=[0-9][0-9]*' | head -1 | cut -d= -f2)
  PLAN_PAGEDAYS=$(printf '%s\n' "$out" | grep -oE '(^|[[:space:]])page_days=[0-9][0-9]*' | head -1 | cut -d= -f2)
  if [ -z "$PLAN_MISSING" ] || [ -z "$PLAN_PAGES" ] || [ -z "$PLAN_ENQ" ]; then
    PLAN_REASON="输出不可解析：missing/estimated_pages/enqueued 非数字"; return 1
  fi
  return 0
}

decide_preview(){
  local out=$1
  DECISION="FAILED"
  parse_plan "$out" || return 1
  if [ "$PLAN_PAGES" -gt 200 ]; then DECISION="BLOCKED"; PLAN_REASON="estimated_pages=$PLAN_PAGES > 200"; return 1; fi
  if [ "$PLAN_PAGES" -eq 0 ]; then DECISION="NOOP"; return 0; fi
  DECISION="APPLY"; return 0
}

split_batch(){
  local list=$1 n=$2 prefix=$3
  SPLIT_TAGS=(); SPLIT_FILES=(); SPLIT_TOTAL=0; SPLIT_COUNT=0
  [ -f "$list" ] || return 1
  mapfile -t all < <(grep -vE '\.BJ$' "$list" || true)
  SPLIT_TOTAL=${#all[@]}
  [ "$SPLIT_TOTAL" -gt 0 ] || return 1
  SPLIT_COUNT=$(( (SPLIT_TOTAL + n - 1) / n ))
  local i j tag up lo fbase fname
  mkdir -p "$D/batches"
  for ((i=0;i<SPLIT_COUNT;i++)); do
    tag="$prefix"; fbase="$prefix"
    if [ "$SPLIT_COUNT" -gt 1 ]; then
      up=$(printf "\\$(printf '%03o' $((65+i)))"); lo=$(printf "\\$(printf '%03o' $((97+i)))")
      tag="${prefix}${up}"; fbase="${prefix}${lo}"
    fi
    valid_tag "$tag" || return 1
    fname="${fbase}.txt"
    SPLIT_TAGS+=("$tag"); SPLIT_FILES+=("$fname")
    : > "$D/batches/$fname"
    for ((j=i*n; j<SPLIT_TOTAL && j<(i+1)*n; j++)); do printf '%s\n' "${all[j]}" >> "$D/batches/$fname"; done
  done
  return 0
}

stops_clear(){
  local bad=0 f
  for f in /run/aia/state/halt/mairui-daily.HALTED /run/aia/state/halt/mairui-daily-bars.HALTED /run/aia/state/halt/mairui-daily-bars-routine.HALTED /app/src/backend/probes/results/STOP; do
    if docker exec "$CONTAINER" sh -c "test -e $f" >/dev/null 2>&1; then say "STOP_SIGNAL_EXISTS $f"; bad=1; fi
  done
  local p
  p=$(docker exec aia-local-redis-1 sh -c 'redis-cli EXISTS ingest:paused' 2>/dev/null | tr -dc '0-9')
  if [ "${p:-1}" != "0" ]; then say "PAUSED_KEY_EXISTS=${p}"; bad=1; fi
  [ $bad -eq 0 ]
}

before_cutoff(){ local h m mins; h=$(TZ=Asia/Shanghai date '+%H'); m=$(TZ=Asia/Shanghai date '+%M'); mins=$((10#$h*60 + 10#$m)); [ $mins -lt $((22*60+45)) ]; }

# 调用前必须已由 push_codes 把清单显式送入容器 /tmp/g1bf/<file>；这里只消费容器内路径。
cli(){
  local tag=$1 file=$2 apply=$3 extra=""
  [ "$apply" = "1" ] && extra="--apply"
  local OWNER
  OWNER=$(docker exec -i "$CONTAINER" python3 -c "import json;print(json.load(open('/run/aia/receipts/mairui-daily-bars.json',encoding='utf-8'))['user_id'])" 2>/dev/null)
  [ -n "$OWNER" ] || { echo "G1BF_OWNER_UNREADABLE"; return 1; }
  docker exec "$CONTAINER" sh -c "cd /app/src/backend && python3 -m app.cli daily-bars-multiday --owner $OWNER --start 2026-12-08 --end 2026-12-09 --codes-file /tmp/g1bf/$file --tag $tag --max-calls 200 --page-days 2 $extra" 2>&1
}

# 容器 /tmp/g1bf 非 bind mount：把小批清单显式 docker cp 进去，再回读行数与首行；任一步失败即返回非零。
push_codes(){
  local src="$D/batches/$1" dest="/tmp/g1bf/$1" want got first_local first_remote
  PUSH_REASON=""
  [ -f "$src" ] || { PUSH_REASON="清单不存在：$src"; return 1; }
  want=$(wc -l < "$src" | tr -dc '0-9')
  docker exec "$CONTAINER" sh -c "mkdir -p /tmp/g1bf" >/dev/null 2>&1 || { PUSH_REASON="容器内 /tmp/g1bf 不可建"; return 1; }
  docker cp "$src" "$CONTAINER:$dest" >/dev/null 2>&1 || { PUSH_REASON="docker cp 失败"; return 1; }
  got=$(docker exec "$CONTAINER" sh -c "wc -l < '$dest'" 2>/dev/null | tr -dc '0-9')
  first_local=$(head -1 "$src")
  first_remote=$(docker exec "$CONTAINER" sh -c "head -1 '$dest'" 2>/dev/null)
  if [ "${got:-}" != "$want" ] || [ "$first_remote" != "$first_local" ]; then
    PUSH_REASON="送入后校验失败（行数=${got:-空}/$want，首行缺失或不一致）"
    return 1
  fi
  return 0
}

readback(){ docker exec -i aia-local-postgres-1 sh -c 'psql -v tag="$1" -tA -U "$POSTGRES_USER" -d "$POSTGRES_DB"' sh "$1" < "$D/sql/readback.sql" 2>&1; }

fail_batch(){ local b=$1 reason=$2 raw=$3; say "FAILED $b :: $reason"; say "RAW $b :: $(printf '%s\n' "$raw" | head -5 | tr '\n' ' ')"; board_append "G1BF-1209｜$b｜$reason｜未继续（FAILED）"; exit 8; }

process_chunk(){
  local b=$1 tag=$2 file=$3
  local prev decision
  if ! stops_clear; then board_append "G1BF-1209｜$tag｜未预览｜停止信号存在（BLOCKED）"; exit 3; fi
  if ! before_cutoff; then board_append "G1BF-1209｜$tag｜未预览｜北京 22:45 后不 apply（BLOCKED）"; exit 4; fi
  if ! push_codes "$file"; then fail_batch "$tag" "码清单送入容器失败：$PUSH_REASON" "push_codes failed"; fi
  prev=$(cli "$tag" "$file" 0)
  if ! decide_preview "$prev"; then
    fail_batch "$tag" "预览 $DECISION：$PLAN_REASON" "$prev"
  fi
  say "PREVIEW $tag :: decision=$DECISION missing=$PLAN_MISSING pages=$PLAN_PAGES protected=$PLAN_PROT"
  if [ "$DECISION" = "NOOP" ]; then
    board_append "G1BF-1209｜$tag｜预览 missing=$PLAN_MISSING pages=0 protected=$PLAN_PROT｜成功解析且无页，NOOP"
    printf '%s\t%s\t%s\t%s\t%s\n' "$tag" "$PLAN_MISSING" "$PLAN_PAGES" "$PLAN_PROT" "NOOP" >> "$RES"
    return 0
  fi
  if ! stops_clear; then board_append "G1BF-1209｜$tag｜预览 missing=$PLAN_MISSING pages=$PLAN_PAGES｜apply 前停止信号（BLOCKED）"; exit 3; fi
  if ! before_cutoff; then board_append "G1BF-1209｜$tag｜预览 missing=$PLAN_MISSING pages=$PLAN_PAGES｜北京 22:45 后不 apply（BLOCKED）"; exit 4; fi
  local app
  app=$(cli "$tag" "$file" 1)
  if ! parse_plan "$app"; then fail_batch "$tag" "apply $PLAN_REASON" "$app"; fi
  local enq=$PLAN_ENQ
  say "APPLY $tag :: enqueued=$enq"
  local rb ok=0
  for i in $(seq 1 90); do
    rb=$(readback "$tag")
    if ! printf '%s\n' "$rb" | grep -qE '^R1\|(pending|running)\|'; then ok=1; break; fi
    sleep 60
  done
  if [ $ok -ne 1 ]; then board_append "G1BF-1209｜$tag｜apply enqueued=$enq，90 分钟内未全部终态（BLOCKED）"; exit 7; fi
  local fail_other fail_empty done_n reserved settled still_missing r2_bad r3_bad uncertain verdict reason
  fail_other=$(printf '%s\n' "$rb" | awk -F'|' '$1=="R1" && $2=="failed" && $3!="data_missing" {print $3"="$4}' | tr '\n' ' ')
  fail_empty=$(printf '%s\n' "$rb" | awk -F'|' '$1=="R1" && $2=="failed" && $3=="data_missing" {s+=$4} END {print s+0}')
  done_n=$(printf '%s\n' "$rb" | awk -F'|' '$1=="R1" && $2=="done" {s+=$4} END {print s+0}')
  reserved=$(printf '%s\n' "$rb" | awk -F'|' '$1=="R1" {s+=$6} END {print s+0}')
  settled=$(printf '%s\n' "$rb" | awk -F'|' '$1=="R1" {s+=$7} END {print s+0}')
  still_missing=$(printf '%s\n' "$rb" | awk -F'|' '$1=="R1" {s+=$8} END {print s+0}')
  r2_bad=$(printf '%s\n' "$rb" | awk -F'|' '$1=="R2" && ($3=="429" || $4=="103") {print $2"/"$3"/"$4"="$5}' | tr '\n' ' ')
  r3_bad=$(printf '%s\n' "$rb" | awk -F'|' '$1=="R3" && ($3+0>0 || $4+0>0 || $5+0>0 || $6+0>0) {print $2}' | tr '\n' ' ')
  uncertain=$(printf '%s\n' "$rb" | grep -c 'uncertain_network_result' || true)
  verdict="PASS"; reason=""
  if ! printf '%s\n' "$rb" | grep -q '^R1|'; then verdict="STOP"; reason="读回缺少 R1"; fi
  if ! printf '%s\n' "$rb" | grep -q '^R2|'; then verdict="STOP"; reason="$reason 读回缺少 R2"; fi
  if ! printf '%s\n' "$rb" | grep -q '^R3|'; then verdict="STOP"; reason="$reason 读回缺少 R3"; fi
  if [ -n "$fail_other" ]; then verdict="STOP"; reason="$reason failed非空响应: $fail_other"; fi
  if [ -n "$r2_bad" ]; then verdict="STOP"; reason="$reason R2异常: $r2_bad"; fi
  if [ -n "$r3_bad" ]; then verdict="STOP"; reason="$reason R3异常日: $r3_bad"; fi
  if [ "$uncertain" != "0" ]; then verdict="STOP"; reason="$reason uncertain_network_result"; fi
  if [ "$reserved" != "$PLAN_PAGES" ]; then verdict="STOP"; reason="$reason sum_reserved=$reserved != 预览pages=$PLAN_PAGES"; fi
  say "READBACK $tag verdict=$verdict done=$done_n failed_empty=$fail_empty reserved=$reserved settled=$settled missing=$still_missing reason=$reason"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$tag" "$PLAN_MISSING" "$PLAN_PAGES" "$PLAN_PROT" "$enq" "$done_n" "$fail_empty" "$reserved" "$verdict" >> "$RES"
  if [ "$verdict" != "PASS" ]; then board_append "G1BF-1209｜$tag｜预览 missing=$PLAN_MISSING pages=$PLAN_PAGES protected=$PLAN_PROT｜读回未过：$reason（STOP，待裁定）"; exit 8; fi
  board_append "G1BF-1209｜$tag｜预览 missing=$PLAN_MISSING pages=$PLAN_PAGES protected=$PLAN_PROT｜读回 R1–R3 全过（done=$done_n、failed空响应=$fail_empty、reserved=$reserved=预览pages、settled=$settled、仍缺=$still_missing；R2 429/103=0；R3 两日 0）"
}

main(){
  mkdir -p "$D/sql"
  cd /mnt/f/ashare-invest-assistant || { say "NO_REPO"; exit 9; }
  git show FETCH_HEAD:docs/tmux/ops/G1BF-1209/g1bf-readback.sql > "$D/sql/readback.sql" 2>/dev/null || { say "NO_SQL"; exit 9; }
  local b file src
  for b in $BATCHES; do
    file="$b.txt"; src="$D/$file"; [ -f "$src" ] || src="$D/batches/$file"
    if [ "$b" = C25 ] && [ ! -f "$src" ]; then src="$D/batches/C25sh.txt"; fi
    if ! split_batch "$src" "$BATCH_SIZE" "$b"; then
      say "FAILED $b :: 码清单不可读或无有效非 BJ 码 ($src)"; board_append "G1BF-1209｜$b｜码清单不可读/空（list_unreadable/empty_list）｜FAILED"; exit 8
    fi
    say "SPLIT $b :: total=$SPLIT_TOTAL chunks=$SPLIT_COUNT tags=$(printf '%s ' "${SPLIT_TAGS[@]}") files=$(printf '%s ' "${SPLIT_FILES[@]}")"
    local idx
    for ((idx=0; idx<SPLIT_COUNT; idx++)); do
      process_chunk "$b" "${SPLIT_TAGS[$idx]}" "${SPLIT_FILES[$idx]}"
    done
  done
  say "ALL_BATCHES_DONE"
  board_append "G1BF-1209｜全部小批完成｜待跑 §5.1 总读回并写 docs/reviews/G1BF-1209-result.md"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
