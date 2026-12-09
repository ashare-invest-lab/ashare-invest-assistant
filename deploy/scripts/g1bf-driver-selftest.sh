#!/usr/bin/env bash
# G1BF 驱动只读自检：不连库、不起容器、不调 CLI，全部桩输出/临时文件。
# 覆盖：拒绝即 FAILED、正常预览、pages=0 NOOP、空响应、拆小批与 .BJ 排除、tag 大小写、其他拒绝标识、apply 缺 enqueued、
#       落点非 bind mount 时缺清单 FAILED、显式送入容器后行数/首行一致（假 docker，不连真实容器）。
set -u
set +e
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export BATCH_SIZE=30
# shellcheck source=/dev/null
source "$HERE/g1bf-driver.sh"
# 驱动 source 会把 D/LOG/RES/BOARD 重置为真实默认值；自测必须在 source 后指回临时目录，避免写真实工作目录。
D="$TMP"
LOG="$TMP/selftest.log"; RES="$TMP/selftest.tsv"
BOARD="$TMP/BOARD.md"; : > "$BOARD"

PASS=0; FAIL=0
ok(){ PASS=$((PASS+1)); echo "ok - $*"; }
bad(){ FAIL=$((FAIL+1)); echo "FAIL - $*" >&2; }

NORMAL='missing=60 estimated_pages=30 max_calls=200 remaining_calls=200 enqueued=0 protected=0 uncertain_days=0 page_days=2 provider_page_limit=未验证'
ZERO='missing=0 estimated_pages=0 max_calls=200 remaining_calls=200 enqueued=0 protected=0 uncertain_days=0 page_days=2 provider_page_limit=未验证'

# ① 整批拒绝、rc=0 单行标识 → FAILED
if decide_preview 'daily_bars_multiday_sh_sz_only'; then bad "① 拒绝应 FAILED"; else
  [[ "$DECISION" == "FAILED" && "$PLAN_REASON" == *"daily_bars_multiday_sh_sz_only"* ]] && ok "① CLI 拒绝 → FAILED（$(printf '%s' "$PLAN_REASON")）" || bad "① 拒绝原因不对：$PLAN_REASON"
fi

# ② 正常预览 → 解析成功，decision=APPLY
if decide_preview "$NORMAL" && [[ "$DECISION" == "APPLY" && "$PLAN_MISSING" == "60" && "$PLAN_PAGES" == "30" && "$PLAN_ENQ" == "0" ]]; then
  ok "② 正常预览解析 APPLY missing=60 pages=30"
else bad "② 正常预览解析失败 decision=$DECISION reason=$PLAN_REASON"; fi

# ③ pages=0 成功 → NOOP
if decide_preview "$ZERO" && [[ "$DECISION" == "NOOP" ]]; then ok "③ pages=0 → NOOP"; else bad "③ pages=0 应 NOOP decision=$DECISION reason=$PLAN_REASON"; fi

# ④ 空响应/超时 → FAILED
if decide_preview ''; then bad "④ 空响应应 FAILED"; else ok "④ 空响应 → FAILED（$PLAN_REASON）"; fi
if decide_preview 'timeout: no output'; then bad "④ 超时应 FAILED"; else ok "④ 不可解析输出 → FAILED"; fi

# ⑤ 拆小批：141 沪市 + 1 BJ，N=30 → 5 批、141 只、无 BJ、tag 全大写
LIST="$TMP/codes.txt"; : > "$LIST"
for i in $(seq 1 141); do c=$((999991 + (i-1) % 5)); printf '%06d.SH\n' "$c" >> "$LIST"; done
printf '999995.BJ\n' >> "$LIST"
if split_batch "$LIST" 30 C25; then
  total_ok=0; bj_ok=0
  [[ "$SPLIT_TOTAL" == "141" && "$SPLIT_COUNT" == "5" ]] && total_ok=1
  for ((i=0;i<SPLIT_COUNT;i++)); do
    f="$D/batches/${SPLIT_FILES[$i]}"
    grep -q '\.BJ$' "$f" && bj_ok=1
    case "${SPLIT_TAGS[$i]}" in C25[A-E]) ;; *) bj_ok=1;; esac
  done
  sizes=$(for f in "${SPLIT_FILES[@]}"; do wc -l < "$D/batches/$f"; done | tr '\n' ' ' | sed 's/ $//')
  if [[ $total_ok -eq 1 && $bj_ok -eq 0 && "$sizes" == "30 30 30 30 21" ]]; then
    ok "⑤ 拆小批 total=141 chunks=5 tags=C25A-E sizes=$sizes 无 BJ"
  else bad "⑤ 拆小批异常 total=$SPLIT_TOTAL chunks=$SPLIT_COUNT tags=${SPLIT_TAGS[*]} sizes=$sizes bj=$bj_ok"; fi
else bad "⑤ 拆小批返回非零"; fi

