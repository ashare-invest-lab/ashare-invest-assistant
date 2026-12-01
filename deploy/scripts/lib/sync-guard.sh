#!/usr/bin/env bash
# 本机同步执行守卫（SYNC-EXEC 8e99f0d6 复盘，reports/G-OPS-SYNC-8e99.md §补证 t994）。
# 只提供函数，source 后使用；不连 docker、不写仓库。三项：
#   sg_smoke_modules BASE TARGET   从候选提交动态导出需冒烟导入的模块（不硬编码）
#   sg_stash_locate OID            先完整读取 stash 列表再判断：0=存在 1=缺失 2=读取失败
#   sg_restart_plan APPROVED -- PLANNED  第一次重启前一次性比对，越界即零重启
# 约定：调用方不在这些函数外层依赖 pipefail 结果做判断。

# 输出 TARGET 中、相对 BASE 新增或修改的 src/backend/app 下 Python 模块（点分名，每行一个），
# 只列 TARGET 里确实存在的文件；git 失败返回 2。可用 SG_SMOKE_EXTRA 追加（同样须存在于 TARGET，否则返回 3）。
sg_smoke_modules() {
  local base=$1 target=$2 list path mod m
  list=$(git diff --no-renames --name-only --diff-filter=AM "$base" "$target" -- 'src/backend/app/**.py' 'src/backend/app/*.py') || return 2
  for m in ${SG_SMOKE_EXTRA:-}; do
    path="src/backend/${m//.//}.py"
    git cat-file -e "$target:$path" 2>/dev/null || { echo "sg_smoke_modules: $m 不在 $target" >&2; return 3; }
    list+=$'\n'"$path"
  done
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    git cat-file -e "$target:$path" 2>/dev/null || continue
    mod=${path#src/backend/}; mod=${mod%.py}; mod=${mod%/__init__}; mod=${mod//\//.}
    printf '%s\n' "$mod"
  done <<< "$list" | sort -u
}

# 0=OID 在 stash 列表中；1=不在；2=列表读取失败（不得当作缺失处理）。
sg_stash_locate() {
  local oid=$1 listing rc
  [[ $oid =~ ^[0-9a-f]{40}$ ]] || return 2
  listing=$(git stash list --format='%H') ; rc=$?
  [ "$rc" = 0 ] || return 2
  case $'\n'"$listing"$'\n' in
    *$'\n'"$oid"$'\n'*) return 0 ;;
    *) return 1 ;;
  esac
}

# 用法：sg_restart_plan "api ingest" -- api worker beat ingest
# 计划清单里任何一项不在批准列表 → 打印「范围偏差」返回 9，调用方须零重启；
# 全部在内 → 按计划顺序逐个调用 ${SG_EXEC:-sg_exec_docker} <服务>，任一失败返回 4（已重启的不回滚，交调用方）。
sg_exec_docker() { docker restart -t 30 "aia-local-$1-1" >/dev/null; }
sg_restart_plan() {
  local approved=$1 s a ok bad=()
  shift; [ "${1-}" = "--" ] && shift
  [ $# -gt 0 ] || { echo "sg_restart_plan: 计划清单为空" >&2; return 9; }
  for s in "$@"; do
    ok=0; for a in $approved; do [ "$a" = "$s" ] && ok=1; done
    [ $ok = 1 ] || bad+=("$s")
  done
  if [ ${#bad[@]} -gt 0 ]; then
    echo "范围偏差：${bad[*]} 不在批准列表 [$approved]，零重启" >&2
    return 9
  fi
  for s in "$@"; do "${SG_EXEC:-sg_exec_docker}" "$s" || return 4; done
}
