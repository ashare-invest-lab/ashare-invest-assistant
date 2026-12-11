#!/bin/bash
# 校验当前 head 的白名单批准；stdout 仅输出可合并 SHA。
# 已批准且净增超过 800 行时，在 stderr 提醒审查并注明过渡期豁免。
set -u -o pipefail

deny() { printf '%s\n' "$1" >&2; exit 1; }
error() { printf '%s\n' "$1" >&2; exit 2; }

diagnose=0
if [ "${1:-}" = --diagnose ]; then
  diagnose=1
  shift
fi
if [ "$#" -ne 1 ] || [[ ! $1 =~ ^[1-9][0-9]*$ ]]; then
  error '用法：merge-approved.sh <PR号>（只读演练可加 --diagnose）'
fi
command -v gh >/dev/null 2>&1 || error '内部错误：缺少 gh'
command -v jq >/dev/null 2>&1 || error '内部错误：缺少 jq'
command -v python3 >/dev/null 2>&1 || error '内部错误：缺少 python3'
dir=$(cd -- "$(dirname -- "$0")" && pwd) || error '内部错误：无法定位门禁目录'
scanner="$dir/../../scripts/ci/check_test_fictional_codes.py"
if [ ! -f "$scanner" ]; then scanner="$dir/check_test_fictional_codes.py"; fi
[ -f "$scanner" ] || error '内部错误：缺少共享测试代码扫描器'

