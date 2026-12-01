#!/bin/bash
# 校验当前 head 的白名单批准；stdout 仅输出可合并 SHA。
# 已批准且净增超过 800 行时，在 stderr 提醒审查并注明过渡期豁免。
set -u

deny() { printf '%s\n' "$1" >&2; exit 1; }
error() { printf '%s\n' "$1" >&2; exit 2; }

if [ "$#" -ne 1 ] || [[ ! $1 =~ ^[1-9][0-9]*$ ]]; then
  error '用法：merge-approved.sh <PR号>'
fi
command -v gh >/dev/null 2>&1 || error '内部错误：缺少 gh'
command -v jq >/dev/null 2>&1 || error '内部错误：缺少 jq'

R=${R:-${GH_REPO:-}}
[ -n "$R" ] || error '内部错误：请通过环境变量 GH_REPO 指定仓库'
# 未设置时使用默认名单；显式空名单不允许任何人批准。
approvers=${MERGEQ_APPROVERS-codeman840425-del}
# 使用同一快照的 head、评论、标签和相对 base 的增删行数，避免混用不同 head。
pr=$(gh pr view "$1" -R "$R" --json headRefOid,comments,additions,deletions,labels 2>/dev/null) ||
  error '内部错误：无法读取 PR'
sha=$(printf '%s\n' "$pr" | jq -er '
  def line_count: type == "number" and . >= 0 and floor == .;
  if (.headRefOid | type) == "string" and (.headRefOid | test("^[0-9a-fA-F]{40}$"))
     and (.comments | type) == "array"
     and (.additions | line_count) and (.deletions | line_count)
     and (.labels | type) == "array"
     and all(.labels[]; (.name | type) == "string")
  then .headRefOid else error("invalid PR") end
' 2>/dev/null) || error '内部错误：PR 数据无效'

runs=$(gh api "repos/$R/actions/runs?head_sha=$sha&per_page=100" 2>/dev/null) ||
  deny '未批准：无法取得当前 head 的工作流时间'
arrival=$(printf '%s\n' "$runs" | jq -er '
  if (.workflow_runs | type) != "array" then error("invalid runs")
  else [.workflow_runs[].created_at | fromdateiso8601] |
    if length == 0 then "none" else min end
  end
' 2>/dev/null) || error '内部错误：工作流时间数据无效'
[ "$arrival" != none ] || deny '未批准：当前 head 没有工作流记录'

decision=$(printf '%s\n' "$pr" | jq -er --arg approvers "$approvers" --argjson arrival "$arrival" '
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
  def for_head($marker; $head):
    any(head_matches($marker; $head); true);
  .headRefOid as $head |
  ($approvers | [scan("\\S+")]) as $allowed |
  [.comments[] |
    select(.author.login? as $login | $allowed | index($login)) |
    {body: .body, time: (.createdAt | fromdateiso8601)}] as $trusted |
  ([$trusted[] | select(.time > $arrival and
    (.body | unconditional and for_head("可合入"; $head))) | .time] | max) as $latest |
  if $latest == null then "missing"
  elif any($trusted[]; .time > $latest and (.body | revoke_body))
  then "revoked"
  elif (.additions - .deletions) > 800 then
    (if any(.labels[]; .name == "size-exempt") then "size-exempt 标签"
     else first($trusted[] | select(.time > $arrival and (.body | unconditional)) |
       .body | head_matches("豁免800"; $head) | "豁免800 @\(.)") // "无"
     end) as $exemption |
    "SIZE-NOTE 净增 \(.additions - .deletions) 行（+\(.additions)/-\(.deletions)），超过 800，提醒审查人加看；豁免：\($exemption)"
  else "approved" end
' 2>/dev/null) || error '内部错误：批准评论数据无效'

case "$decision" in
  approved) printf '%s\n' "$sha" ;;
  SIZE-NOTE\ *)
    printf 'SIZE-NOTE #%s %s\n' "$1" "${decision#SIZE-NOTE }" >&2
    printf '%s\n' "$sha" ;;
  missing) deny '未批准：缺少晚于当前 head、绑定当前哈希的无条件白名单批准' ;;
  revoked) deny '未批准：白名单作者已否决或撤销批准' ;;
  *) error '内部错误：批准判定结果无效' ;;
esac
