#!/usr/bin/env bash
# 本机同步 S1 固定入口（P1–P4）：独占 → 备份 → 版本核对 → stash 合入 → 校验 → 冒烟。不重启任何服务。
# 取代单据内联脚本 s1/s1r2/s1r3-sync.sh（reports/G-OPS-SYNC-8e99.md §r3-①）。
# 冒烟模块与 stash 定位只经 lib/sync-guard.sh（sg_smoke_modules / sg_stash_locate），入口内不再内联判断。
# 参数全部由单据 env 给出，无生产默认值：
#   SYNC_LIVE     运行树（git 工作树）          SYNC_RUNTIME  runtime 目录（busy/备份/日志）
#   SYNC_ORDER    单号（busy 文件名后缀）        SYNC_BASE / SYNC_TARGET  40 位 sha
#   SYNC_DIRTY    运行树中唯一允许的本地改动（相对仓库根）  SYNC_DIRTY_SHA 其 sha256
#   SYNC_LIST_SHA 可选，BASE..TARGET 路径清单 sha256
#   SYNC_SMOKE    冒烟执行器，参数为一段 python 源码；默认 docker exec -w /app/src/backend aia-local-ingest-1 python -B -c
#   SYNC_MOUNT_SHA 读取容器内 SYNC_DIRTY sha 的命令；默认 docker exec aia-local-ingest-1 sha256sum /app/<SYNC_DIRTY>
#   SYNC_FETCH    1=先 fetch origin（默认 1）
# 退出码：0 完成；1 前置停止（未改运行树）；2 B1 未能完成（保持现场）；3 已按 B1 回到 BASE；5 冒烟清单脚本错误（切换前停）；6 stash 列表读取失败（停在现场）
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/sync-guard.sh
. "$HERE/lib/sync-guard.sh"
export TZ=Asia/Shanghai GIT_OPTIONAL_LOCKS=0
for v in SYNC_LIVE SYNC_RUNTIME SYNC_ORDER SYNC_BASE SYNC_TARGET SYNC_DIRTY SYNC_DIRTY_SHA; do
  [ -n "${!v:-}" ] || { echo "缺少 $v" >&2; exit 1; }
