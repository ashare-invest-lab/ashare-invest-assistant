#!/bin/bash
# 自动合并队列（编排者 11-14，用户 t1130u：DS 不该干等审合）。每 3 分钟一轮，无模型参与。
# 条件：当前 head 获白名单「可合入 @短哈希」批准；净增 >800 时记录审查提醒；base=main；每个检查名至少一次 SUCCESS 且无在跑（push 全历史扫描红已裁定豁免）；
# 11-23 02:58 MST：同名检查里被取消的旧运行，只要有一次成功就不算失败（#468 被卡）。
# 11-23 09:50 MST：已取消运行留下的未展开矩阵名（like-backend-shard-${{ matrix.shard }}）不计入检查名。
# 无敏感路径；main 最新 CI 已完成且绿、且对应当前 main。一次只合一个，合完等 main CI 跑完再合下一个。
export TZ=America/Denver

RT="${MQ_RT:-/workspace/team/runtime}"
mkdir -p "$RT"
L="$RT/mergeq.log"
HB="$RT/mergeq.heartbeat"
MF="$RT/mergeq.mainfix"
GH_TIMEOUT="${MQ_GH_TIMEOUT:-90}"
MQ_SLEEP="${MQ_SLEEP:-180}"
MQ_ONCE="${MQ_ONCE:-0}"
WAIT_LOG_MIN="${MQ_WAIT_LOG_MIN:-30}"
GAP_WARN="${MQ_GAP_WARN:-300}"
DEPENDENCY_COMPARE_BUDGET="${MQ_DEPENDENCY_COMPARE_BUDGET:-90}"
WAKE_PENDING="$RT/mergeq.wake.pending"
WAKE_FIFO="$RT/mergeq.wake.fifo"

# A local status observer invokes --wake with the resident's MQ_RT after a change.
# The directory is the pending bit. The FIFO only interrupts an idle wait.
if [ "${1:-}" = --wake ]; then
  [ "$#" -eq 1 ] || exit 2
  if mkdir "$WAKE_PENDING" 2>/dev/null; then
    if [ -p "$WAKE_FIFO" ] && [ ! -L "$WAKE_FIFO" ]; then
      timeout 1 bash -c 'printf "\n" >"$1"' bash "$WAKE_FIFO" || true
    fi
  elif [ ! -d "$WAKE_PENDING" ]; then
    exit 1
  fi
  exit 0
fi

exec 9>"$RT/mergeq.lock"
if ! flock -n 9; then
  printf '%s 已有实例，退出\n' "$(date '+%F %T')" >>"$L"
  exit 0
fi

wake_fd=""
if [ "$MQ_ONCE" != 1 ]; then
  if [ ! -e "$WAKE_FIFO" ]; then mkfifo -m 600 "$WAKE_FIFO" 2>/dev/null || true; fi
  if [ -p "$WAKE_FIFO" ] && [ ! -L "$WAKE_FIFO" ]; then
    exec {wake_fd}<>"$WAKE_FIFO" || wake_fd=""
  fi
fi

GH_REPO="${GH_REPO:?请通过环境变量 GH_REPO 指定仓库}"
R="$GH_REPO"
last=""
wait_since=0
wait_last_log=0
hb_stage=""
hb_since=0
declare -A last_skip_reason
BAD='(\.env|secret|cred|\.key$|\.pem$|\.p12$|\.csv$|\.xlsx?$|broker_statement|holding|licen[cs]e.*\.(json|ya?ml)$)'

is_timeout_rc(){ [ "$1" -eq 124 ] || [ "$1" -eq 137 ]; }

log_gh_result(){
  local stage="$1" rc="$2" errf="$3" errline suffix=""
  if is_timeout_rc "$rc"; then
    printf '%s GH-TIMEOUT %s rc=%s\n' "$(date '+%F %T')" "$stage" "$rc" >>"$L"
  elif [ "$rc" -ne 0 ] && ! { [ "$rc" -eq 1 ] && [[ "$stage" == 合并门禁* ]]; }; then
    # 门禁 rc=1 是正常拒绝（merge-approved.sh deny），不记 GH-FAIL
    errline=$(sed -n '1p' "$errf" 2>/dev/null | tr -d '\r\n' | cut -c1-200)
    [ -n "$errline" ] && suffix=" $errline"
    printf '%s GH-FAIL %s rc=%s%s\n' "$(date '+%F %T')" "$stage" "$rc" "$suffix" >>"$L"
  fi
}

