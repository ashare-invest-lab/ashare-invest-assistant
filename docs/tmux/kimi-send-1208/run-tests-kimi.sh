#!/bin/bash
# TB-01-TMUX-SEND-1207 r2 自测驱动（ai.5）
# 只在 tmp-tb01/ 下写；合成用例用假 tmux，不碰任何真实窗格；真实窗格只做 capture-pane 只读。
# 帧布局（假 tmux 按阶段取）：pre.txt 发送前；mid-<n>.txt 打字后未 Enter；post-<n>.txt Enter 之后。
# 用法: bash run-tests.sh [用例名 ...]      不带参数 = 全部
set -u
BASE="$(cd "$(dirname "$0")" && pwd)"
PATCHED="$BASE/tmux-send.kimi-1208.sh"
ORIG="$BASE/tmux-send.orig-logpath.sh"
MSGS="$BASE/msg"
REAL="$BASE/real"
MSG="$BASE/msg.txt"
PASS=0; FAIL=0

. "$BASE/frames.sh"
. "$BASE/frames2.sh"

printf '%s\n' '【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 /mnt/f/workspace/team/cli-queue/decide-TB-01-TMUX-SEND-1207.md' > "$MSG"
ASCIIMSG='SYNC-MAIN-1207B-INDEPENDENT｜ai.2 独验：只读核运行树与库状态，单子见 /mnt/f/workspace/team/cli-queue/pane/SYNC-MAIN-1207B-INDEPENDENT.md'
KIMIMSG='【ai.5→ai.2｜TB-01-TMUX-SEND-1207-REVIEW】请独立审查 tmux-send.sh 假送达修补补丁（隔离副本+29 项自测），单子见 /mnt/f/workspace/team/cli-queue/pane/TB-01-TMUX-SEND-1207-REVIEW.md，结论写 done/TB-01-TMUX-SEND-1207-REVIEW.result.md'