done
B=$SYNC_BASE T=$SYNC_TARGET dirty=$SYNC_DIRTY orig=$SYNC_DIRTY_SHA runtime=$SYNC_RUNTIME
work=$runtime/sync-$SYNC_ORDER; busy=$runtime/stack-busy-$SYNC_ORDER.txt
backup=$work/${dirty##*/}.local-${orig:0:8}
mkdir -p "$work" || exit 1
log=$work/s1-$(date +%H%M%S).log
exec > >(tee -a "$log") 2>&1
ts() { echo "[$(date '+%F %T')] $*"; }
die() { ts "停止：$*"; exit 1; }
smoke() { if [ -n "${SYNC_SMOKE:-}" ]; then $SYNC_SMOKE "$1"; else docker exec -w /app/src/backend aia-local-ingest-1 python -B -c "$1"; fi; }
mount_sha() { if [ -n "${SYNC_MOUNT_SHA:-}" ]; then $SYNC_MOUNT_SHA; else docker exec aia-local-ingest-1 sha256sum "/app/$dirty"; fi | cut -c1-64; }
b1() {  # B1：P4 失败、未重启 → 回 BASE，恢复本地改动
  ts "B1 回滚开始：$*"
  git reset -q HEAD -- "$dirty"; git checkout -- "$dirty"
  [ "$(git ls-files -u | wc -l)" = 0 ] || ts "B1 警告：仍有未合并索引"
  git checkout -q --detach "$B" || { ts "B1 checkout 失败，保持现场"; exit 2; }
  cp -- "$backup" "$dirty" || { ts "B1 恢复本地改动失败，保持现场（未完成）"; exit 2; }
  printf '%s  %s\n' "$orig" "$dirty" | sha256sum -c - >/dev/null || { ts "B1 恢复后 sha 不符，保持现场（未完成）"; exit 2; }
  ts "B1 HEAD=$(git rev-parse HEAD) status=[$(git status --porcelain --untracked-files=all)]"
  ts "B1 完成；stash 保留；stack-busy 保留待人工确认"
  exit 3
}
ts "P1 start order=$SYNC_ORDER"
for m in "$runtime"/stack-busy*; do [ -e "$m" ] && [ "$m" != "$busy" ] && die "已有其它 stack-busy：${m##*/}"; done
if [ -e "$busy" ]; then ts "本单 busy 已存在，沿用"; else (set -C; echo "$SYNC_ORDER ${T:0:8} $(date '+%F %T %Z')" > "$busy") || die "独占写 busy 失败"; fi
cd "$SYNC_LIVE" || die "无法进入运行树"
[ "$(git rev-parse HEAD)" = "$B" ] || die "HEAD 非 BASE"
[ "$(git status --porcelain --untracked-files=all)" = " M $dirty" ] || die "工作树状态不符"
ts "P2 备份"
if [ -e "$backup" ]; then printf '%s  %s\n' "$orig" "$backup" | sha256sum -c - >/dev/null || die "已有备份 sha 不符"; ts "备份已存在且一致"
else (set -C; cat -- "$dirty" > "$backup") || die "备份失败"; printf '%s  %s\n' "$orig" "$backup" | sha256sum -c - >/dev/null || die "备份 sha 不符"; fi
ts "P3 版本核对"
[ "${SYNC_FETCH:-1}" = 1 ] && { git -c maintenance.auto=false -c gc.auto=0 fetch -q origin || ts "fetch 失败（继续核对本地对象）"; }
[ "$(git cat-file -t "$T" 2>/dev/null)" = commit ] || die "目标提交不存在"
if [ -n "${SYNC_LIST_SHA:-}" ]; then
  ls=$(git diff --no-renames --name-only "$B" "$T" | sha256sum | cut -d' ' -f1)
  [ "$ls" = "$SYNC_LIST_SHA" ] || die "路径清单漂移"
fi
mods=$(sg_smoke_modules "$B" "$T"); rc=$?
[ $rc = 0 ] || { ts "冒烟清单 sg_smoke_modules rc=$rc（脚本错误），切换前停"; exit 5; }
ts "冒烟模块 $(printf '%s\n' "$mods" | grep -c .) 个（动态导出）"
ts "P4 stash push"
git stash push -q -m "SYNC-$SYNC_ORDER ${dirty##*/}" -- "$dirty" || die "stash push 失败"
stash_oid=$(git rev-parse --verify refs/stash) || die "stash oid 读取失败"
echo "$stash_oid" > "$work/stash_oid.txt"; ts "stash_oid=$stash_oid"
git checkout -q --detach "$T" || { ts "checkout 失败"; git stash apply -q "$stash_oid"; b1 "checkout 失败"; }
git stash apply -q "$stash_oid"; rc=$?; ts "apply rc=$rc"
[ $rc = 0 ] || b1 "apply 非零"
git diff --check || b1 "diff --check"
[ -z "$(git ls-files -u)" ] || b1 "未合并索引"
git diff --cached --quiet || b1 "索引有暂存差异"
[ "$(git status --porcelain --untracked-files=all)" = " M $dirty" ] || b1 "状态不符"
[ -z "$(git diff --stat "$T" -- . ":(exclude)$dirty")" ] || b1 "其它文件有差异"
merged=$(sha256sum -- "$dirty" | cut -d' ' -f1); echo "$merged" > "$work/merged_sha.txt"; ts "merged_sha=$merged"
sg_stash_locate "$stash_oid"; rc=$?
case $rc in
  0) ts "stash 可定位" ;;
  1) b1 "stash 不在列表中" ;;
  *) ts "停止：stash 列表读取失败 rc=$rc（不当缺失处理，不进 B1，保持现场）"; exit 6 ;;
esac
ts "冒烟"
smoke "from pathlib import Path; p=Path('${dirty#src/backend/}'); compile(p.read_bytes(), str(p), 'exec')" || b1 "compile"
while IFS= read -r m; do
  [ -n "$m" ] || continue
  smoke "import $m" || b1 "import 失败（${m##*.}）"
done <<< "$mods"
csha=$(mount_sha); [ "$csha" = "$merged" ] || b1 "容器挂载 sha 不一致"
ts "P1–P4 完成 HEAD=$(git rev-parse HEAD)"
