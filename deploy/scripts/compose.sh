#!/usr/bin/env bash
# docker compose 包装：固定项目名、env 文件与叠加层。其余参数原样传给 docker compose。
#   deploy/scripts/compose.sh ps
#   deploy/scripts/compose.sh logs -f ingest
#   deploy/scripts/compose.sh down -v
# AIA_PROFILE=dev（默认，叠加 docker-compose.dev.yml = 麦蕊回放模式）| live（不叠加 dev；生产/live 要求 SESSION_COOKIE_SECURE=true）
#   deploy/scripts/compose.sh --resolve   # 只打印解析出的 项目名 / 卷前缀 / 后端镜像 / 密钥目录 及来源，不调用 docker
#   deploy/scripts/compose.sh --get NAME  # 只输出一个解析结果（COMPOSE_PROJECT_NAME|AIA_VOLUME_PREFIX|AIA_BACKEND_IMAGE|AIA_SECRETS_DIR）
#   deploy/scripts/compose.sh --print-overlay-files      # 只读打印层列表，缺 .env 时读 .env.example，不初始化，不调用 docker
# AIA_DAILY_AMOUNT_UNIT_FILE 以 shell 已设值优先（空串关闭），未设才读 .env。非空时整栈附加 amount-evidence 层。
# 证据路径无效、证据文件或覆盖层缺失时，任意位置的参数整体等于 up/start/restart/run/create/scale/watch 中的一个词即拒绝。
# 无匹配时告警继续（含 --print-overlay-files），覆盖层存在则仍附加。
#   deploy/scripts/compose.sh --existing-only {--forward-existing|--restore-existing} EPOCH SHA256 [--stack-cwd] [-f 原叠加文件] <固定命令>
#   限本机 dev 原栈，禁止补建、迁移和权限回退。摘要只核对身份，不能替代窗口、锁、停采与状态检查。
#   跨版本维护须先核定两脚本的版本和完整性，cd 到已核定运行树，按绝对路径调用固定工具并传 --stack-cwd。
#   17:06 单次维护在上述方向和摘要后只接受 s2-worker-recreate-1210，原三层与 S2 层由入口固定。
#
# 项目名与卷名的优先级（T-O03；多个工作树共用一个 compose 项目“aia”就是因为 shell 里导出的
# COMPOSE_PROJECT_NAME 盖过了 .env）：
#   COMPOSE_PROJECT_NAME：deploy/env/.env 的值 > 由工作树目录名派生的 aia-<目录名>；
#                         shell 里导出的 COMPOSE_PROJECT_NAME 一律不用（不一致时告警），并以 -p 显式传给 compose。
#   AIA_VOLUME_PREFIX   ：deploy/env/.env 的值 > 项目名；同样不认 shell。数据卷显式命名为 <前缀>_pgdata/_redisdata/_imports，
#                         改项目名时把前缀设成旧项目名即可沿用原有数据卷（不删卷、不迁数据）。
#   AIA_BACKEND_IMAGE   ：shell > .env > aia-backend:<项目名>（每个项目各自的镜像 tag，构建不会互相覆盖）。
#   AIA_SECRETS_DIR     ：deploy/env/.env 的值 > ${XDG_CONFIG_HOME:-~/.config}/aia/secrets/<卷前缀>（T-O09）；不认 shell。
#                         证书封装密钥（seal-keygen.sh 生成）放在仓库外，按数据卷前缀区分：密钥跟着它加密的数据走，
#                         同一份数据卷换项目名/工作树仍用同一把密钥。
#   其余变量按 docker compose 默认：shell 导出 > .env > compose 文件里的默认值。
# 评审 8cf9771 m3：先关掉继承来的 xtrace（bash -x / SHELLOPTS=xtrace），免得密钥或口令值被打到 stderr。
{ set +x; } 2>/dev/null
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tool_root="$ROOT"
PROFILE="${AIA_PROFILE:-dev}"
env_src=deploy/env/.env
existing=0
phase=
deny_existing() { echo "拒绝维护现有栈：$1" >&2; exit 2; }
check_age() {
  local now
  printf -v now '%(%s)T' -1
  (( epoch <= now && now - epoch < 30 )) || deny_existing "摘要超时或时钟不符"
}
if [ "${1-}" = --existing-only ]; then
  existing=1
  shift
  case "${1-}" in
    --forward-existing) phase=forward ;;
    --restore-existing) phase=restore ;;
    *) deny_existing "须指定维护方向并提供原卡摘要" ;;
  esac
  [[ ${2-} =~ ^[1-9][0-9]{9}$ && ${3-} =~ ^[0-9a-f]{64}$ ]] || deny_existing "缺少原卡摘要"
  epoch=$2
  expected_hash=$3
  check_age
  shift 3
  if [ "${1-}" = --stack-cwd ]; then
    ROOT="$(pwd -P)"
    shift
  fi
fi
for arg in "$@"; do
  case "$arg" in --existing-only*|--restore-existing*|--forward-existing*|--stack-cwd*) deny_existing "维护标志位置错误" ;; esac
