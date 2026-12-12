#!/usr/bin/env bash
# 固定入口 sync-s1.sh / sync-s2-restart.sh 的入口层自检：真实临时 git 仓 + 假执行器/假 Q7/假冒烟，不连 docker、不写本仓库。
# （lib 函数层自检见 sync-guard-selftest.sh；本文件只从入口脚本调用。）
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
pass=0; fail=0
check() { if [ "$3" = "$2" ]; then pass=$((pass+1)); echo "PASS $1 got=$3"; else fail=$((fail+1)); echo "FAIL $1 got=$3 want=$2"; fi; }
cnt() { local n; n=$(grep -cx "$2" "$1" 2>/dev/null); echo "${n:-0}"; }

# ---- 夹具仓 ----
R=$TMP/live; git init -q "$R" && cd "$R" || exit 1
git config user.email t@t; git config user.name t
mkdir -p src/backend/app/workers src/backend/app/marketdata
printf 'x = 1\ny = 1\n' > src/backend/app/workers/ingest.py
printf 'a = 1\n' > src/backend/app/marketdata/realtime_collect.py
git add -A; git commit -qm base; BASE=$(git rev-parse HEAD)
printf 'a = 2\n' > src/backend/app/marketdata/realtime_collect.py
printf 'q = 1\n' > src/backend/app/marketdata/quotes_read.py
printf 'w = 0\nx = 1\ny = 1\n' > src/backend/app/workers/ingest.py
git add -A; git commit -qm target; TGT=$(git rev-parse HEAD)
git branch -q tgt "$TGT"
# 冲突候选：同一行改动
git checkout -q --detach "$BASE"; printf 'x = 1\ny = 9\n' > src/backend/app/workers/ingest.py; git commit -qam conflict; CONF=$(git rev-parse HEAD)

reset_live() {  # 回到 BASE + 本地脏改动（末尾追加一行，不与 TARGET 冲突）
  cd "$R" || exit 1; git checkout -q -f --detach "$BASE"; git stash clear
  printf 'x = 1\ny = 1\nlocal = 1\n' > src/backend/app/workers/ingest.py
  DSHA=$(sha256sum src/backend/app/workers/ingest.py | cut -c1-64)
  rm -rf "$TMP/rt"; mkdir -p "$TMP/rt"; : > "$TMP/smoke"
}
fake_smoke() { echo "$1" | sed -n 's/^import //p' >> "$TMP/smoke"; [ -z "${FAIL_MOD:-}" ] || ! grep -qx "import $FAIL_MOD" <<< "$1"; }
fake_mount() { sha256sum "$R/src/backend/app/workers/ingest.py"; }
export -f fake_smoke fake_mount; export TMP R
s1() { env SYNC_LIVE="$R" SYNC_RUNTIME="$TMP/rt" SYNC_ORDER=SELFTEST SYNC_BASE="$BASE" SYNC_TARGET="${1:-$TGT}" \
  SYNC_DIRTY=src/backend/app/workers/ingest.py SYNC_DIRTY_SHA="$DSHA" SYNC_FETCH=0 \
  SYNC_SMOKE=fake_smoke SYNC_MOUNT_SHA=fake_mount bash "$HERE/sync-s1.sh" > "$TMP/s1.out" 2>&1; echo $?; }

echo "== S1 入口"
reset_live; rc=$(s1); check "S1 合规 → 0" 0 "$rc"
check "S1 合规 HEAD=TARGET" "$TGT" "$(git -C "$R" rev-parse HEAD)"
check "S1 冒烟模块=动态导出(quotes_read,realtime_collect,ingest)" "app.marketdata.quotes_read app.marketdata.realtime_collect app.workers.ingest" "$(sort "$TMP/smoke" | tr '\n' ' ' | sed 's/ $//')"
reset_live; rc=$(SG_SMOKE_EXTRA=app.marketdata.realtime_publish s1); check "S1 追加不存在模块 → 5（切换前停）" 5 "$rc"
check "S1 rc5 时 HEAD 仍为 BASE" "$BASE" "$(git -C "$R" rev-parse HEAD)"
check "S1 rc5 时 stash 0 条" 0 "$(git -C "$R" stash list | wc -l | tr -d ' ')"
reset_live; rc=$(s1 "$CONF"); check "S1 stash apply 冲突 → B1=3" 3 "$rc"
check "S1 B1 后 HEAD=BASE" "$BASE" "$(git -C "$R" rev-parse HEAD)"
check "S1 B1 后本地改动 sha 复原" "$DSHA" "$(sha256sum "$R/src/backend/app/workers/ingest.py" | cut -c1-64)"
reset_live; rc=$(FAIL_MOD=app.marketdata.quotes_read s1); check "S1 冒烟导入失败 → B1=3" 3 "$rc"
check "S1 冒烟失败后 HEAD=BASE" "$BASE" "$(git -C "$R" rev-parse HEAD)"