# ================= 夹具：写 pre / mid / post =================
fx_codex_submitted()         { e_codex_idle > "$1/pre.txt"; e_codex_echo > "$1/mid-1.txt"; e_codex_submitted > "$1/post-1.txt"; }
fx_codex_echo()              { e_codex_idle > "$1/pre.txt"; e_codex_echo > "$1/mid-1.txt"; e_codex_echo > "$1/post-1.txt"; }
fx_codex_dirty_presend()     { e_codex_dirty > "$1/pre.txt"; e_codex_echo > "$1/mid-1.txt"; e_codex_submitted > "$1/post-1.txt"; }
fx_codex_dirty_allow()       { fx_codex_dirty_presend "$1"; }
fx_codex_mid_prior()         { e_codex_idle > "$1/pre.txt"; e_codex_mid_prior > "$1/mid-1.txt"; e_codex_submitted > "$1/post-1.txt"; }
fx_codex_literal_late()      { e_codex_idle > "$1/pre.txt"; e_codex_idle > "$1/mid-1.txt"; e_codex_echo > "$1/mid-2.txt"; e_codex_submitted > "$1/post-1.txt"; }
fx_codex_literal_not_echoed(){ e_codex_idle > "$1/pre.txt"; e_codex_idle > "$1/mid-1.txt"; }
fx_codex_busy_no_key()       { e_codex_idle > "$1/pre.txt"; e_codex_echo > "$1/mid-1.txt"; e_codex_busy > "$1/post-1.txt"; }
fx_codex_busy_preexisting()  { e_codex_busy > "$1/pre.txt"; e_codex_echo > "$1/mid-1.txt"; e_codex_busy > "$1/post-1.txt"; }
fx_dup_key_stale()           { e_codex_stale > "$1/pre.txt"; e_codex_echo > "$1/mid-1.txt"; e_codex_stale > "$1/post-1.txt"; }
fx_timeout()                 { e_codex_min > "$1/pre.txt"; e_codex_echo > "$1/mid-1.txt"; e_codex_min > "$1/post-1.txt"; }
fx_kimi_submitted()          { e_kimi_idle > "$1/pre.txt"; e_kimi_echo > "$1/mid-1.txt"; e_kimi_submitted > "$1/post-1.txt"; }
fx_kimi_echo()               { e_kimi_idle > "$1/pre.txt"; e_kimi_echo > "$1/mid-1.txt"; e_kimi_echo > "$1/post-1.txt"; }
fx_kimi_dialog_after_enter() { e_kimi_idle > "$1/pre.txt"; e_kimi_echo > "$1/mid-1.txt"; e_kimi_dialog > "$1/post-1.txt"; }
fx_kimi_dialog_mid()         { e_kimi_idle > "$1/pre.txt"; e_kimi_dialog > "$1/mid-1.txt"; }
fx_kimi_queued_after_enter() { e_kimi_idle > "$1/pre.txt"; e_kimi_echo > "$1/mid-1.txt"; e_kimi_queued > "$1/post-1.txt"; }
fx_kimi_queued_mid()         { e_kimi_idle > "$1/pre.txt"; e_kimi_queued > "$1/mid-1.txt"; }
fx_claude_submitted()        { e_claude_idle > "$1/pre.txt"; e_claude_echo > "$1/mid-1.txt"; e_claude_submitted > "$1/post-1.txt"; }
fx_claude_echo()             { e_claude_idle > "$1/pre.txt"; e_claude_echo > "$1/mid-1.txt"; e_claude_echo > "$1/post-1.txt"; }
fx_claude_hist_running()     { e_claude_hist_running > "$1/pre.txt"; e_claude_echo > "$1/mid-1.txt"; e_claude_hist_running > "$1/post-1.txt"; }
fx_opencode_echo()           { e_opencode_idle > "$1/pre.txt"; e_opencode_echo > "$1/mid-1.txt"; e_opencode_echo > "$1/post-1.txt"; }
fx_opencode_busy()           { e_opencode_idle > "$1/pre.txt"; e_opencode_echo > "$1/mid-1.txt"; e_opencode_busy > "$1/post-1.txt"; }
fx_opencode_nocomp_presend() { e_opencode_nocomp > "$1/pre.txt"; }
fx_opencode_nocomp_mid()     { e_opencode_idle > "$1/pre.txt"; e_opencode_nocomp_key > "$1/mid-1.txt"; }
fx_mcode_echo()              { e_mcode_idle > "$1/pre.txt"; e_mcode_echo > "$1/mid-1.txt"; e_mcode_echo > "$1/post-1.txt"; }
fx_mcode_submitted_busy()    { e_mcode_idle > "$1/pre.txt"; e_mcode_echo > "$1/mid-1.txt"; e_mcode_submitted_busy > "$1/post-1.txt"; }
fx_mcode_suggestion()        { e_mcode_idle > "$1/pre.txt"; e_mcode_echo > "$1/mid-1.txt"; e_mcode_suggestion > "$1/post-1.txt"; }
fx_presend_dialog()          { e_kimi_dialog > "$1/pre.txt"; }
fx_ascii_codex_echo()        { printf '%s\n' "$ASCIIMSG" > "$1/msg.txt"; e_codex_idle > "$1/pre.txt"; e_ascii_codex_echo > "$1/mid-1.txt"; e_ascii_codex_echo > "$1/post-1.txt"; }
fx_ascii_kimi_queued()       { printf '%s\n' "$ASCIIMSG" > "$1/msg.txt"; e_kimi_idle > "$1/pre.txt"; e_ascii_kimi_echo > "$1/mid-1.txt"; e_ascii_kimi_queued > "$1/post-1.txt"; }
fx_real_dirty_codex()        { cp "$REAL/codex-dirty-real-1835.txt" "$1/pre.txt"; cp "$REAL/codex-dirty-real-1835.txt" "$1/post-1.txt"; }
fx_real_dirty_claude()       { cp "$REAL/claude-dirty-real-1835.txt" "$1/pre.txt"; cp "$REAL/claude-dirty-real-1835.txt" "$1/post-1.txt"; }
fx_real_kimi_busy()          { printf '%s\n' "$KIMIMSG" > "$1/msg.txt"; cp "$REAL/kimi-idle-real-1835.txt" "$1/pre.txt"; cp "$REAL/kimi-idle-real-1835.mid.txt" "$1/mid-1.txt"; cp "$REAL/kimi-busy-real-1813.txt" "$1/post-1.txt"; }
fx_real_opencode_transcript(){ cp "$REAL/opencode-sample-6.txt" "$1/pre.txt"; cp "$REAL/opencode-sample-6.mid.txt" "$1/mid-1.txt"; cp "$REAL/opencode-sample-6.post.txt" "$1/post-1.txt"; }
fx_real_kimi_busy2()         { printf '%s\n' "$KIMIMSG" > "$1/msg.txt"; cp "$REAL/kimi-idle-real-1835.txt" "$1/pre.txt"; cp "$REAL/kimi-idle-real-1835.mid.txt" "$1/mid-1.txt"; cp "$REAL/kimi-busy-real-1907.txt" "$1/post-1.txt"; }
fx_real_kimi_steer_queued()  { cp "$MSGS/msg-AI5-AI2-TB01-R2-REVIEW.txt" "$1/msg.txt"; cp "$REAL/kimi-busy-real-1907.txt" "$1/pre.txt"; cp "$REAL/kimi-busy-real-1907.mid.txt" "$1/mid-1.txt"; cp "$REAL/kimi-steer-queued-real-1910.txt" "$1/post-1.txt"; }
fx_real_kimi_queued_preexisting() { cp "$REAL/kimi-steer-queued-real-1910.txt" "$1/pre.txt"; cp "$REAL/kimi-steer-queued-real-1910.mid.txt" "$1/mid-1.txt"; cp "$REAL/kimi-steer-queued-real-1910.txt" "$1/post-1.txt"; }
# 2026-12-07 19:34 MST 受控真发送的三帧真实样本（%4 opencode）：发送前 / 输入框回显 / QUEUED 排队
fx_real_opencode_queued()   { cp "$BASE/probe-msg.txt" "$1/msg.txt"; cp "$REAL/opencode-probe-pre-1934.txt" "$1/pre.txt"; cp "$REAL/opencode-probe-echo-1934.txt" "$1/mid-1.txt"; cp "$REAL/opencode-probe-queued-1934.txt" "$1/post-1.txt"; }

