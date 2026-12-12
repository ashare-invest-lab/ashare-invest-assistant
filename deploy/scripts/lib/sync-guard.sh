#!/usr/bin/env bash
# 本机同步执行守卫（SYNC-EXEC 8e99f0d6 复盘，reports/G-OPS-SYNC-8e99.md §补证 t994 / §r3-①）。
# 只提供函数，source 后使用；不连 docker、不写仓库。三项：
#   sg_smoke_modules BASE TARGET   从候选提交动态导出需冒烟导入的模块（不硬编码）
#   sg_stash_locate OID            先完整读取 stash 列表再判断：0=存在 1=Git 成功返回的列表中无匹配 2=读取失败
#   sg_restart_plan APPROVED -- PLANNED  第一次重启前一次性比对，越界即零重启
# 约定：调用方不在这些函数外层依赖 pipefail 结果做判断；在 set -e 下也只以返回码表达结果。
# 固定入口：deploy/scripts/sync-s1.sh（P1–P4）、deploy/scripts/sync-s2-restart.sh（P5/P6）。

# 判断 TARGET:path 是否为普通文件 blob：0=是 1=Git 成功返回且确实不存在/非 blob 2=查询出错或路径含换行
_sg_blob() {
  local out mode type
  case $2 in *$'\n'*) return 2 ;; esac
  out=$(git ls-tree "$1" -- "$2") || return 2
  [ -n "$out" ] || return 1
  read -r mode type _ <<< "$out"
  case $mode in 100644|100755) ;; *) return 1 ;; esac
  [ "$type" = blob ] && return 0
  return 1
}

# 输出 TARGET 中、相对 BASE 新增/修改/类型变化的 src/backend/app 下 Python 模块（点分名，每行一个）。
# 仓库根锚定、NUL 分隔；只列 TARGET 里确为文件的路径。返回：0 正常；2 git 失败；
# 3 SG_SMOKE_EXTRA 追加项不在 TARGET（或不在 src/backend/app 下）。
sg_smoke_modules() {
  local base=$1 target=$2 top path mod m rc
  local -a paths=() extra=()
  top=$(git rev-parse --show-toplevel 2>/dev/null) || return 2
  local tmp; tmp=$(mktemp) || return 2
  if ! git -C "$top" diff -z --no-renames --name-only --diff-filter=AMT "$base" "$target" -- \
      ':(glob)src/backend/app/**/*.py' ':(glob)src/backend/app/*.py' > "$tmp"; then
    rm -f "$tmp"; return 2
  fi
  while IFS= read -r -d '' path; do paths+=("$path"); done < "$tmp"
  rm -f "$tmp"
  read -r -a extra <<< "${SG_SMOKE_EXTRA:-}"
  for m in "${extra[@]}"; do
    [[ $m =~ ^app(\.[A-Za-z_][A-Za-z0-9_]*)*$ ]] || { echo "sg_smoke_modules: 追加项格式不对" >&2; return 3; }
    path="src/backend/${m//.//}.py"
    (cd "$top" && _sg_blob "$target" "$path"); rc=$?
    [ $rc = 2 ] && return 2
    [ $rc = 0 ] || { echo "sg_smoke_modules: $m 不在 $target" >&2; return 3; }
    paths+=("$path")
  done
  local -a mods=()
  for path in "${paths[@]}"; do
    (cd "$top" && _sg_blob "$target" "$path"); rc=$?
    [ $rc = 2 ] && return 2
    [ $rc = 0 ] || continue
    mod=${path#src/backend/}; mod=${mod%.py}; mod=${mod%/__init__}; mod=${mod//\//.}
    mods+=("$mod")
  done
  [ ${#mods[@]} -gt 0 ] || return 0
  local sorted
  sorted=$(printf '%s\n' "${mods[@]}" | sort -u) || return 2
  printf '%s\n' "$sorted"
}

# 0=OID 在 stash 列表中；1=Git 成功返回的列表中无匹配；2=列表读取失败或 OID 格式无效（不得当作缺失处理）。
sg_stash_locate() {
  local oid=$1 listing
  [[ $oid =~ ^[0-9a-f]{40}$ ]] || return 2
  if ! listing=$(git stash list --format='%H'); then
    return 2
  fi
  case $'\n'"$listing"$'\n' in
    *$'\n'"$oid"$'\n'*) return 0 ;;
    *) return 1 ;;
  esac
}

# 用法：sg_restart_plan "api ingest" -- api worker beat ingest
# 批准清单按字面服务名解析（不做通配展开）。计划里任何一项不在批准列表 → 打印「范围偏差」返回 9，调用方须零重启；
# 全部在内 → 按计划顺序逐个调用 ${SG_EXEC:-sg_exec_docker} <服务>，任一失败返回 4（已重启的不回滚，交调用方）。
sg_exec_docker() { docker restart -t 30 "aia-local-$1-1" >/dev/null; }
sg_restart_plan() {
  local s a ok
  local -a approved=() bad=()
  case $1 in *$'\n'*) echo "sg_restart_plan: 批准清单含换行，拒绝" >&2; return 9 ;; esac
  read -r -a approved <<< "$1"
  shift; [ "${1-}" = "--" ] && shift
  [ $# -gt 0 ] || { echo "sg_restart_plan: 计划清单为空" >&2; return 9; }
  for s in "$@"; do
    ok=0; for a in "${approved[@]}"; do [ "$a" = "$s" ] && ok=1; done
    [ $ok = 1 ] || bad+=("$s")
  done
  if [ ${#bad[@]} -gt 0 ]; then
    echo "范围偏差：${bad[*]} 不在批准列表 [${approved[*]}]，零重启" >&2
    return 9
  fi
  for s in "$@"; do "${SG_EXEC:-sg_exec_docker}" "$s" || return 4; done
  return 0
}