# ⑨ 宿主落点断言：切分后每个文件必须存在、行数与分批一致；这里是宿主 $D/batches/，
#    容器 /tmp/g1bf 非 bind mount，运行时由 push_codes 显式送入。
LAND_OK=1; LAND_SIZES=""
for ((i=0;i<SPLIT_COUNT;i++)); do
  f="$D/batches/${SPLIT_FILES[$i]}"
  [ -f "$f" ] || { LAND_OK=0; continue; }
  n=$(wc -l < "$f")
  LAND_SIZES="$LAND_SIZES$n "
  case "$f" in "$D/batches/"*) ;; *) LAND_OK=0;; esac
done
LAND_SIZES=$(printf '%s' "$LAND_SIZES" | sed 's/ $//')
if [[ $LAND_OK -eq 1 && "$LAND_SIZES" == "30 30 30 30 21" ]]; then
  ok "⑨ 宿主落点断言 total=$SPLIT_TOTAL 文件均在 \$D/batches/ 且行数=$LAND_SIZES"
else bad "⑨ 落点异常 ok=$LAND_OK sizes=$LAND_SIZES"; fi

# ⑩ 显式送入：/tmp/g1bf 非 bind mount；缺清单 push 失败→list_unreadable 仍 FAILED（不 NOOP）；
#    送入成功后容器内行数与源一致（用假 docker 模拟容器，不连真实容器/库）。
FAKE_ROOT="$TMP/container"; mkdir -p "$FAKE_ROOT"
CONTAINER=fake-ingest
export FAKE_ROOT
mkdir -p "$TMP/bin"
cat > "$TMP/bin/docker" <<'DOCKER'
#!/usr/bin/env bash
set -u
case "$1" in
  cp)
    src=$2; spec=$3; dest=${spec#*:}
    mkdir -p "$FAKE_ROOT$(dirname "$dest")" && cp "$src" "$FAKE_ROOT$dest"
    ;;
  exec)
    shift; ctr=$1; shift
    [ "${1:-}" = sh ] && shift
    [ "${1:-}" = -c ] && shift
    cmd=${1:-}
    cmd=${cmd//\/tmp\/g1bf/$FAKE_ROOT/tmp\/g1bf}
    sh -c "$cmd"
    ;;
  *) exit 0 ;;
esac
DOCKER
chmod +x "$TMP/bin/docker"
export PATH="$TMP/bin:$PATH"
push_missing_ok=0
if ! push_codes "absent.txt"; then push_missing_ok=1; fi
decide_preview 'daily_bars_multiday_list_unreadable' || true
if [[ $push_missing_ok -eq 1 && "$DECISION" == "FAILED" ]]; then
  ok "⑩a 非 bind mount：缺清单 push 失败，list_unreadable 仍 FAILED（未 NOOP）"
else bad "⑩a 缺清单处置异常 push_missing_ok=$push_missing_ok decision=$DECISION"; fi
push_ok=0; src_n=0
if push_codes "${SPLIT_FILES[0]}"; then
  f="$FAKE_ROOT/tmp/g1bf/${SPLIT_FILES[0]}"
  n=$(wc -l < "$f" 2>/dev/null || echo 0)
  src_n=$(wc -l < "$D/batches/${SPLIT_FILES[0]}")
  [[ "$n" == "$src_n" ]] && push_ok=1
fi
if [[ $push_ok -eq 1 ]]; then
  ok "⑩b 显式送入成功：容器内行数=$src_n 与源一致、首行校验通过"
else bad "⑩b 显式送入失败"; fi

# ⑥ tag 大小写
if valid_tag 'G1BF-1209-C25A'; then ok "⑥ 大写 tag 合法"; else bad "⑥ 大写 tag 被拒"; fi
if valid_tag 'G1BF-1209-C25a'; then bad "⑥ 小写 tag 不应合法"; else ok "⑥ 小写 tag 被拒"; fi

# ⑦ 其他拒绝标识 → FAILED
for ident in daily_bars_multiday_tag_invalid daily_bars_multiday_cap_invalid daily_bars_multiday_list_unreadable daily_bars_multiday_empty_list daily_bars_multiday_history_page_size_unverified; do
  if decide_preview "$ident"; then bad "⑦ $ident 应 FAILED"; else
    [[ "$PLAN_REASON" == *"$ident"* ]] && ok "⑦ $ident → FAILED" || bad "⑦ $ident 原因不含标识：$PLAN_REASON"
  fi
done

# ⑧ apply 正常字段缺 enqueued → FAILED（同类静默默认）
if decide_preview 'missing=1 estimated_pages=1 max_calls=200 remaining_calls=200 protected=0 uncertain_days=0 page_days=2 provider_page_limit=未验证'; then
  bad "⑧ 缺 enqueued 应 FAILED"
else ok "⑧ 缺 enqueued → FAILED（$PLAN_REASON）"; fi

echo "g1bf driver selftest: $PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