# 2026-12-08 01:41 MST 真实帧（%4 opencode 长派单被面板文字误拦）：发送前 / 长消息在输入框且右侧面板同排 / Enter 后进 QUEUED
fx_real_opencode_longmsg_panel()   { cp "$MSGS/msg-tb19-review-ai3.txt" "$1/msg.txt"; cp "$REAL/lead-frames/tb19-review-ai3/pre-014125.txt" "$1/pre.txt"; cp "$REAL/lead-frames/tb19-review-ai3/post-014132.txt" "$1/mid-1.txt"; cp "$REAL/lead-frames/tb19-review-ai3/enter-014206.txt" "$1/post-1.txt"; }
fx_real_opencode_longmsg_panel_dirty() { fx_real_opencode_longmsg_panel "$1"; LC_ALL=C awk '{ if (index($0,"【TB-19 组长审")>0) print "  ┃  他人草稿：先别发"; print }' "$1/mid-1.txt" > "$1/mid-1.tmp" && mv "$1/mid-1.tmp" "$1/mid-1.txt"; }
fx_real_opencode_longmsg_panel_indent() { fx_real_opencode_longmsg_panel "$1"; LC_ALL=C awk '{ if (index($0,"【TB-19 组长审")>0) print "  ┃                      他人缩进草稿：先别发"; print }' "$1/mid-1.txt" > "$1/mid-1.tmp" && mv "$1/mid-1.tmp" "$1/mid-1.txt"; }