done
ENV_FILE="$ROOT/deploy/env/.env"
ENV_EXAMPLE="$ROOT/deploy/env/.env.example"

# 只取元数据。realpath 要求路径各级均存在且没有符号链接。
file_stamp() {
  local file
  for file in "$@"; do
    [[ -f "$file" && -s "$file" && ! -L "$file" ]] || return 1
    [[ "$(realpath -e -- "$file" 2>/dev/null)" = "$file" ]] || return 1
    stat -c '%d:%i:%s:%f:%u:%g:%z' -- "$file" 2>/dev/null || return 1
  done
}

# T-O40 运行环境守卫：本机运行栈在 Docker Desktop + WSL 内，密钥目录由 $HOME 派生
# （通常 /root/.config/aia/secrets/<前缀>）。从 Windows Git Bash/MSYS/Cygwin 调用时
# $HOME 指向 Windows 用户目录，密钥目录会被解析到另一个位置，并可能生成与运行栈不匹配
# 的分角色口令文件（T-O39 已复现）。检测到即报错退出，且不创建/覆盖/删除任何文件。
case "$(uname -s 2>/dev/null)" in
  MINGW*|MSYS*|CYGWIN*|Windows_NT)
    echo "错误：compose.sh 必须在 WSL（Linux）内运行，不能在 Windows Git Bash/MSYS/Cygwin 下运行。" >&2
    echo "  原因：密钥目录由 \$HOME 派生，Windows 侧解析结果与运行栈实际使用的 WSL 密钥目录不一致，" >&2
    echo "        继续执行会生成与运行栈不匹配的分角色口令文件（T-O39 已复现）。" >&2
    echo "  请在 WSL（Linux）终端中进入本仓库后重新执行。" >&2
    exit 2
    ;;
esac

if [ "$existing" = 1 ]; then
  case "${1-}" in --get|--resolve|--print-overlay-files) deny_existing "查询请单独调用" ;; esac
  env_stamp="$(file_stamp "$ENV_FILE")" || deny_existing "缺少原配置或无法核实文件"
elif [[ "${1-}" = --get || "${1-}" = --resolve || "${1-}" = --print-overlay-files ]]; then
  if [[ ! -e "$ENV_FILE" && ! -L "$ENV_FILE" ]]; then
    ENV_FILE="$ENV_EXAMPLE"
    env_src=deploy/env/.env.example
  fi
  [[ -f "$ENV_FILE" && -r "$ENV_FILE" ]] || { echo "无法读取查询配置" >&2; exit 2; }
elif [ ! -f "$ENV_FILE" ]; then
  echo "未找到 deploy/env/.env，从 .env.example 生成（仅占位值，请按需修改）。" >&2
  cp "$ENV_EXAMPLE" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
fi