run_with_gh_result(){
  local stage="$1"; shift
  local errf rc
  errf=$(mktemp "${TMPDIR:-/tmp}/mergeq-gh.XXXXXX")
  "$@" 2>"$errf"
  rc=$?
  log_gh_result "$stage" "$rc" "$errf"
  rm -f "$errf"
  return "$rc"
}

run_timed(){
  local stage="$1"; shift
  run_with_gh_result "$stage" timeout -k 10 "$GH_TIMEOUT" "$@"
}

run_timed_log(){
  local stage="$1"; shift
  local errf rc
  errf=$(mktemp "${TMPDIR:-/tmp}/mergeq-gh.XXXXXX")
  timeout -k 10 "$GH_TIMEOUT" "$@" 2>"$errf"
  rc=$?
  cat "$errf" >>"$L"
  log_gh_result "$stage" "$rc" "$errf"
  rm -f "$errf"
  return "$rc"
}

hb(){
  local stage="$1"; local explanation="${2:-}"; local now
  now=$(date +%s)
  if [ "$stage" != "$hb_stage" ]; then
    hb_stage="$stage"
    hb_since="$now"
  fi
  printf '%s pid=%s 阶段=%s 说明=%s 开始于=%s\n' \
    "$(date '+%F %T')" "$$" "$stage" "$explanation" "$hb_since" >"$HB"
}

note(){
  local reason="$1" now elapsed mins
  now=$(date +%s)
  if [ "$reason" != "$last" ]; then
    printf '%s 状态：%s\n' "$(date '+%F %T')" "$reason" >>"$L"
    last="$reason"
    wait_since="$now"
    wait_last_log="$now"
  else
    elapsed=$((now - wait_since))
    if [ "$elapsed" -ge $((WAIT_LOG_MIN * 60)) ] && [ $((now - wait_last_log)) -ge 1800 ]; then
      mins=$((elapsed / 60))
      printf '%s 仍在：%s（已 %s 分钟）\n' "$(date '+%F %T')" "$reason" "$mins" >>"$L"
      wait_last_log="$now"
    fi
  fi
}

skip_pr(){
  local n="$1" reason="$2"
  skipped="$skipped #$n"
  if [ "$reason" != "${last_skip_reason[$n]:-}" ]; then
    printf '%s #%s 跳过：%s\n' "$(date '+%F %T')" "$n" "$reason" >>"$L"
    last_skip_reason[$n]="$reason"
  fi
}

# 返回 0 表示包含，1 表示不包含，2 表示无法判定。
compare_ancestor(){
  local base="${1,,}" head="${2,,}" key response merge_base started rc=2
  if ! [[ "$base" =~ ^[0-9a-f]{40}$ && "$head" =~ ^[0-9a-f]{40}$ ]]; then return 2; fi
  if [ "$base" = "$head" ]; then return 0; fi
  key="$base...$head"
  if [ -n "${dependency_compare_cache[$key]:-}" ]; then
    return "${dependency_compare_cache[$key]}"
  fi
  if [ "$dependency_compare_remaining" -le 0 ]; then return 2; fi

  # 单次超时留在同一进程组，整轮预算耗尽时可终止整个只读请求。
  started=$SECONDS
  if response=$(run_with_gh_result "依赖比较 #$3 -> #$4" \
      timeout -s KILL "${dependency_compare_remaining}s" \
      timeout --foreground -k 10 "$GH_TIMEOUT" gh api "repos/$R/compare/$key") &&
     merge_base=$(jq -ser --arg base "$base" '
      def full_sha: type == "string" and test("\\A[0-9a-fA-F]{40}\\z");
      select(length == 1) | .[0]
      | select((.base_commit.sha | full_sha) and (.merge_base_commit.sha | full_sha))
      | select((.base_commit.sha | ascii_downcase) == $base)
      | .merge_base_commit.sha | ascii_downcase' <<<"$response" 2>/dev/null); then
    rc=1
    [ "$merge_base" = "$base" ] && rc=0
  fi
  # SECONDS 以整秒计，向上扣减，快速请求也计入预算。
  dependency_compare_remaining=$((dependency_compare_remaining - (SECONDS - started + 1)))
  dependency_compare_cache[$key]=$rc
  return "$rc"
}

dependency_skip_reason(){
  local failed unknown="" rc
  dependency_reason=""
  for failed in "${failed_prs[@]}"; do
    compare_ancestor "${failed_sha[$failed]}" "$1" "$failed" "$2"
    rc=$?
    if [ "$rc" -eq 0 ]; then
      compare_ancestor "${failed_sha[$failed]}" "$main" "$failed" "$2"
      case $? in
        0) rc=1 ;;
        1) dependency_reason="依赖 #$failed merge 失败"; return ;;
        2) rc=2 ;;
      esac
    fi
    if [ "$rc" -eq 2 ] && [ -z "$unknown" ]; then unknown="$failed"; fi
  done
  if [ -n "$unknown" ]; then dependency_reason="无法确认是否依赖 #$unknown"; fi
}