# ================= 跑一个用例 =================
# run_case <名> <期望判据> <期望退出码> [期望发送条数] [额外环境变量]
run_case() {
  local name="$1" want="$2" wantrc="$3" wantsends="${4:-2}" extraenv="${5:-}"
  local c="$BASE/cases/$name"
  local st="$c/state"
  rm -rf "$c"; mkdir -p "$st"
  "fx_$name" "$st"
  local msgf="$MSG"
  [ -f "$st/msg.txt" ] && msgf="$st/msg.txt"
  echo "===== CASE $name ====="
  local out rc
  out="$(env FAKE_STATE="$st" PATH="$BASE/bin:$PATH" \
        TMUX_SEND_LOG="$st/send.log" TMUX_SEND_TRIES=4 TMUX_SEND_INTERVAL=0 \
        TMUX_SEND_KEYGAP=0 TMUX_SEND_DEBUG=1 $extraenv \
        bash "$PATCHED" "%99" "$msgf" 2>"$st/dbg.txt")"
  rc=$?
  echo "--- stdout ---"; printf '%s\n' "$out" | sed 's/^/  /'
  echo "--- dbg ---"; sed 's/^/  /' "$st/dbg.txt"
  echo "--- send.log ---"; if [ -s "$st/send.log" ]; then sed 's/^/  /' "$st/send.log"; else echo "  (空)"; fi
  local sends=0
  [ -f "$st/sends.log" ] && sends="$(grep -c -e '^LITERAL' -e '^ENTER' "$st/sends.log" || true)"
  echo "--- 发送记录（条数=$sends，期望=$wantsends）---"
  if [ -f "$st/sends.log" ]; then sed 's/^/  /' "$st/sends.log"; else echo "  (无)"; fi
  local first got reason key
  first="$(printf '%s\n' "$out" | head -1)"
  got="$(printf '%s' "$first" | awk '{print $1}')"
  reason="$(printf '%s' "$first" | sed -n 's/.*reason=\([^ ]*\).*/\1/p')"
  key="$got"; [ -n "$reason" ] && key="$got:$reason"
  if [ "$key" = "$want" ] && [ "$rc" = "$wantrc" ] && [ "$sends" = "$wantsends" ]; then
    echo "  PASS 判据=$key exit=$rc sends=$sends"
    PASS=$((PASS+1))
  else
    echo "  FAIL 期望=$want/$wantrc/sends=$wantsends 实得=$key/$rc/sends=$sends"
    FAIL=$((FAIL+1))
  fi
  echo
}

# ================= 与现役脚本对照 =================
compare_orig() {
  local name="$1"
  local c="$BASE/cases/$name"
  local st="$c/state-orig"
  rm -rf "$st"; mkdir -p "$st"
  "fx_$name" "$st"
  local msgf="$MSG"
  [ -f "$st/msg.txt" ] && msgf="$st/msg.txt"
  local out rc
  out="$(env FAKE_STATE="$st" PATH="$BASE/bin:$PATH" TMUX_SEND_LOG="$st/send.log" \
        bash "$ORIG" "%99" "$msgf" 2>&1)"
  rc=$?
  printf '  %-28s 现役=%-34s exit=%s\n' "$name" "$(printf '%s\n' "$out" | head -1)" "$rc"
}