echo "== S2 入口（假执行器从入口调用）"
reset_live; s1 >/dev/null; MSHA=$(sha256sum "$R/src/backend/app/workers/ingest.py" | cut -c1-64)
ev=$TMP/events
fake_exec() { echo "exec:$1" >> "$ev"; [ "$1" != "${EXEC_FAIL:-}" ]; }
fake_wait() { :; }
fake_q7() { echo "q7" >> "$ev"; case ${Q7:-ok} in ok) echo "3|0";; b1) echo "0|1";; rdfail) return 1;; junk) echo "?";; nul) printf '3|0\0\n';; multi) printf '3|0\n\n';; two) printf '3|0\n1|0\n';; esac; }
export -f fake_exec fake_wait fake_q7; export ev
s2() { : > "$ev"; env SYNC_LIVE="$R" SYNC_TARGET="$TGT" SYNC_DIRTY=src/backend/app/workers/ingest.py SYNC_MERGED_SHA="$MSHA" \
  SYNC_APPROVED="$1" SYNC_PLAN="$2" SYNC_RUNTIME="$TMP/rt" SYNC_ORDER=SELFTEST S2_EXEC=fake_exec S2_WAIT=fake_wait \
  S2_Q7=fake_q7 S2_TAG=true S2_HM="${S2_HM:-1200}" bash "$HERE/sync-s2-restart.sh" > "$TMP/s2.out" 2>&1; echo $?; }
rc=$(s2 "api ingest" "api worker beat ingest"); check "a 计划夹 worker/beat → 9" 9 "$rc"; check "a 重启计数 0" 0 "$(grep -c '^exec:' "$ev")"; check "a Q7 调用 0" 0 "$(cnt "$ev" q7)"
rc=$(s2 "api ingest" "worker api ingest"); check "a' worker 打头 → 9" 9 "$rc"; check "a' 重启计数 0（第一个也不发生）" 0 "$(grep -c '^exec:' "$ev")"
rc=$(s2 "api ingest" "api ingest"); check "b 合规+Q7 0 → 0" 0 "$rc"
check "b 顺序 exec:api→q7→exec:ingest（Q7 紧贴 ingest 前）" "exec:api q7 exec:ingest" "$(tr '\n' ' ' < "$ev" | sed 's/ $//')"
for q in b1 rdfail junk nul multi two; do
  rc=$(Q7=$q s2 "api ingest" "api ingest"); check "b Q7=$q → 7" 7 "$rc"; check "b Q7=$q ingest 执行数 0" 0 "$(cnt "$ev" exec:ingest)"
done
rc=$(EXEC_FAIL=api s2 "api ingest" "api ingest"); check "执行器失败 → 4" 4 "$rc"; check "执行器失败后 ingest 0、Q7 0" "0 0" "$(cnt "$ev" exec:ingest) $(cnt "$ev" q7)"
rc=$(s2 "worker* ingest" "worker ingest"); check "批准串通配不展开 → 9" 9 "$rc"
rc=$(S2_HM=0335 s2 "api ingest" "api ingest"); check "03:30–03:45 窗口 → 1" 1 "$rc"; check "窗口内重启计数 0" 0 "$(grep -c '^exec:' "$ev")"

echo "== 补测（r3b 审阅）"
rc=$(s2 "api ingest" $'api\nworker'); check "多行计划（次行越界）→ 9" 9 "$rc"; check "多行计划重启计数 0" 0 "$(grep -c '^exec:' "$ev")"
FB=$TMP/fakebin; mkdir -p "$FB"
printf '#!/usr/bin/env bash\n[ -n "${FAKE_CP_FAIL:-}" ] && exit 1\nexec /bin/cp "$@"\n' > "$FB/cp"; chmod +x "$FB/cp"
reset_live; rc=$(PATH="$FB:$PATH" FAKE_CP_FAIL=1 s1 "$CONF"); check "B1 恢复复制失败 → 2（不报 B1 完成）" 2 "$rc"
grep -q 'B1 完成' "$TMP/s1.out"; check "B1 复制失败时日志无「B1 完成」" 1 $?