# 读取最后一个赋值，不 source、不做变量插值。直接赋给调用方的变量，保留路径末尾换行。
env_get() {
  local assignment='^[[:blank:]]*(export[[:blank:]]+)?([a-zA-Z_][a-zA-Z0-9_.-]*)[[:blank:]]*([=:])(.*)$'
  local double_quoted='^"(([^"\\]|\\.)*)"'
  local single_quoted="^'(([^'\\\\]|\\\\.)*)'"
  local escape='^([^\\]*)\\(.)(.*)$'
  local line name raw value quote pattern decoded char
  printf -v "$2" '%s' ''
  while IFS= read -r line || [[ -n "$line" ]]; do
    line=${line%$'\r'}
    [[ "$line" =~ $assignment ]] || continue
    name=${BASH_REMATCH[2]}
    raw=${BASH_REMATCH[4]}
    value=${raw#"${raw%%[![:blank:]]*}"}
    quote=${value:0:1}
    case "$quote" in
      '"') pattern=$double_quoted ;;
      "'") pattern=$single_quoted ;;
      *)
        [[ "$name" = "$1" ]] || continue
        raw=${raw%%[[:blank:]]\#*}
        raw=${raw#"${raw%%[![:blank:]]*}"}
        printf -v "$2" '%s' "${raw%"${raw##*[![:blank:]]}"}"
        continue ;;
    esac
    # 跨行引号里的 KEY=... 也是值的一部分。
    while [[ ! "$value" =~ $pattern ]]; do
      if ! IFS= read -r line && [[ -z "$line" ]]; then
        [[ "$name" != "$1" ]] && return 0
        echo "$1 的引号未闭合" >&2
        return 2
      fi
      value+=$'\n'"${line%$'\r'}"
    done
    [[ "$name" = "$1" ]] || continue
    value=${BASH_REMATCH[1]}
    decoded=''
    while [[ "$value" =~ $escape ]]; do
      decoded+=${BASH_REMATCH[1]}
      char=${BASH_REMATCH[2]}
      value=${BASH_REMATCH[3]}
      case "$quote$char" in
        "''"|'""'|'"\') decoded+=$char ;;
        '"n') decoded+=$'\n' ;;
        '"r') decoded+=$'\r' ;;
        '"t') decoded+=$'\t' ;;
        *) decoded+="\\$char" ;;
      esac
    done
    printf -v "$2" '%s' "$decoded$value"
  done < "$ENV_FILE"
  return 0
}
valid_name() { [[ "$1" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; }

shell_project="${COMPOSE_PROJECT_NAME-}"
shell_prefix="${AIA_VOLUME_PREFIX-}"
env_get COMPOSE_PROJECT_NAME project; project_src="$env_src"
if [ -z "$project" ]; then
  base="$(basename "$ROOT" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9_-' '-')"
  project="aia-${base%-}"; project_src="工作树目录名派生"
fi
valid_name "$project" || { echo "COMPOSE_PROJECT_NAME 不合法（只能小写字母/数字/-/_，字母或数字开头）" >&2; exit 2; }
env_get AIA_VOLUME_PREFIX prefix; prefix_src="$env_src"
[ -n "$prefix" ] || { prefix="$project"; prefix_src="= 项目名"; }
valid_name "$prefix" || { echo "AIA_VOLUME_PREFIX 不合法" >&2; exit 2; }
if [ -n "$shell_project" ] && [ "$shell_project" != "$project" ]; then
  echo "警告：忽略 shell 中导出的 COMPOSE_PROJECT_NAME，使用 $project_src。" >&2
fi
if [ -n "$shell_prefix" ] && [ "$shell_prefix" != "$prefix" ]; then
  echo "警告：忽略 shell 中导出的 AIA_VOLUME_PREFIX，使用 $prefix_src。" >&2
fi
export COMPOSE_PROJECT_NAME="$project" AIA_VOLUME_PREFIX="$prefix"
shell_secrets="${AIA_SECRETS_DIR-}"
env_get AIA_SECRETS_DIR secrets_dir; secrets_src="$env_src"
if [ -z "$secrets_dir" ]; then
  secrets_dir="${XDG_CONFIG_HOME:-$HOME/.config}/aia/secrets/$prefix"; secrets_src="按卷前缀派生"
fi
case "$secrets_dir" in /*) ;; *) echo "AIA_SECRETS_DIR 必须是绝对路径" >&2; exit 2 ;; esac
case "$secrets_dir/" in "$ROOT"/*) echo "AIA_SECRETS_DIR 不能在仓库里" >&2; exit 2 ;; esac
if [ -n "$shell_secrets" ] && [ "$shell_secrets" != "$secrets_dir" ]; then
  echo "警告：忽略 shell 中导出的 AIA_SECRETS_DIR，使用 $secrets_src。" >&2
fi
export AIA_SECRETS_DIR="$secrets_dir"
image_src="shell"
if [ -z "${AIA_BACKEND_IMAGE-}" ]; then
  env_get AIA_BACKEND_IMAGE AIA_BACKEND_IMAGE
  if [ -n "$AIA_BACKEND_IMAGE" ]; then image_src="$env_src"
  else image_src="项目名派生"; AIA_BACKEND_IMAGE="aia-backend:$project"; fi
  export AIA_BACKEND_IMAGE
fi
fe_src="shell"
if [ -z "${AIA_FRONTEND_IMAGE-}" ]; then
  env_get AIA_FRONTEND_IMAGE AIA_FRONTEND_IMAGE
  if [ -n "$AIA_FRONTEND_IMAGE" ]; then fe_src="$env_src"
  else fe_src="项目名派生"; AIA_FRONTEND_IMAGE="aia-frontend:$project"; fi
  export AIA_FRONTEND_IMAGE
fi

if [ "${1-}" = "--resolve" ]; then
  echo "compose 项目：$project（$project_src）；数据卷前缀：$prefix（$prefix_src）；后端镜像：$AIA_BACKEND_IMAGE（$image_src）；前端镜像：$AIA_FRONTEND_IMAGE（$fe_src）；密钥目录：$secrets_dir（$secrets_src）；profile：$PROFILE"
  exit 0
fi
if [ "${1-}" = "--get" ]; then
  case "${2-}" in
    COMPOSE_PROJECT_NAME|AIA_VOLUME_PREFIX|AIA_BACKEND_IMAGE|AIA_FRONTEND_IMAGE|AIA_SECRETS_DIR) printf '%s\n' "${!2}" ;;
    *) echo "--get 只支持 COMPOSE_PROJECT_NAME|AIA_VOLUME_PREFIX|AIA_BACKEND_IMAGE|AIA_FRONTEND_IMAGE|AIA_SECRETS_DIR" >&2; exit 2 ;;
  esac
  exit 0
fi

# 识别 app-master-key 检查和告警文本所用的子命令。
compose_subcmd() {
  local a skip=0
  for a in "$@"; do
    if [ "$skip" = 1 ]; then skip=0; continue; fi
    case "$a" in
      -f|--file|-p|--project-name|--profile|--env-file|--project-directory|--workdir|--ansi|--progress|--parallel) skip=1 ;;
      --file=*|--project-name=*|--profile=*|--env-file=*|--project-directory=*|--workdir=*|--ansi=*|--progress=*|--parallel=*|-f?*|-p?*) ;;
      --compatibility|--compatibility=*|--dry-run|--dry-run=*|--all-resources|--all-resources=*|--verbose|--no-ansi) ;;
      -*|*[[:space:]]*) return 0 ;;  # 未知选项可能带值，含空白的参数也无法识别为子命令。
      *) printf '%s' "$a"; return ;;
    esac
  done
}
nonstart_sub() {
  case "$1" in
    down|ps|logs|stop|kill|rm|exec|config|images|top|port|events|pause|unpause|ls|version|cp|wait|stats|attach) return 0 ;;
    *) return 1 ;;
  esac
}
if [[ "${1-}" = --print-overlay-files ]]; then
  sub=--print-overlay-files
else
  sub="$(compose_subcmd "$@")"
fi

# TB-25：amount-evidence 层给 api/worker 挂日线成交额单位证据文件。
AMOUNT_OVERRIDE="$ROOT/deploy/compose/docker-compose.amount-evidence.yml"

overlay_problem() {
  local path=$2 message arg
  if [[ "$path" = *[[:cntrl:]]* ]]; then printf -v path '%q' "$path"; fi
  printf -v message "$1" "$path"
  shift 2
  for arg in "$@"; do
    case "$arg" in
      up|start|restart|run|create|scale|watch)
        echo "$message" >&2
        exit 2 ;;
    esac
  done
  echo "警告：$message；继续执行${sub:+ $sub}。" >&2
}

# 按 Compose 的优先级解析：shell 已设置（含空串）优先，未设才读 .env。空串关闭。
# 将同一个非空值导出给 Compose，再在 base/dev 后追加 -f 路径。
OVERLAY_ARGS=()
resolve_overlays() {
  local unit_file="${AIA_DAILY_AMOUNT_UNIT_FILE-}"
  [ "${AIA_DAILY_AMOUNT_UNIT_FILE+x}" ] || env_get AIA_DAILY_AMOUNT_UNIT_FILE unit_file
  [ -n "$unit_file" ] || return 0
  export AIA_DAILY_AMOUNT_UNIT_FILE="$unit_file"
  if [[ "$unit_file" != /* ]]; then
    # 相对值也可能是误填的连接串，诊断只点名开关。
    overlay_problem "%s 必须是绝对路径" AIA_DAILY_AMOUNT_UNIT_FILE "$@"
  elif [ ! -f "$unit_file" ]; then
    overlay_problem "AIA_DAILY_AMOUNT_UNIT_FILE 指向的文件不存在：%s" "$unit_file" "$@"
  fi
  if [ -f "$AMOUNT_OVERRIDE" ]; then
    OVERLAY_ARGS=(-f "$AMOUNT_OVERRIDE")
  else
    overlay_problem "缺少覆盖层文件：%s" "$AMOUNT_OVERRIDE" "$@"
  fi
}
# 在调用 Docker 前校验开关。--existing-only 由固定维护命令和原栈标签校验层集合。
if [ "$existing" = 0 ]; then resolve_overlays "$@"; fi

# 只读自检：缺 .env 时读 .env.example。缺证据时，无匹配启动词才告警并继续打印层列表。
if [ "${1-}" = "--print-overlay-files" ]; then
  base_files=("$ROOT/deploy/compose/docker-compose.yml")
  case "$PROFILE" in
    dev) base_files+=("$ROOT/deploy/compose/docker-compose.dev.yml") ;;
    live) ;;
    *) echo "未知 AIA_PROFILE（可选 dev|live）" >&2; exit 2 ;;
  esac
  printf 'FILES=%s\n' "${base_files[*]}"
  printf 'OVERLAYS=%s\n' "${OVERLAY_ARGS[1]-}"
  exit 0
fi

# T-O40：运行栈一致性守卫。若已有运行中的 api 容器，且它挂载的 app_master_key 不在
# 本次解析的密钥目录下，说明 $HOME 与运行栈来源不一致；此时继续会在错误目录生成与
# 运行栈不匹配的分角色口令文件。直接报错，不创建/覆盖/删除任何文件（只读检查）。
if [ "$existing" = 1 ]; then
  # 限定参数形状，避免 -p / --env-file / -f 或任意 Compose 子命令改变对象。
  s2_root=/mnt/f/ashare-invest-assistant/.worktrees/main-live
  s2_amount=/mnt/f/workspace/team/reports/DESKTOP-REPORT108-1202/chief/formal-fullmarket-1204/desk/site-state-1204/report-money-inputs/release-after-bj/amount-evidence-env.compose.yml
  s2_d1=/mnt/f/workspace/team/runtime/d1-preflight/d1-override.yml
  s2_gate=/var/lib/aia-maintenance/s2-worker-1210
  s2_gate_uid=0
  extra=()
  if [ "${1-}" = -f ]; then
    [[ ${2-} = /* ]] || deny_existing "叠加文件须为绝对路径"
    extra=("$2")
    shift 2
  fi
  for arg in "$@"; do
    [[ -n "$arg" && "$arg" != *[[:space:]]* ]] || deny_existing "参数无效"
  done
  case "$*" in
    'config --images ingest'|'restart -t 30 api worker beat signal-rt ingest') target=backend ;;
    'config --images nginx'|'up -d --no-deps --pull never --no-build --force-recreate nginx')
      [[ ${#extra[@]} = 0 ]] || deny_existing "网页维护不叠加额外配置"
      target=frontend ;;
    s2-worker-recreate-1210)
      [[ "$#" = 1 && ${#extra[@]} = 0 && "$ROOT" = "$s2_root" ]] \
        || deny_existing "S2 维护只接受原运行树和固定命令"
      target=s2-worker ;;
    *) deny_existing "不支持的维护命令" ;;
  esac
  [[ "$project" = aia-local && "$PROFILE" = dev ]] || deny_existing "仅支持本机 dev 栈"
  [[ "$AIA_BACKEND_IMAGE" = "aia-backend:$project" && "$AIA_FRONTEND_IMAGE" = "aia-frontend:$project" ]] || deny_existing "镜像标签不符"
  action=$target
  if [[ "$1" = config ]]; then
    [[ "$phase" = forward ]] || deny_existing "复原仅限重启或恢复网页"
    action="query-$target"
  fi
  wd="$ROOT/deploy/compose"
  base="$wd/docker-compose.yml"
  dev="$wd/docker-compose.dev.yml"
  s2_layer="$wd/docker-compose.s2-tdx-client.yml"
  key="$secrets_dir/app_master_key"
  s2_files=()
  if [[ "$target" = s2-worker ]]; then
    [[ "$prefix" = aia-local ]] || deny_existing "S2 卷前缀不符"
    for dir in "${s2_gate%/*}" "$s2_gate"; do
      [[ "$(realpath -e -- "$dir" 2>/dev/null)" = "$dir" ]] \
        && [[ -d "$dir" && "$(stat -c '%u:%a' -- "$dir")" = "$s2_gate_uid:700" ]] \
        || deny_existing "S2 放行目录未受保护"
    done
    exec {s2_lock}<"$s2_gate"
    flock -n "$s2_lock" || deny_existing "另一项 S2 维护正在执行"
    s2_ready="$s2_gate/$phase.ready"
    s2_used="$s2_gate/$phase.used"
    [[ ! -e "$s2_gate/closed" && ! -L "$s2_gate/closed" ]] || deny_existing "S2 放行已撤回"
    [[ ! -e "$s2_used" && ! -L "$s2_used" ]] || deny_existing "S2 单次放行已消耗"
    if [[ "$phase" = restore ]]; then
      [[ -d "$s2_gate/forward.used" && ! -L "$s2_gate/forward.used" ]] \
        || deny_existing "S2 正向放行未使用"
    fi
    [[ "$(stat -c '%u:%a:%s' -- "$s2_ready" 2>/dev/null)" = "$s2_gate_uid:400:72" ]] \
      && file_stamp "$s2_ready" >/dev/null \
      && mapfile -t s2_approval < "$s2_ready" \
      && [[ ${#s2_approval[@]} = 1 && ${s2_approval[0]} =~ ^sha256:[0-9a-f]{64}$ ]] \
      || deny_existing "S2 缺少本方向的原镜像放行"
    s2_files=("$s2_amount")
    if [[ "$phase" = forward ]]; then s2_files+=("$s2_layer"); fi
    set -- up -d --no-deps --pull never --no-build --force-recreate worker
  fi
  required=("$ENV_FILE" "$base" "$dev" "${extra[@]}" "$key"
    "$secrets_dir"/db_password_{aia_api,aia_ingest,aia_maint} "${s2_files[@]}")
  if [[ "$target" = s2-worker ]]; then required+=("$s2_ready" "$s2_d1"); fi
  for file in "${required[@]}"; do
    [[ "$file" != *[[:cntrl:]\|,]* ]] || deny_existing "路径含分隔符"
  done
  original_files="$(file_stamp "${required[@]}")" || deny_existing "必需文件缺失或不可核实"
  [[ "${original_files%%$'\n'*}" = "$env_stamp" ]] || deny_existing "配置发生变化"
  if (( ${#extra[@]} )); then set -- -f "${extra[0]}" "$@"; fi

  # 比对项目的全部运行 ID 和按名称取得的元数据，转发前再重复一次。
  # Redis 可以保留自另一工作树，只验证数据服务的原项目、实例和卷，绝不重建它。
  stack_stamp() {
    local services=(api worker beat signal-rt ingest postgres redis nginx)
    local ids id svc row head layers original_layers app_layers original_extra mount tpl observed all_ids
    local worker_missing=0 worker_ids s2_worker_layers="$base,$dev,$s2_amount"
    local status image started tag=- digest records=()
    local names=() rows=() count=0
    if [[ "$target:$phase" = s2-worker:restore ]]; then
      worker_ids="$(docker ps -a --no-trunc --filter "label=com.docker.compose.project=$project" \
        --filter label=com.docker.compose.service=worker --format '{{.ID}}')" || return 1
      if [[ -z "$worker_ids" ]]; then worker_missing=1; fi
    fi
    for svc in "${services[@]}"; do
      if [[ "$svc:$worker_missing" != worker:1 ]]; then names+=("$project-$svc-1"); fi
    done
    # restart 也可能命中同名服务已停止的副本。只排除其他服务已退出的一次性作业。
    tpl='{{if or (ne .State "exited") (eq (.Label "com.docker.compose.service") "api" "ingest" "worker" "beat" "signal-rt" "nginx" "postgres" "redis")}}{{.ID}}{{end}}'
    ids="$(docker ps -a --no-trunc --filter "label=com.docker.compose.project=$project" --format "$tpl" | sed '/^$/d' | sort)" || return 1
    tpl='{{.Id}}|{{.Image}}|{{.State.StartedAt}}|{{.State.Status}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|'
    tpl+='{{index .Config.Labels "com.docker.compose.project.working_dir"}}|{{index .Config.Labels "com.docker.compose.project.environment_file"}}|{{index .Config.Labels "com.docker.compose.project.config_files"}}|'
    tpl+='{{range .Mounts}}{{if eq .Destination "/run/secrets/app_master_key"}}{{.Type}}:{{.RW}}:{{.Source}}|{{else if or (eq .Destination "/var/lib/postgresql/data") (eq .Destination "/data")}}{{.Type}}:{{.RW}}:{{.Destination}}:{{.Name}}|{{end}}{{end}}'
    if [[ "$target" = s2-worker ]]; then
      tpl+='{{if eq (index .Config.Labels "com.docker.compose.service") "worker"}}{{range .Mounts}}{{if eq .Destination "/run/aia/receipts"}}{{.Type}}:{{.RW}}:{{.Name}}|{{end}}{{end}}{{end}}'
      tpl+='{{range .Mounts}}{{if eq .Destination "/run/aia/s2-tdx-client"}}{{.Type}}:{{.RW}}:{{.Name}}|{{end}}{{end}}'
    fi
    observed="$(docker container inspect --format "$tpl" "${names[@]}")" || return 1
    mapfile -t rows <<< "$observed"
    [[ ${#rows[@]} = ${#names[@]} ]] || return 1
    for svc in "${services[@]}"; do
      if [[ "$svc:$worker_missing" = worker:1 ]]; then
        records+=("worker|missing|-|-")
        continue
      fi
      row=${rows[count++]}
      IFS='|' read -r id image started status _ <<< "$row"
      [[ "$id" =~ ^[0-9a-f]{64}$ && "$image" =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
      [[ "$started" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]+(\.[0-9]+)?Z$ ]] || return 1
      head="$id|$image|$started|$status|$project|$svc|"
      if [[ "$target" = s2-worker ]]; then
        [[ "$status" = running || ( "$phase:$svc" = restore:worker && ( "$status" = exited || "$status" = created ) ) ]] || return 1
      elif [[ "$svc" = postgres || "$svc" = redis ]]; then
        [[ "$status" = running ]] || return 1
      else
        [[ "$status" = running || ( "$phase" = restore && "$status" = exited ) ]] || return 1
        started=-
      fi
      records+=("$svc|$id|$image|$started")
      [[ "$row" = "$head"* ]] || return 1
      row=${row#"$head"}
      if [[ "$svc" = redis ]]; then
        row=${row#*|}; row=${row#*|}; row=${row#*|}
        [[ "$row" = "volume:true:/data:${prefix}_redisdata|" ]] || return 1
        continue
      fi
      head="$wd|$ENV_FILE|"
      [[ "$row" = "$head"* ]] || return 1
      row=${row#"$head"}
      layers=${row%%|*}
      if [[ "$target" = s2-worker ]]; then
        case "$svc" in
          api) [[ "$row" = "$base,$dev,$s2_d1,$s2_amount|bind:false:$key|" ]] || return 1 ;;
          ingest) [[ "$row" = "$base,$dev,$s2_d1|" ]] || return 1 ;;
          worker)
            [[ "$image" = "${s2_approval[0]}" ]] || return 1
            if [[ "$phase" = restore && "$layers" = "$s2_worker_layers,$s2_layer" ]]; then
              [[ "$row" = "$layers|bind:false:$key|volume:false:aia-local_aia_receipts|volume:false:aia-local_s2_tdx_client|" ]] || return 1
            else
              [[ "$row" = "$s2_worker_layers|bind:false:$key|volume:false:aia-local_aia_receipts|" ]] || return 1
            fi ;;
          postgres) [[ "$row" = "$base,$dev|volume:true:/var/lib/postgresql/data:${prefix}_pgdata|" ]] || return 1 ;;
          *) [[ "$row" = "$base,$dev|" ]] || return 1 ;;
        esac
        continue
      fi
      # The S2 worker can retain its reviewed layer after the one-shot gate is withdrawn.
      if [[ "$ROOT:$svc" = "$s2_root:worker" ]] && \
        [[ "$row" = "$s2_worker_layers|bind:false:$key|" || "$row" = "$s2_worker_layers,$s2_layer|bind:false:$key|" ]]; then
        continue
      fi
      # Compose 给每个新容器标记整套配置文件；只接受一次精确的末尾覆盖层。
      original_layers=${layers%",$AMOUNT_OVERRIDE"}
      if [[ "$ROOT:$svc" = "$s2_root:api" && "$original_layers" = "$base,$dev,$s2_d1,$s2_amount" ]]; then
        original_layers="$base,$dev,$s2_d1"
      fi
      [[ ",$original_layers," != *",$AMOUNT_OVERRIDE,"* ]] || return 1
      if [[ "$svc" = api ]]; then
        app_layers="$base,$dev"
        if [[ "$target" = frontend && "$original_layers" = "$app_layers,/"* ]]; then
          original_extra=${original_layers#"$app_layers,"}
          [[ "$original_extra" != *,* ]] || return 1
          app_layers="$original_layers"
        elif (( ${#extra[@]} )) && [[ "${extra[0]}" = "$AMOUNT_OVERRIDE" ]]; then
          [[ "$layers" != "$original_layers" ]] || return 1
        elif (( ${#extra[@]} )); then
          app_layers+=",${extra[0]}"
        fi
      fi
      case "$svc" in
        api|ingest) [[ "$original_layers" = "$app_layers" ]] || return 1 ;;
        *) [[ "$original_layers" = "$base,$dev" ]] || return 1 ;;
      esac
      case "$svc" in
        api|worker) mount="bind:false:$key|" ;;
        postgres) mount="volume:true:/var/lib/postgresql/data:${prefix}_pgdata|" ;;
        *) mount="" ;;
      esac
      [[ "$row" = "$layers|$mount" ]] || return 1
    done
    all_ids="$(cut -d '|' -f 1 <<< "$observed" | sort)" || return 1
    [[ "$ids" = "$all_ids" && "$ids" = "$(uniq <<< "$all_ids")" ]] || return 1
    if [[ "$target" = s2-worker ]]; then
      tag="$(docker image inspect -f '{{.Id}}' "$AIA_BACKEND_IMAGE")" || return 1
      [[ "$tag" = "${s2_approval[0]}" ]] || return 1
    elif [[ "$phase" = forward || "$target" = frontend ]]; then
      tag="$(docker image inspect -f '{{.Id}}' "$AIA_FRONTEND_IMAGE")" || return 1
      [[ "$tag" =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
    fi
    # 卡按上述固定顺序取 apps.before、db.before、nginx.before 或已核定的 forward_front。
    # 首行绑定方向、时间、动作、项目及卡定的前端标签镜像 ID（复原后端为 -）。逐行 LF，含末尾。
    # 本入口只比较，不得以现场采样充当原值。示例见 test_compose_existing.py。
    digest="$(printf '%s\n' "$phase-v1|$epoch|$action|$project|$tag" "${records[@]}" | sha256sum)" || return 1
    [[ "${digest%% *}" = "$expected_hash" ]] || return 1
    printf '%s' "$observed"
  }
  original_stack="$(stack_stamp 2>/dev/null)" || deny_existing "无法确认原栈、配置来源或只读挂载"
  export COMPOSE_REMOVE_ORPHANS=false
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  running_key="$(docker inspect "${project}-api-1" --format '{{range .Mounts}}{{if eq .Destination "/run/secrets/app_master_key"}}{{.Source}}{{end}}{{end}}' 2>/dev/null || true)"
  if [ -n "$running_key" ] && [ "$(dirname "$running_key")" != "$secrets_dir" ]; then
    echo "错误：本次解析的密钥目录与运行中栈的来源不一致，已停止（未写任何文件）。" >&2
    echo "  请在运行栈所属环境（通常是 WSL/root）内执行 compose.sh。" >&2
    exit 2
  fi
fi

# 分库角色口令（T-O10）：api/ingest 的 DATABASE_URL 用 aia_api/aia_ingest，口令只存在 $AIA_SECRETS_DIR（600），
# 缺失时生成（从不覆盖），读出后导出给 compose 插值；不写 .env、不打印。
# aia_maint（T-O11）只挂给 db-roles 与 maint-cli，不导出给插值；新生成时属主改成容器用户（maint-cli 以它运行）。
if [ "$existing" = 0 ]; then
  for role in aia_api aia_ingest aia_maint; do
    [ -e "$secrets_dir/db_password_$role" ] \
      || AIA_MAINT_PW_OWNER="${AIA_APP_UID:-10001}" "$ROOT/deploy/scripts/db-role-passwords.sh" "$secrets_dir" >&2
  done
fi
AIA_DB_API_PASSWORD="$(tr -d '\n' < "$secrets_dir/db_password_aia_api")"
AIA_DB_INGEST_PASSWORD="$(tr -d '\n' < "$secrets_dir/db_password_aia_ingest")"
[[ "$AIA_DB_API_PASSWORD" =~ ^[0-9a-f]{16,}$ && "$AIA_DB_INGEST_PASSWORD" =~ ^[0-9a-f]{16,}$ ]] \
  || { echo "db_password_aia_{api,ingest} 格式不对（应为十六进制，见 db-role-passwords.sh）" >&2; exit 2; }
export AIA_DB_API_PASSWORD AIA_DB_INGEST_PASSWORD

# daemon 没起来（机器重启后）或 docker.sock ACL 丢失（dockerd 被别处重启）时，自动修复一次（T-O08）。
if [ "$existing" = 0 ] && ! docker info >/dev/null 2>&1 && [ "$(cat /proc/1/comm 2>/dev/null)" != "systemd" ] \
   && command -v dockerd >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
  "$ROOT/deploy/scripts/start-dockerd.sh" >&2 || true
fi

if docker info >/dev/null 2>&1; then
  DOCKER=(docker)
elif [ "$existing" = 0 ] && sudo -n docker info >/dev/null 2>&1; then
  DOCKER=(sudo -n docker)
else
  echo "无法访问 Docker daemon：请先运行 deploy/scripts/start-dockerd.sh，或把当前用户加入 docker 组。" >&2
  exit 1
fi

# APP_MASTER_KEY（T-O11；评审 M1）：只走 secret 文件 $AIA_SECRETS_DIR/app_master_key（600，属主容器用户），从不覆盖。
# compose 不再从 .env 插值它。每次调用都由 app-master-key-ensure.sh 按 plan“升级约束”①–④ 判定（M1/M2）：
# 文件在 → 用（旧 .env / 环境里有不一致的值 → 拒绝）；文件缺、旧值在 → 迁移（不删 .env 那一行，提示人删）；
# 都没有且库里有数据 / 无法确认 → 拒绝（退出 3）；只有全新部署才生成。绝不悄悄换主密钥。
# 评审 75c233b m2 / 8cf9771 n1：子命令按“不启动容器”的白名单分级——白名单里的（ps/logs/config/down/stop 等）只告警，
# 以检查模式运行（不迁移、不生成），免得 .env 与文件不一致时连 down.sh 都被挡住；白名单以外一律强制（拒绝即退出），
# 包括 up/run/create/start/restart/watch/scale、认不出的名字、取不到子命令，以及 compose 将来新增的子命令。
if [ "${existing:-0}" = 1 ]; then
  # 额外参数可让不支持维护模式的旧版校验器在解析参数时就拒绝。
  "$tool_root/deploy/scripts/app-master-key-ensure.sh" --existing-only "$secrets_dir" "$ENV_FILE" "$prefix" 2>/dev/null \
    || deny_existing "已有主文件验证失败"
  now="$(stack_stamp 2>/dev/null)" || deny_existing "无法复核原栈"
  [[ "$now" = "$original_stack" ]] || deny_existing "服务或挂载发生变化"
  now="$(file_stamp "${required[@]}")" || deny_existing "必需文件已不可核实"
  [[ "$now" = "$original_files" ]] || deny_existing "必需文件发生变化"
elif nonstart_sub "$sub"; then
  rc=0
  AIA_KEYCHECK_ONLY=1 AIA_DOCKER="${DOCKER[*]}" "$ROOT/deploy/scripts/app-master-key-ensure.sh" "$secrets_dir" "$ENV_FILE" "$prefix" >&2 || rc=$?
  [ "$rc" = 0 ] || echo "警告：app_master_key 检查未通过（退出码 $rc，原因见上）；“$sub” 不启动容器，继续执行；up/run/create/start/restart 等会被拒绝。" >&2
else
  AIA_DOCKER="${DOCKER[*]}" "$ROOT/deploy/scripts/app-master-key-ensure.sh" "$secrets_dir" "$ENV_FILE" "$prefix" >&2 || exit $?
fi

FILES=(-f "$ROOT/deploy/compose/docker-compose.yml")
case "$PROFILE" in
  dev)  FILES+=(-f "$ROOT/deploy/compose/docker-compose.dev.yml") ;;
  live) ;;
  *) echo "未知 AIA_PROFILE（可选 dev|live）" >&2; exit 2 ;;
esac

if [[ "$existing" = 1 ]]; then
  check_age
  if [[ "$target" = s2-worker ]]; then
    for file in "${s2_files[@]}"; do FILES+=(-f "$file"); done
    # Consume the permit before Docker. An interrupted or failed invocation cannot be retried.
    [[ ! -e "$s2_gate/closed" && ! -L "$s2_gate/closed" ]] || deny_existing "S2 放行已撤回"
    mkdir -m 0700 -- "$s2_used" || deny_existing "无法消耗 S2 单次放行"
  fi
fi
# 覆盖层（OVERLAY_ARGS，-f 对）追加在 base/dev 之后；--existing-only 时为空（只用调用方给的 -f 原叠加文件）。
exec "${DOCKER[@]}" compose -p "$project" --project-directory "$ROOT/deploy/compose" --env-file "$ENV_FILE" "${FILES[@]}" "${OVERLAY_ARGS[@]}" "$@"
