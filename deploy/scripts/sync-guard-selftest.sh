#!/usr/bin/env bash
# deploy/scripts/lib/sync-guard.sh 定点自检：真实临时 git 仓 + 假执行器，不连 docker、不写本仓库。
# 用法：bash deploy/scripts/sync-guard-selftest.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/sync-guard.sh
. "$HERE/lib/sync-guard.sh"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
pass=0; fail=0
check() { local name=$1 want=$2 got=$3; if [ "$got" = "$want" ]; then pass=$((pass+1)); echo "PASS $name rc=$got"; else fail=$((fail+1)); echo "FAIL $name rc=$got want=$want"; fi; }

cd "$TMP" && git init -q r && cd r || exit 1
git config user.email t@t && git config user.name t
mkdir -p src/backend/app/workers src/backend/app/marketdata src/backend/app/pkg
printf 'x = 1\n' > src/backend/app/workers/ingest.py
printf 'y = 1\n' > src/backend/app/marketdata/realtime_collect.py
printf 'gone = 1\n' > src/backend/app/marketdata/old_mod.py
git add -A && git commit -qm base && BASE=$(git rev-parse HEAD)
printf 'y = 2\n' > src/backend/app/marketdata/realtime_collect.py
printf 'z = 1\n' > src/backend/app/marketdata/quotes_read.py
printf '' > src/backend/app/pkg/__init__.py
git rm -q src/backend/app/marketdata/old_mod.py
git add -A && git commit -qm target && T=$(git rev-parse HEAD)

echo "== ① 冒烟模块从候选提交动态导出"
mods=$(sg_smoke_modules "$BASE" "$T"); rc=$?
echo "$mods" | sed 's/^/  /'
check "导出成功" 0 $rc
[ "$mods" = $'app.marketdata.quotes_read\napp.marketdata.realtime_collect\napp.pkg' ]; check "清单=新增/修改且存在于候选（不含已删 old_mod）" 0 $?
SG_SMOKE_EXTRA=app.marketdata.realtime_publish sg_smoke_modules "$BASE" "$T" >/dev/null 2>&1; check "追加候选里没有的模块 → 3（脚本错误，不触发 B1）" 3 $?
sg_smoke_modules "$BASE" deadbeef >/dev/null 2>&1; check "候选对象不存在 → 2" 2 $?

echo "== ② stash 定位：先完整读取再判断"
printf 'x = 2\n' > src/backend/app/workers/ingest.py; git stash push -q -m s1 -- src/backend/app/workers/ingest.py; first=$(git rev-parse refs/stash)
for i in 2 3 4 5 6 7 8; do printf 'x = %s\n' $i > src/backend/app/workers/ingest.py; git stash push -q -m s$i -- src/backend/app/workers/ingest.py; done
top=$(git rev-parse refs/stash); echo "  stash 条数 $(git stash list | wc -l)"
n141=0; for i in $(seq 100); do git stash list --format='%H' | grep -q "$top" || n141=$((n141+1)); done
echo "  对照：旧写法 grep -q+pipefail 100 次误判 $n141 次"
bad=0; for i in $(seq 100); do sg_stash_locate "$top" || bad=$((bad+1)); done; check "多条记录·栈顶 100 次全部 0（误判次数）" 0 $bad
sg_stash_locate "$first"; check "多条记录·栈底" 0 $?
sg_stash_locate 0123456789abcdef0123456789abcdef01234567; check "缺失对象 → 1" 1 $?
sg_stash_locate "not-an-oid"; check "OID 格式错误 → 2" 2 $?
( cd "$TMP" && sg_stash_locate "$top" ); check "列表读取失败（非仓库目录）→ 2" 2 $?
( GIT_DIR="$TMP/nope" sg_stash_locate "$top" ); check "列表读取失败（GIT_DIR 无效）→ 2" 2 $?

echo "== ③ 重启计划一次性比对 + 假执行器计数"
calls="$TMP/calls"; : > "$calls"
fake() { echo "$1" >> "$calls"; }
SG_EXEC=fake sg_restart_plan "api ingest" -- api worker beat ingest 2>"$TMP/err"; rc=$?
check "计划含 worker/beat 越界 → 9" 9 $rc; check "越界时执行器调用 0 次" 0 "$(wc -l < "$calls" | tr -d ' ')"; sed 's/^/  /' "$TMP/err"
: > "$calls"; SG_EXEC=fake sg_restart_plan "api ingest" -- api ingest; rc=$?
check "批准内 api ingest → 0" 0 $rc; [ "$(tr '\n' ' ' < "$calls")" = "api ingest " ]; check "按序调用 api→ingest 共 2 次" 0 $?
: > "$calls"; SG_EXEC=fake sg_restart_plan "api ingest" --; check "空计划 → 9" 9 $?
failer() { echo "$1" >> "$calls"; [ "$1" != api ]; }
: > "$calls"; SG_EXEC=failer sg_restart_plan "api ingest" -- api ingest 2>/dev/null; rc=$?
check "执行器失败 → 4 且停在第一项" 4 $rc; check "失败后不继续（调用 1 次）" 1 "$(wc -l < "$calls" | tr -d ' ')"

echo "== ④ r3 补测（Codex L3 指出的三处）"
m2=$(cd src/backend && sg_smoke_modules "$BASE" "$T"); [ "$m2" = "$mods" ]; check "子目录调用结果与仓库根相同" 0 $?
SG_SMOKE_EXTRA=tools.x sg_smoke_modules "$BASE" "$T" >/dev/null 2>&1; check "追加 app 外模块 → 3" 3 $?
SG_SMOKE_EXTRA=app.pkg.nope sg_smoke_modules "$BASE" "$T" >/dev/null 2>&1; check "追加不存在模块 → 3" 3 $?
[ "$(git stash list | wc -l | tr -d ' ')" = 8 ]; check "stash 记录数 = 8" 0 $?
( set -e; cd "$TMP"; sg_stash_locate "$top" ); check "set -e 下读取失败仍返回 2（不被 git 码 128 截断）" 2 $?
mkdir -p "$TMP/g" && touch "$TMP/g/worker" && : > "$calls"
( cd "$TMP/g" && SG_EXEC=fake sg_restart_plan "worker*" -- worker 2>/dev/null ); check "批准串 worker* 不做通配展开 → 9" 9 $?
check "通配用例执行器调用 0 次" 0 "$(wc -l < "$calls" | tr -d ' ')"

( GIT_DIR="$TMP/nope" _sg_blob "$T" src/backend/app/pkg/__init__.py ); check "逐路径读取失败 → 2（不当缺失）" 2 $?
_sg_blob "$T" src/backend/app/pkg; check "目录（非 blob）→ 1" 1 $?
_sg_blob "$T" $'src/backend/app/a\nb.py'; check "路径含换行 → 2" 2 $?

mkdir -p "src/backend/app/x blob y" && printf 'v = 1\n' > "src/backend/app/x blob y/m.py" && git add -A && git commit -qm sp && SP=$(git rev-parse HEAD)
_sg_blob "$SP" "src/backend/app/x blob y"; check "目录名含 blob 字样 → 1（非文件）" 1 $?
_sg_blob "$SP" "src/backend/app/x blob y/m.py"; check "该目录下文件 → 0" 0 $?

echo "合计 PASS=$pass FAIL=$fail"
[ "$fail" = 0 ]