echo "== 完整命令序列：假 docker 置于 PATH，入口全部走默认执行器（docker restart/inspect/tag/exec）"
SEQ=${SELFTEST_SEQ_DIR:-$TMP/seq}; mkdir -p "$SEQ"
cat > "$FB/docker" <<'EOF'
#!/usr/bin/env bash
printf 'docker' >> "$FAKE_LOG"; printf ' %q' "$@" >> "$FAKE_LOG"; echo >> "$FAKE_LOG"
case $1 in
  inspect) echo running/healthy ;;
  restart|tag) exit 0 ;;
  exec)
    case " $* " in
      *" psql "*|*psql*) cat >/dev/null; printf '%s\n' "${FAKE_Q7:-3|0}"; exit "${FAKE_Q7_RC:-0}" ;;
      *sha256sum*) f=${*: -1}; sha256sum "$FAKE_ROOT/${f#/app/}"; exit ;;
      *) exit 0 ;;
    esac ;;
  *) exit 0 ;;
esac
EOF
chmod +x "$FB/docker"; export FAKE_ROOT=$R
seq_s2() { local name=$1; shift; : > "$SEQ/$name.txt"
  env PATH="$FB:$PATH" FAKE_LOG="$SEQ/$name.txt" "$@" SYNC_LIVE="$R" SYNC_TARGET="$TGT" SYNC_DIRTY=src/backend/app/workers/ingest.py SYNC_MERGED_SHA="$MSHA" \
    SYNC_RUNTIME="$TMP/rt" SYNC_ORDER=SELFTEST S2_HM=1200 bash "$HERE/sync-s2-restart.sh" > "$SEQ/$name.log" 2>&1; echo $?; }
reset_live; s1 >/dev/null; MSHA=$(sha256sum "$R/src/backend/app/workers/ingest.py" | cut -c1-64)
rc=$(seq_s2 s2-reject SYNC_APPROVED="api ingest" SYNC_PLAN="api worker beat ingest")
check "序列·拒绝 rc" 9 "$rc"; check "序列·拒绝 docker 调用总数（零启动零重启）" 0 "$(grep -c . "$SEQ/s2-reject.txt")"
rc=$(seq_s2 s2-ok SYNC_APPROVED="api ingest" SYNC_PLAN="api ingest")
check "序列·合规 rc" 0 "$rc"
check "序列·合规 动作序列（含目标容器）" "tag restart:api inspect:api exec:postgres:psql restart:ingest inspect:ingest" \
  "$(awk '{a=$2} a=="restart"{a=a":"$5} a=="inspect"{a=a":"$NF} a=="exec"{c=""; for(i=3;i<=NF;i++) if($i ~ /^aia-local-.*-1$/){c=$i; break}; a="exec:"c; if($0 ~ /psql/) a=a":psql"} {print a}' "$SEQ/s2-ok.txt" | sed 's/aia-local-//g;s/-1:/:/;s/-1$//' | tr '\n' ' ' | sed 's/ $//')"
rc=$(seq_s2 s2-q7b1 FAKE_Q7="0|1" SYNC_APPROVED="api ingest" SYNC_PLAN="api ingest")
check "序列·Q7 B≥1 rc" 7 "$rc"; check "序列·Q7 B≥1 时 restart ingest 次数" 0 "$(grep -c 'restart .*ingest' "$SEQ/s2-q7b1.txt")"
rc=$(seq_s2 s2-q7rd FAKE_Q7_RC=1 SYNC_APPROVED="api ingest" SYNC_PLAN="api ingest")
check "序列·Q7 读失败 rc" 7 "$rc"; check "序列·Q7 读失败时 restart ingest 次数" 0 "$(grep -c 'restart .*ingest' "$SEQ/s2-q7rd.txt")"
reset_live; : > "$SEQ/s1-ok.txt"
rc=$(env PATH="$FB:$PATH" FAKE_LOG="$SEQ/s1-ok.txt" SYNC_LIVE="$R" SYNC_RUNTIME="$TMP/rt" SYNC_ORDER=SELFTEST SYNC_BASE="$BASE" SYNC_TARGET="$TGT" \
  SYNC_DIRTY=src/backend/app/workers/ingest.py SYNC_DIRTY_SHA="$DSHA" SYNC_FETCH=0 bash "$HERE/sync-s1.sh" > "$SEQ/s1-ok.log" 2>&1; echo $?)
check "序列·S1 合规 rc" 0 "$rc"
check "序列·S1 docker 调用只有 exec（无 restart/up/start/rm）" 0 "$(grep -cvE '^docker exec ' "$SEQ/s1-ok.txt")"
check "序列·S1 import 冒烟数=动态清单 3" 3 "$(grep -c 'import\\ app' "$SEQ/s1-ok.txt")"

cat "$TMP/s1.out" "$TMP/s2.out" > "${SELFTEST_KEEP:-/dev/null}"
echo "合计 PASS=$pass FAIL=$fail"
[ "$fail" = 0 ]