R=${R:-${GH_REPO:-}}
[ -n "$R" ] || error '内部错误：请通过环境变量 GH_REPO 指定仓库'
# 未设置时使用默认名单；显式空名单不允许任何人批准。
approvers=${MERGEQ_APPROVERS-codeman840425-del}
# 使用同一快照的 head、评论、标签和相对 base 的增删行数，避免混用不同 head。
read_pr() {
  gh pr view "$1" -R "$R" --json number,baseRefName,isCrossRepository,state,isDraft,headRefOid,baseRefOid,body,changedFiles,comments,additions,deletions,labels 2>/dev/null
}
pr=$(read_pr "$1") || error '内部错误：无法读取 PR'
sha=$(printf '%s\n' "$pr" | jq -esr --argjson n "$1" --argjson diag "$diagnose" '
  if length == 1 then .[0] else error("invalid PR") end |
  if .number == $n and .state == "OPEN" and (.isDraft == false or ($diag == 1 and .isDraft == true))
     and .baseRefName == "main" and .isCrossRepository == false
  then . else error("invalid PR scope") end |
  def line_count: type == "number" and . >= 0 and floor == .;
  if (.headRefOid | type) == "string" and (.headRefOid | test("^[0-9a-fA-F]{40}$"))
     and (.baseRefOid | type == "string" and test("^[0-9a-fA-F]{40}$"))
     and (.body | type) == "string" and (.changedFiles | line_count)
     and (.comments | type) == "array"
     and (.additions | line_count) and (.deletions | line_count)
     and (.labels | type) == "array"
     and all(.labels[]; (.name | type) == "string")
  then .headRefOid else error("invalid PR") end
' 2>/dev/null) || error '内部错误：PR 数据无效'

changed=$(jq -er '.changedFiles' <<<"$pr") || error '内部错误：PR 文件数无效'
scan=$(gh api --paginate --slurp "repos/$R/pulls/$1/files?per_page=100" 2>/dev/null |
  python3 "$scanner" --github-files "$changed") || deny '未批准：无法验证测试改动的完整增量'
precheck=$(jq -c --argjson scan "$scan" '{body, negative_count:$scan.negative_count, real_code:$scan.real_code}' <<<"$pr" |
  python3 "$scanner" --precheck) || error '内部错误：无法验证 PRECHECK'
author_seat=$(jq -r '.author_seat // ""' <<<"$precheck") || error '内部错误：作者席位数据无效'
real_code=$(jq -er '.real_code | tostring' <<<"$scan") || error '内部错误：测试代码扫描数据无效'
violations=$(jq -nr --argjson scan "$scan" --argjson body "$precheck" '
  ($scan.violations[] | "测试代码：\(.)"), ($body.violations[] | "正文：\(.)")
') || error '内部错误：卡口结果无效'
if [ -n "$violations" ]; then
  printf '%s\n' "$violations" >&2
  [ "$diagnose" -eq 1 ] || deny '未批准：PR 正文或测试代码未过纪律卡口'
fi

# Read the PR's Issue Events independently of Actions, even when the head never moved.
read_base_changes() {
  gh api --paginate --slurp "repos/$R/issues/$1/events?per_page=100" 2>/dev/null |
  jq -ecs '
    def positive: type == "number" and . > 0 and floor == .;
    if length == 1 and (.[0] | type == "array" and length > 0 and all(.[]; type == "array"))
    then .[0] | add else error("invalid issue event pages") end |
    if all(.[]; type == "object" and (.event | type == "string" and length > 0))
    then map(select(.event == "base_ref_changed" or .event == "automatic_base_change_succeeded"))
    else error("invalid issue event") end |
    if all(.[]; .id | positive) and length == (map(.id) | unique | length)
    then map({id, at:(.created_at | fromdateiso8601)})
    else error("invalid base change identity") end |
    {count:length, latest:max_by([.at,.id])}
  ' 2>/dev/null
}
if [ "$diagnose" -eq 0 ]; then
  base_changes=$(read_base_changes "$1") || deny '未批准：无法确认 PR 换基事件'
fi

# 当前头的首次工作流时间不足以证明 CI。按路径核必要运行和关联，
# 使用本次尝试的开始时间识别重新运行，禁止旧绿覆盖新取消/失败。
required() {
  gh api "repos/$R/actions/runs?head_sha=$sha&per_page=100" 2>/dev/null |
  jq -ecs --arg repo "$R" --arg head "$sha" --argjson n "$1" --argjson changes "$base_changes" '
    def positive: type == "number" and . > 0 and floor == .;
    def stamp: fromdateiso8601;
    def started: (if .run_attempt > 1 then .run_started_at else .created_at end) | stamp;
    def valid:
      .repository.full_name == $repo and (.repository.id | positive)
      and .head_repository.full_name == $repo and .head_repository.id == .repository.id
      and (.pull_requests | type) == "array" and (.pull_requests | length) == 1
      and .pull_requests[0].number == $n and .pull_requests[0].head.sha == $head
      and (.pull_requests[0].base.ref | type == "string" and length > 0)
      and .pull_requests[0].head.repo.id == .repository.id
      and .pull_requests[0].base.repo.id == .repository.id
      and (.run_attempt | positive) and .status == "completed"
      and (.conclusion == "success" or .conclusion == "cancelled")
      and (.created_at | stamp) <= (.run_started_at | stamp)
      and (.run_started_at | stamp) <= (.updated_at | stamp);
    def main: .pull_requests[0].base.ref == "main";
    def choose($file; $other_runs):
      map(select(main and .path == (".github/workflows/" + $file))) |
      max_by([started,.id]) as $r |
      if $r.conclusion == "success"
         and ($changes.latest == null or ($r.created_at | stamp) > $changes.latest.at)
         and ($other_runs == null or
           (($r.created_at | stamp) > $other_runs.created
            and ($r.created_at | stamp) >= $other_runs.updated
            and ($r.run_started_at | stamp) > $other_runs.updated))
         and all(.[]; .conclusion == "success" or
         ((started < ($r | started)) and (.updated_at | stamp) <= ($r.updated_at | stamp)))
      then {id:$r.id, attempt:$r.run_attempt, created:($r.created_at | stamp),
            finished:($r.updated_at | stamp),
            latest:([.[].updated_at | stamp] | max)}
      else error("workflow not green") end;
    if length == 1 then .[0] else error("invalid response") end |
    if (.workflow_runs | type) == "array" and .total_count == (.workflow_runs | length)
       and .total_count == ([.workflow_runs[].id] | unique | length)
       and all(.workflow_runs[]; (.id | positive) and .head_sha == $head
         and (.event | type == "string" and length>0) and (.path | type == "string" and length>0))
    then .workflow_runs else error("incomplete index") end |
    ([.[].created_at | stamp] | min) as $arrival |
    map(select(.event == "pull_request" and
        (.path == ".github/workflows/ci.yml" or .path == ".github/workflows/secret-scan.yml"))) |
    if all(.[]; valid) then . else error("incomplete workflow") end |
    (map(select(main | not)) | if length == 0 then null else
       {created:([.[].created_at | stamp] | max), updated:([.[].updated_at | stamp] | max)}
     end) as $other_runs |
    if $other_runs != null and $changes.latest == null then error("unproved base change") else
      {arrival:$arrival, ci:choose("ci.yml"; $other_runs), scan:choose("secret-scan.yml"; $other_runs)}
    end
  ' 2>/dev/null
}
arrival=0
if [ "$diagnose" -eq 0 ]; then
  evidence=$(required "$1") || deny '未批准：当前 PR 主 CI 或增量扫描不完整或未通过'
  # 无条件签注须晚于首次到达和两条工作流的最终更新。
  arrival=$(jq -er '[.arrival,.ci.latest,.scan.latest] | max' <<<"$evidence") ||
    error '内部错误：工作流时间无效'
fi

check_jobs() {
  local job=$1 id
  id=$(jq -er --arg job "$job" '.[$job].id' <<<"$evidence") || return 1
  gh api "repos/$R/actions/runs/$id/jobs?per_page=100" 2>/dev/null |
  jq -es --arg job "$job" --arg sha "$sha" --argjson runs "$evidence" '
    def passed($step):
      [.steps[] | select(.name == $step) | [.status,.conclusion]] == [["completed","success"]];
    def timing($r):
      (.started_at | fromdateiso8601) as $begin |
      (.completed_at | fromdateiso8601) as $end |
      $r.created <= $begin and $end <= $r.finished and (.steps | type == "array")
      and (if .conclusion == "skipped" and .steps == [] then true
           # Ordinary CI uses the completed job; GitHub can still list unfinished child steps.
           elif $job == "ci" then $begin <= $end
           else $begin <= $end and all(.steps[];
             (.completed_at | fromdateiso8601) as $done |
             (if .started_at then (.started_at | fromdateiso8601) else $begin end) as $start |
             $begin <= $start and $start <= $done and $done <= $end)
           end);
    # CI 的文档快捷路径也为这些任务提供同名 success。
    def core:
      ["classify docs-only PR", "backend (ruff, mypy, pytest+coverage)",
       "frontend (eslint, tsc, vitest, pnpm audit)",
       "contract (doc check, code namespaces, schemathesis)", "migrations (alembic up/down/up)"]
      - [.jobs[] | select(.conclusion == "success") | .name] == [];
    $runs[$job] as $r |
    if length == 1 then .[0] else error("invalid jobs") end |
    (.jobs | type) == "array" and .total_count == (.jobs | length)
    and .total_count == ([.jobs[].id] | unique | length)
    and all(.jobs[]; (.id | type == "number" and . > 0) and .run_id == $r.id
        and .head_sha == $sha and .run_attempt == $r.attempt and .status == "completed"
        and (.conclusion == "success" or .conclusion == "skipped")
        and timing($r))
    and ($job != "ci" or core)
    and ($job != "scan" or
      [.jobs[] | select(.name == "gitleaks + secret_scan (S1–S9)") |
        .conclusion == "success" and passed("确定扫描范围")
        and passed("gitleaks（.gitleaks.toml）")
        and passed("secret_scan.py（同一套 S1–S9，含告警级规则）")] == [true])
  ' >/dev/null 2>&1
}

decision=$(printf '%s\n' "$pr" | jq -er --arg approvers "$approvers" --argjson arrival "$arrival" \
  --arg author "$author_seat" --argjson real_code "$real_code" '
  def revoke_body:
    contains("不可合入") or test("评审[^\n]{0,12}退回|：退回|退回。") or (split("\n") | any(.[]; gsub("^\\s+"; "") | startswith("撤销") or startswith("退回")));
  def unconditional:
    (test("自评|自查|如果|假如|假设|若|待|除非|只要|只有|前提|尚需|需先|是否|能否|[?？]") | not) and
    (revoke_body | not);
  # 只接受完整的 7～40 位十六进制短哈希，禁止截取长 token 的前缀。
  def head_matches($marker; $head):
    match($marker + " @(?<sha>[0-9a-fA-F]{7,40})(?![[:alnum:]_])"; "g") |
    .captures[] | select(.name == "sha") | .string |
    select(ascii_downcase as $short | ($head | ascii_downcase | startswith($short)));
  def approval($head; $author):
    try capture("^\\s*(?:(?<prefix>ai\\.[0-7])[ \\t]*[｜|][^\\r\\n\\x22\\x27\\x60“”‘’「」『』]*?)?可合入[ \\t]*@(?<sha>[0-9a-fA-F]{7,40})[ \\t]*[｜|][ \\t]*(?<seat>ai\\.[0-7])(?![[:alnum:]_.])")
    | select((.prefix == null or .prefix == .seat) and .seat != $author and
      (.sha | ascii_downcase as $short | ($head | ascii_downcase | startswith($short))));
  .headRefOid as $head |
  ($approvers | [scan("\\S+")]) as $allowed |
  [.comments[] |
    select(.author.login? as $login | $allowed | index($login)) |
    {body: .body, time: (.createdAt | fromdateiso8601)}] as $trusted |
  ([$trusted[] | select(.time > $arrival and .time <= now and
    (.body | unconditional and any(approval($head; $author); true)))] | max_by(.time)) as $latest |
  if $latest == null or $author == "" then "missing"
  elif any($trusted[]; .time >= $latest.time and (.body | revoke_body))
  then "revoked"
  elif $real_code and ($latest.body | test("(?:^|[｜|\n])[ \t]*(?:真实代码理由已核|认可真实代码)[ \t]*(?=$|[｜|，。；;,\n])") | not)
  then "real-code-unapproved"
  elif (.additions - .deletions) > 800 then
    (if any(.labels[]; .name == "size-exempt") then "size-exempt 标签"
     else first($trusted[] | select(.time > $arrival and (.body | unconditional)) |
       .body | head_matches("豁免800"; $head) | "豁免800 @\(.)") // "无"
     end) as $exemption |
    "SIZE-NOTE 净增 \(.additions - .deletions) 行（+\(.additions)/-\(.deletions)），超过 800，提醒审查人加看；豁免：\($exemption)"
  else "approved" end
' 2>/dev/null) || error '内部错误：批准评论数据无效'

if [ "$diagnose" -eq 1 ]; then
  case "$decision" in
    missing) printf '%s\n' '签注：缺少绑定当前头的异席白名单签注' >&2 ;;
    revoked) printf '%s\n' '签注：已撤销或退回' >&2 ;;
    real-code-unapproved) printf '%s\n' '签注：异席未确认真实代码理由' >&2 ;;
  esac
  deny '只读诊断未执行全部合入检查，不输出可合并 SHA'
fi

case "$decision" in
  approved) ;;
  SIZE-NOTE\ *)
    printf 'SIZE-NOTE #%s %s\n' "$1" "${decision#SIZE-NOTE }" >&2 ;;
  missing) deny '未批准：缺少晚于必要工作流完成时间、绑定当前哈希的无条件白名单批准（须明确异席）' ;;
  real-code-unapproved) deny '未批准：最终头异席签注未确认真实代码理由' ;;
  revoked) deny '未批准：白名单作者已否决或撤销批准' ;;
  *) error '内部错误：批准判定结果无效' ;;
esac

check_jobs ci && check_jobs scan || deny '未批准：无法确认当前尝试的必要任务'
again=$(required "$1") && [ "$again" = "$evidence" ] || deny '未批准：工作流状态变化或无法复核'
current=$(read_pr "$1") && [ "$current" = "$pr" ] || deny '未批准：PR 状态变化或无法复核'
current_base_changes=$(read_base_changes "$1") && [ "$current_base_changes" = "$base_changes" ] ||
  deny '未批准：PR 换基事件变化或无法复核'
printf '%s\n' "$sha"