# ================= 真实窗格只读校验 =================
real_panes() {
  local c="$BASE/cases/real_panes"
  rm -rf "$c"; mkdir -p "$c"
  echo "===== 真实窗格只读校验（TMUX_SEND_DRYRUN=1，只 capture-pane，不发任何键）====="
  local spec p want
  for spec in "%35 codex-prompt" "%6 codex-prompt" "%1 codex-prompt" "%2 rule-box" "%3 kimi-box" "%4 opencode-box" "%5 rule-box"; do
    set -- $spec
    p="$1"; want="$2"
    local out fam dialog nocomp compdraft busy
    out="$(TMUX_SEND_DRYRUN=1 TMUX_SEND_DEBUG=1 TMUX_SEND_LOG="$c/send.log" \
          bash "$PATCHED" "$p" "$MSG" 2>"$c/dbg-$p.txt")"
    fam="$(sed -n 's/.*fam=\([^ ]*\).*/\1/p' "$c/dbg-$p.txt" | head -1)"
    dialog="$(sed -n 's/.*dialog=\([^ ]*\).*/\1/p' "$c/dbg-$p.txt" | head -1)"
    nocomp="$(sed -n 's/.*nocomp=\([^ ]*\).*/\1/p' "$c/dbg-$p.txt" | head -1)"
    compdraft="$(sed -n 's/.*compdraft=\([^ ]*\).*/\1/p' "$c/dbg-$p.txt" | head -1)"
    busy="$(sed -n 's/.*busy=\([^ ]*\).*/\1/p' "$c/dbg-$p.txt" | head -1)"
    printf '  %-4s 识别=%-14s 期望=%-14s nocomp=%s dialog=%s busy=%s compdraft=%s | %s\n' \
      "$p" "$fam" "$want" "$nocomp" "$dialog" "$busy" "$compdraft" "$(printf '%s' "$out" | head -1)"
    if [ "$fam" = "$want" ] && [ "$dialog" = "0" ] && [ "$nocomp" = "0" ]; then
      PASS=$((PASS+1))
    else
      echo "  FAIL $p 识别/弹框/输入框识别判据不符"
      FAIL=$((FAIL+1))
    fi
  done
  echo
}

ALL="codex_submitted codex_echo codex_dirty_presend codex_dirty_allow codex_mid_prior codex_literal_late codex_literal_not_echoed codex_busy_no_key codex_busy_preexisting dup_key_stale timeout kimi_submitted kimi_echo kimi_dialog_after_enter kimi_dialog_mid kimi_queued_after_enter kimi_queued_mid claude_submitted claude_echo claude_hist_running opencode_echo opencode_busy opencode_nocomp_presend opencode_nocomp_mid mcode_echo mcode_submitted_busy mcode_suggestion presend_dialog ascii_codex_echo ascii_kimi_queued real_dirty_codex real_dirty_claude real_kimi_busy real_kimi_busy2 real_kimi_steer_queued real_kimi_queued_preexisting real_opencode_queued real_opencode_transcript real_opencode_longmsg_panel real_opencode_longmsg_panel_dirty real_opencode_longmsg_panel_indent"
if [ $# -gt 0 ]; then SEL="$*"; else SEL="$ALL"; fi

for name in $SEL; do
  case "$name" in
    codex_submitted)          run_case "$name" "DELIVERED" 0 2 ;;
    codex_echo)               run_case "$name" "PENDING:input-echo" 2 2 ;;
    codex_dirty_presend)      run_case "$name" "PENDING:input-box-not-empty-before-send" 2 0 ;;
    codex_dirty_allow)        run_case "$name" "DELIVERED" 0 2 "TMUX_SEND_ALLOW_DIRTY=1" ;;
    codex_mid_prior)          run_case "$name" "PENDING:input-echo-with-prior-text-no-enter" 2 1 ;;
    codex_literal_late)       run_case "$name" "DELIVERED" 0 2 ;;
    codex_literal_not_echoed) run_case "$name" "PENDING:literal-not-echoed-no-enter" 2 1 ;;
    codex_busy_no_key)        run_case "$name" "DELIVERED" 0 2 ;;
    codex_busy_preexisting)   run_case "$name" "PENDING:busy-preexisting-no-trace" 2 2 ;;
    dup_key_stale)            run_case "$name" "NOT-DELIVERED" 1 2 ;;
    timeout)                  run_case "$name" "NOT-DELIVERED" 1 2 ;;
    kimi_submitted)           run_case "$name" "DELIVERED" 0 2 ;;
    kimi_echo)                run_case "$name" "PENDING:input-echo" 2 2 ;;
    kimi_dialog_after_enter)  run_case "$name" "PENDING:dialog" 2 2 ;;
    kimi_dialog_mid)          run_case "$name" "PENDING:dialog-after-literal-no-enter" 2 1 ;;
    kimi_queued_after_enter)  run_case "$name" "PENDING:queued-after-compaction" 2 2 ;;
    kimi_queued_mid)          run_case "$name" "PENDING:queued-after-literal-no-enter" 2 1 ;;
    claude_submitted)         run_case "$name" "DELIVERED" 0 2 ;;
    claude_echo)              run_case "$name" "PENDING:input-echo" 2 2 ;;
    claude_hist_running)      run_case "$name" "NOT-DELIVERED" 1 2 ;;
    opencode_echo)            run_case "$name" "PENDING:input-echo" 2 2 ;;
    opencode_busy)            run_case "$name" "DELIVERED" 0 2 ;;
    opencode_nocomp_presend)  run_case "$name" "PENDING:composer-not-identified-before-send" 2 0 ;;
    opencode_nocomp_mid)      run_case "$name" "PENDING:composer-not-identified-after-literal" 2 1 ;;
    mcode_echo)               run_case "$name" "PENDING:input-echo" 2 2 ;;
    mcode_submitted_busy)     run_case "$name" "DELIVERED" 0 2 ;;
    mcode_suggestion)         run_case "$name" "PENDING:mcode-suggestion-composer-empty" 2 2 ;;
    presend_dialog)           run_case "$name" "PENDING:dialog-open-before-send" 2 0 ;;
    ascii_codex_echo)         run_case "$name" "PENDING:input-echo" 2 2 ;;
    ascii_kimi_queued)        run_case "$name" "PENDING:queued-after-compaction" 2 2 ;;
    real_dirty_codex)         run_case "$name" "PENDING:input-box-not-empty-before-send" 2 0 ;;
    real_dirty_claude)        run_case "$name" "PENDING:input-box-not-empty-before-send" 2 0 ;;
    real_kimi_busy)           run_case "$name" "DELIVERED" 0 2 ;;
    real_kimi_busy2)          run_case "$name" "DELIVERED" 0 2 ;;
    real_kimi_steer_queued)   run_case "$name" "PENDING:queued-behind-current-turn" 2 2 ;;
    real_kimi_queued_preexisting) run_case "$name" "PENDING:queued-behind-current-turn" 2 2 ;;
    real_opencode_queued)    run_case "$name" "PENDING:queued-opencode" 2 2 ;;
    real_opencode_transcript) run_case "$name" "DELIVERED" 0 2 ;;

    real_opencode_longmsg_panel) run_case "$name" "PENDING:queued-opencode" 2 2 ;;
    real_opencode_longmsg_panel_dirty) run_case "$name" "PENDING:input-echo-with-prior-text-no-enter" 2 1 ;;
    real_opencode_longmsg_panel_indent) run_case "$name" "PENDING:input-echo-with-prior-text-no-enter" 2 1 ;;

    *) echo "未知用例: $name"; exit 1 ;;
  esac