end_round(){
  local stage="${1:-sleep}" explanation="${2:-}";
  hb "$stage" "$explanation"
  if [ "$MQ_ONCE" = 1 ]; then
    sleep "$MQ_SLEEP"
    exit 0
  fi
  if [ -z "$wake_fd" ]; then
    sleep "$MQ_SLEEP"
    return
  fi
  local deadline=$((SECONDS + MQ_SLEEP)) remaining
  while [ ! -d "$WAKE_PENDING" ]; do
    remaining=$((deadline - SECONDS))
    [ "$remaining" -gt 0 ] || return 0
    # A delayed FIFO write may belong to a bit an earlier round already consumed.
    IFS= read -r -t "$remaining" -u "$wake_fd" _ || return 0
  done
}

previous_round=0
while true; do
  round_start=$(date +%s)
  if [ "$previous_round" -gt 0 ]; then
    gap=$((round_start - previous_round))
    if [ "$gap" -gt $((MQ_SLEEP + GAP_WARN)) ]; then
      printf '%s GAP 上一轮 %s 到本轮 %s 间隔 %s 秒（进程被挂起或阻塞）\n' \
        "$(date '+%F %T')" "$(date -d "@$previous_round" '+%F %T')" \
        "$(date -d "@$round_start" '+%F %T')" "$gap" >>"$L"
    fi
  fi
  previous_round="$round_start"
  hb "轮开始" "轮开始=$round_start"
  if [ -f "$RT/mergeq.STOP" ]; then
    printf '%s STOP\n' "$(date '+%F %T')" >>"$L"
    exit 0
  fi
  # A notification arriving during this round leaves the bit set for the next round.
  if [ -n "$wake_fd" ] && [ -d "$WAKE_PENDING" ] && ! rmdir "$WAKE_PENDING" 2>/dev/null; then
    printf '%s WAKE 不可用，恢复定时检查\n' "$(date '+%F %T')" >>"$L"
    exec {wake_fd}>&-
    wake_fd=""
  fi

  hb "取 main" "仓库=$R"
  main=$(run_timed "取 main" gh api "repos/$R/commits/main" -q .sha)
  rc=$?
  if is_timeout_rc "$rc"; then
    end_round "sleep" "GH-TIMEOUT 取 main"
    continue
  fi
  if [ "$rc" -ne 0 ]; then
    end_round "sleep" "GH-FAIL 取 main rc=$rc"
    continue
  fi
  if ! [[ "$main" =~ ^[0-9a-fA-F]{40}$ ]]; then
    printf '%s GH-FAIL 取 main rc=0 空/无效\n' "$(date '+%F %T')" >>"$L"
    end_round "sleep" "GH-FAIL 取 main rc=0"
    continue
  fi

  hb "取 run" "main=${main:0:7}"
  run=$(run_timed "取 run" gh run list -R "$R" --branch main --workflow ci --limit 1 --json headSha,status,conclusion -q '.[0]|.headSha+" "+.status+" "+(.conclusion//"")')
  rc=$?
  if is_timeout_rc "$rc"; then
    end_round "sleep" "GH-TIMEOUT 取 run"
    continue
  fi
  if [ "$rc" -ne 0 ]; then
    end_round "sleep" "GH-FAIL 取 run rc=$rc"
    continue
  fi

  fixonly=0
  if [ "$run" != "$main completed success" ]; then
    if [[ "$run" == "$main completed "* ]]; then
      fixonly=1
      note "main CI 红（$run），只放行修主线单"
    else
      note "等 main CI（main=${main:0:7} run=${run:-取不到}）"
      end_round "等 main CI" "main=${main:0:7} run=${run:-取不到}"
      continue
    fi
  fi

  hb "列 PR" "main=${main:0:7}"
  open_raw=$(run_timed "列 PR" gh pr list -R "$R" --state open --base main --limit 50 --json number -q '.[].number')
  rc=$?
  if is_timeout_rc "$rc"; then
    end_round "sleep" "GH-TIMEOUT 列 PR"
    continue
  fi
  if [ "$rc" -ne 0 ]; then
    end_round "sleep" "GH-FAIL 列 PR rc=$rc"
    continue
  fi
  open=$(printf '%s\n' "$open_raw" | sort -n)

  # 优先表（编排者 11-15）：runtime/mergeq.priority 每行一个 PR 号，排在最前；其余按号升序
  pri=$( [ -f "$RT/mergeq.priority" ] && grep -Eo '^[0-9]+' "$RT/mergeq.priority" | while read -r p; do echo "$open" | grep -qx "$p" && echo "$p"; done )
  merged=0
  round_abort=0
  round_abort_kind=""
  round_abort_stage=""
  skipped=""
  failed_prs=()
  declare -A failed_sha=() failed_head=() dependency_compare_cache=()
  dependency_compare_remaining=$DEPENDENCY_COMPARE_BUDGET
  for n in $pri $(echo "$open" | grep -vxF -f <(echo "${pri:-__none__}")); do
    if [ -n "${failed_sha[$n]+x}" ]; then continue; fi
    hb "检查 PR #$n" "main=${main:0:7}"
    view_stage="检查 PR #$n"
    view_args=(gh pr view "$n" -R "$R" --json headRefOid,headRefName,baseRefName,isCrossRepository,isDraft,comments,statusCheckRollup,files,mergeable)
    j=$(run_timed "$view_stage" "${view_args[@]}")
    rc=$?
    if is_timeout_rc "$rc"; then
      round_abort=1
      round_abort_kind="GH-TIMEOUT"
      round_abort_stage="$view_stage"
      break
    fi
    if [ "$rc" -ne 0 ]; then
      round_abort=1
      round_abort_kind="GH-FAIL"
      round_abort_stage="$view_stage"
      break
    fi
    if [ "$fixonly" = 1 ] && ! { echo "$j" | jq -r .headRefName | grep -qi 'main-fix' || grep -qx "$n" "$MF" 2>/dev/null; }; then continue; fi
    if jq -e '.mergeable == "UNKNOWN"' <<<"$j" >/dev/null 2>&1; then
      sleep "${MQ_UNKNOWN_RETRY_SLEEP:-5}"
      view_stage="重查 PR #$n"
      j=$(run_timed "$view_stage" "${view_args[@]}")
      rc=$?
      if is_timeout_rc "$rc"; then
        round_abort=1
        round_abort_kind="GH-TIMEOUT"
        round_abort_stage="$view_stage"
        break
      fi
      if [ "$rc" -ne 0 ]; then
        round_abort=1
        round_abort_kind="GH-FAIL"
        round_abort_stage="$view_stage"
        break
      fi
    fi
    # A cancelled CI run can leave its final summary job marked FAILURE.
    ci_history='null'
    if jq -e '.isDraft == false and .baseRefName == "main" and any(.statusCheckRollup[];
        .name == "main-pr-ci-complete" and .conclusion == "FAILURE")' <<<"$j" >/dev/null; then
      head=$(jq -r .headRefOid <<<"$j")
      if [[ "$head" =~ ^[0-9a-fA-F]{40}$ ]]; then
        ci_history=$(run_timed "核取消 CI #$n" gh api "repos/$R/actions/workflows/ci.yml/runs?event=pull_request&head_sha=$head&per_page=100" |
          jq -ce --arg head "$head" --arg repo "$R" --argjson pr "$n" '
            def started: (if .run_attempt > 1 then .run_started_at else .created_at end) | fromdateiso8601;
            select(.total_count == (.workflow_runs | length)) | .workflow_runs |
            map(select(.event == "pull_request" and .path == ".github/workflows/ci.yml" and
              .repository.full_name == $repo and .head_repository.full_name == $repo and .head_sha == $head and
              [.pull_requests[] | [.number,.head.sha,.base.ref]] == [[$pr,$head,"main"]])) |
            max_by([started,.id]) as $latest | select($latest.status == "completed" and $latest.conclusion == "success") |
            {latest:($latest.id | tostring), cancelled:[.[] | select(.status == "completed" and
              .conclusion == "cancelled" and started < ($latest | started) and
              (.updated_at | fromdateiso8601) <= ($latest.updated_at | fromdateiso8601)) | .id | tostring]}') || ci_history='null'
        ci_history=${ci_history:-null}
      fi
    fi
    ok=$(echo "$j" | jq -r --argjson history "$ci_history" --arg repo "$R" '
      def summary($state):
        .__typename == "CheckRun" and .workflowName == "ci" and .name == "main-pr-ci-complete"
        and .status == "COMPLETED" and .conclusion == $state;
      def run_id:
        ("https://github.com/" + $repo + "/actions/runs/") as $prefix |
        .detailsUrl | strings | select(startswith($prefix)) | ltrimstr($prefix) |
        capture("^(?<id>[1-9][0-9]*)/job/[1-9][0-9]*$").id;
      def superseded($checks):
        . as $old | $history != null and any(run_id; . as $id | $history.cancelled | index($id) != null) and
        any($checks[]; summary("SUCCESS") and any(run_id; . == $history.latest)
          and (try ((.startedAt | fromdateiso8601) > ($old.completedAt | fromdateiso8601)) catch false));
      def ci_green:
        .statusCheckRollup as $checks |
        [$checks[] | select(.name|test("[$][{][{]")|not) |
          select((summary("FAILURE") and superseded($checks)) | not) | {n:.name,c:(.conclusion//.status)}]
        | group_by(.n)
        | all((any(.[];.c=="SUCCESS") or all(.[];.c=="SKIPPED" or .c=="NEUTRAL")) and
              all(.[];.c!="IN_PROGRESS" and .c!="QUEUED" and .c!="PENDING") and
              ((.[0].n|test("gitleaks";"i")) or
               (all(.[];.c!="FAILURE" and .c!="TIMED_OUT") and
                (any(.[];.c=="SUCCESS") or all(.[];.c!="CANCELLED")))));
      [
        (if .isDraft then "draft" else empty end),
        (if .baseRefName=="main" then empty else "base=\(.baseRefName)" end),
        (if .mergeable=="MERGEABLE" then empty else "mergeable=\(.mergeable)" end),
        (if (.statusCheckRollup|length)==0 then "无检查"
         elif ci_green then empty else "CI未全绿" end)
      ] | if length==0 then true else join("/") end')
    if [ "$ok" != "true" ]; then
      reason="${ok:-PR 数据无效}"
      if [ "${#failed_prs[@]}" -gt 0 ]; then
        base=$(jq -r '.baseRefName // empty' <<<"$j")
        if [ -n "$base" ] && [ "$base" != "main" ]; then
          for failed in "${failed_prs[@]}"; do
            if [ "$base" = "${failed_head[$failed]:-}" ]; then
              reason="$reason/依赖 #$failed merge 失败"
              break
            fi
          done
        fi
      fi
      skip_pr "$n" "$reason"
      continue
    fi
    if echo "$j" | jq -r '.files[].path' | grep -Eiq "$BAD"; then
      printf '%s #%s 敏感路径，跳过待人工\n' "$(date '+%F %T')" "$n" >>"$L"
      continue
    fi
    head=$(jq -r '.headRefOid | strings | select(test("\\A[0-9a-fA-F]{40}\\z"))' <<<"$j")
    if [ "${#failed_prs[@]}" -gt 0 ]; then
      dependency_skip_reason "$head" "$n"
      if [ -n "$dependency_reason" ]; then
        skip_pr "$n" "$dependency_reason"
        continue
      fi
    fi
    hb "合并前" "PR=#$n"
    sha=$(run_timed_log "合并门禁 #$n" bash "$(dirname "$0")/merge-approved.sh" "$n")
    rc=$?
    if is_timeout_rc "$rc"; then
      round_abort=1
      round_abort_kind="GH-TIMEOUT"
      round_abort_stage="合并门禁 #$n"
      break
    fi
    if [ "$rc" -eq 1 ]; then
      printf '%s #%s 合并门禁拒绝（批准），跳过\n' "$(date '+%F %T')" "$n" >>"$L"
      continue
    fi
    if [ "$rc" -ne 0 ]; then
      round_abort=1
      round_abort_kind="GH-FAIL"
      round_abort_stage="合并门禁 #$n"
      break
    fi
    if [ "${#failed_prs[@]}" -gt 0 ] && [ "${sha,,}" != "${head,,}" ]; then
      skip_pr "$n" "headRefOid 已变化，需重查依赖"
      continue
    fi
    hb "合并前" "PR=#$n head=${sha:0:7}"
    merge_output=$(run_timed_log "合并 #$n" gh pr merge "$n" -R "$R" --merge --match-head-commit "$sha")
    rc=$?
    [ -n "$merge_output" ] && printf '%s\n' "$merge_output" >>"$L"
    if is_timeout_rc "$rc"; then
      round_abort=1
      round_abort_kind="GH-TIMEOUT"
      round_abort_stage="合并 #$n"
      break
    fi
    if [ "$rc" -ne 0 ]; then
      printf '%s #%s merge 命令失败 rc=%s\n' "$(date '+%F %T')" "$n" "$rc" >>"$L"
      failed_prs+=("$n")
      failed_sha[$n]="$sha"
      if [[ "$sha" =~ ^[0-9a-fA-F]{40}$ ]] && [ "${head,,}" = "${sha,,}" ]; then
        failed_head[$n]=$(jq -r 'select(.isCrossRepository == false) | .headRefName // empty' <<<"$j")
      fi
      continue
    fi
    mc_raw=$(run_timed_log "合并后查询 #$n" gh pr view "$n" -R "$R" --json mergeCommit -q .mergeCommit.oid)
    rc_view=$?
    if is_timeout_rc "$rc_view" || [ "$rc_view" -ne 0 ] || ! [[ "$mc_raw" =~ ^[0-9a-fA-F]{40}$ ]]; then
      printf '%s #%s 合并命令 rc=0 但合并后查询失败 rc=%s，需人工核对\n' "$(date '+%F %T')" "$n" "$rc_view" >>"$L"
      round_abort=1
      if is_timeout_rc "$rc_view"; then
        round_abort_kind="GH-TIMEOUT"
      else
        round_abort_kind="GH-FAIL"
      fi
      round_abort_stage="合并后查询 #$n"
      break
    fi
    mc=$(printf '%s' "$mc_raw" | cut -c1-7)
    run_timed_log "合并后评论 #$n" gh pr comment "$n" -R "$R" -b "已合入 $mc（自动合并队列）" >/dev/null
    rc_comment=$?
    if [ "$rc_comment" -ne 0 ]; then
      printf '%s #%s 已合入 %s 但合并后评论失败 rc=%s\n' "$(date '+%F %T')" "$n" "$mc" "$rc_comment" >>"$L"
      round_abort=1
      if is_timeout_rc "$rc_comment"; then
        round_abort_kind="GH-TIMEOUT"
      else
        round_abort_kind="GH-FAIL"
      fi
      round_abort_stage="合并后评论 #$n"
      break
    fi
    printf '%s MERGED #%s -> %s\n' "$(date '+%F %T')" "$n" "$mc" >>"$L"
    merged=1
    break
  done

  if [ "$round_abort" = 1 ]; then
    end_round "sleep" "本轮因 $round_abort_kind 放弃（$round_abort_stage）"
    continue
  fi
  [ "$merged" = 1 ] || note "本轮无可合（fixonly=$fixonly，检查未过 $(echo "$skipped" | wc -w) 个）"
  end_round "sleep" "本轮结束 merged=$merged"
done