done

if [ $# -eq 0 ]; then
  echo "===== 与现役脚本对照（同一批夹具；现役脚本先发原文+Enter 再轮询）====="
  for name in codex_submitted codex_echo codex_mid_prior kimi_echo kimi_dialog_after_enter \
              kimi_queued_after_enter claude_echo opencode_echo mcode_suggestion \
              dup_key_stale timeout real_dirty_codex real_kimi_busy real_opencode_transcript; do
    compare_orig "$name"
  done
  echo
  if [ "${TMUX_SEND_REAL_PANES:-0}" = 1 ]; then
    real_panes
  else
    echo "===== real_panes 跳过：依赖本机真实窗格，新 clone 验收不适用（7 项，不计入 PASS）====="
  fi
fi

echo "===== 汇总: PASS=$PASS FAIL=$FAIL ====="
echo "===== 现役脚本核对（仓库克隆内不适用）====="
if [ -n "${TMUX_SEND_LIVE:-}" ] && [ -f "${TMUX_SEND_LIVE}" ]; then
  sha256sum "${TMUX_SEND_LIVE}"
else
  echo "SKIP live tmux-send.sh：仓库克隆不读取本机 cli-queue，本项不适用"
fi
echo "===== 被测脚本指纹 ====="
sha256sum "$PATCHED" "$ORIG"
[ "$FAIL" -eq 0 ]
