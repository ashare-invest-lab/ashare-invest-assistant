#!/bin/bash
# PW-TMUX-SEND-KIMI-COMPLETION-1208 新回归驱动（kimi 补全弹窗/正文污染）。
# 只跑假 tmux 夹具，不碰真实窗格；帧由 mkframes.py 从 13:30/13:41/13:54 实帧派生。
# 用法: bash run-tests-kimi-completion.sh
set -u
BASE="$(cd "$(dirname "$0")" && pwd)"
PATCHED="$BASE/tmux-send.kimi-1208.sh"
FR="$BASE/frames"
CASEBASE="$BASE/cases"
MSGS="$BASE/msg"
REAL="$BASE/real"
PASS=0; FAIL=0
. "$BASE/frames.sh"

fx_tb28() {
  cp "$MSGS/msg-tb28-header-add.txt" "$1/msg.txt"
  e_kimi_idle > "$1/pre.txt"
  cp "$FR/tb28_mid1.txt" "$1/mid-1.txt"
  cp "$FR/tb28_mid2.txt" "$1/mid-2.txt"
  cp "$FR/tb28_post.txt" "$1/post-1.txt"
}
fx_tb31() {
  cp "$MSGS/msg-tb31-accept.txt" "$1/msg.txt"
  e_kimi_idle > "$1/pre.txt"
  cp "$FR/tb31_mid1.txt" "$1/mid-1.txt"
  cp "$FR/tb31_mid2.txt" "$1/mid-2.txt"
  cp "$FR/tb31_post.txt" "$1/post-1.txt"
}
fx_tb32() {
  cp "$MSGS/msg-tb32-baseline.txt" "$1/msg.txt"
  cp "$REAL/lead-frames/tb32-baseline/pre-135416.txt" "$1/pre.txt"
  cp "$FR/tb32_mid1.txt" "$1/mid-1.txt"
  cp "$FR/tb32_mid2.txt" "$1/mid-2.txt"
  cp "$FR/tb32_post.txt" "$1/post-1.txt"
}
fx_popup_exact() {
  printf 'POPUP-EXACT-888881\n' > "$1/msg.txt"
  e_kimi_idle > "$1/pre.txt"
  cp "$FR/popup_exact_mid1.txt" "$1/mid-1.txt"
  cp "$FR/popup_exact_mid2.txt" "$1/mid-2.txt"
  cp "$FR/popup_exact_post.txt" "$1/post-1.txt"
}
fx_pollution_popup() {
  cp "$MSGS/msg-tb28-header-add.txt" "$1/msg.txt"
  e_kimi_idle > "$1/pre.txt"
  cp "$FR/tb28_popup_mid1.txt" "$1/mid-1.txt"
  cp "$FR/tb28_popup_mid2.txt" "$1/mid-2.txt"
  cp "$FR/tb28_popup_post.txt" "$1/post-1.txt"
}
fx_poll_unconfirmed() {
  printf 'FAILCLOSED-POLLUTION-777771\n' > "$1/msg.txt"
  e_kimi_idle > "$1/pre.txt"
  cp "$FR/poll_unconfirmed_mid1.txt" "$1/mid-1.txt"
}
fx_poll_newline() {
  printf 'NEWLINE-POLLUTION-999991\n' > "$1/msg.txt"
  e_kimi_idle > "$1/pre.txt"
  cp "$FR/poll_newline_mid1.txt" "$1/mid-1.txt"
}
fx_poll_bareword() {
  printf 'BAREWORD-POLLUTION-666661\n' > "$1/msg.txt"
  e_kimi_idle > "$1/pre.txt"
  cp "$FR/poll_bareword_mid1.txt" "$1/mid-1.txt"
}
fx_popup_unknown() {
  cp "$MSGS/msg-tb32-baseline.txt" "$1/msg.txt"
  cp "$REAL/lead-frames/tb32-baseline/pre-135416.txt" "$1/pre.txt"
  cp "$FR/tb32_unknown.txt" "$1/mid-1.txt"
}
fx_popup_still() {
  cp "$MSGS/msg-tb32-baseline.txt" "$1/msg.txt"
  cp "$REAL/lead-frames/tb32-baseline/pre-135416.txt" "$1/pre.txt"
  cp "$FR/tb32_mid1.txt" "$1/mid-1.txt"
  cp "$FR/tb32_still_mid2.txt" "$1/mid-2.txt"
}
fx_cleanup_still() {
  cp "$MSGS/msg-tb28-header-add.txt" "$1/msg.txt"
  e_kimi_idle > "$1/pre.txt"
  cp "$FR/tb28_mid1.txt" "$1/mid-1.txt"
  cp "$FR/tb28_still_mid2.txt" "$1/mid-2.txt"
}
fx_stream_busy() {
  cp "$MSGS/msg-tb28-header-add.txt" "$1/msg.txt"
  e_kimi_idle > "$1/pre.txt"
  cp "$FR/tb28_mid1.txt" "$1/mid-1.txt"
  cp "$FR/tb28_mid2.txt" "$1/mid-2.txt"
  cp "$FR/tb28_post_busy.txt" "$1/post-1.txt"
}
fx_stream_echo() {
  cp "$MSGS/msg-tb28-header-add.txt" "$1/msg.txt"
  e_kimi_idle > "$1/pre.txt"
  cp "$FR/tb28_mid1.txt" "$1/mid-1.txt"
  cp "$FR/tb28_mid2.txt" "$1/mid-2.txt"
  cp "$FR/tb28_mid1.txt" "$1/post-1.txt"
}

seq_of() {
  local f="$1"
  [ -s "$f" ] || { printf ''; return 0; }
  LC_ALL=C awk '
    /^LITERAL/ { printf "%sLITERAL", sep; sep=" "; next }
    /^ESCAPE/  { printf "%sESCAPE", sep; sep=" "; next }
    /^BSPACE/  { n=$0; sub(/.*n=/,"",n); printf "%sBSPACE:%s", sep, n; sep=" "; next }
    /^ENTER/   { printf "%sENTER", sep; sep=" "; next }
  ' "$f"
}

# run_case <名> <期望判据> <期望退出码> <期望键序列>
run_case() {
  local name="$1" want="$2" wantrc="$3" wantseq="$4"
  local c="$CASEBASE/$name" st
  st="$c/state"
  rm -rf "$c"; mkdir -p "$st"
  "fx_$name" "$st"
  echo "===== CASE $name ====="
  local out rc
  out="$(env FAKE_STATE="$st" PATH="$BASE/bin:$PATH" TMUX_SEND_LOG="$st/send.log" \
        TMUX_SEND_TRIES=4 TMUX_SEND_INTERVAL=0 TMUX_SEND_KEYGAP=0 TMUX_SEND_DEBUG=1 \
        bash "$PATCHED" %99 "$st/msg.txt" 2>"$st/dbg.txt")"
  rc=$?
  printf '%s\n' "$out" | sed 's/^/  /'
  sed 's/^/  dbg: /' "$st/dbg.txt"
  local first got reason seq
  first="$(printf '%s\n' "$out" | head -1)"
  got="$(printf '%s' "$first" | awk '{print $1}')"
  reason="$(printf '%s' "$first" | sed -n 's/.*reason=\([^ ]*\).*/\1/p')"
  [ -n "$reason" ] && got="$got:$reason"
  seq="$(seq_of "$st/sends.log")"
  printf '  keys=<%s> expected=<%s> rc=%s\n' "$seq" "$wantseq" "$rc"
  local ok=1
  [ "$got" = "$want" ] || ok=0
  [ "$rc" = "$wantrc" ] || ok=0
  [ "$seq" = "$wantseq" ] || ok=0
  # fail-closed 用例额外核对：最后打出的原文与消息文件（去掉末尾换行后）逐字节一致
  if [ "$wantseq" = "LITERAL" ] && [ -f "$st/last-literal.txt" ]; then
    printf '%s' "$(cat "$st/msg.txt")" > "$st/msg.nonl"
    cmp -s "$st/last-literal.txt" "$st/msg.nonl" || { echo '  FAIL last-literal 与消息文件不一致'; ok=0; }
  fi
  if [ "$ok" = 1 ]; then
    echo "  PASS 判据=$got exit=$rc keys=<$seq>"
    PASS=$((PASS+1))
  else
    echo "  FAIL 期望=$want/$wantrc/<$wantseq> 实得=$got/$rc/<$seq>"
    FAIL=$((FAIL+1))
  fi
  echo
}

run_case tb28            'DELIVERED' 0 'LITERAL ESCAPE BSPACE:8 ENTER'
run_case tb31            'DELIVERED' 0 'LITERAL ESCAPE BSPACE:8 ENTER'
run_case tb32            'DELIVERED' 0 'LITERAL ESCAPE ENTER'
run_case popup_exact     'DELIVERED' 0 'LITERAL ESCAPE ENTER'
run_case pollution_popup 'DELIVERED' 0 'LITERAL ESCAPE BSPACE:8 ENTER'
run_case poll_unconfirmed 'PENDING:completion-pollution-unconfirmed-no-enter' 2 'LITERAL'
run_case poll_newline    'PENDING:completion-pollution-unconfirmed-no-enter' 2 'LITERAL'
run_case poll_bareword    'PENDING:completion-pollution-unconfirmed-no-enter' 2 'LITERAL'
run_case popup_unknown   'PENDING:completion-popup-body-unverified-no-enter' 2 'LITERAL'
run_case popup_still     'PENDING:completion-popup-unresolved-no-enter' 2 'LITERAL ESCAPE'
run_case cleanup_still   'PENDING:completion-cleanup-verify-failed-no-enter' 2 'LITERAL ESCAPE BSPACE:8'
run_case stream_busy     'NOT-DELIVERED' 1 'LITERAL ESCAPE BSPACE:8 ENTER'
run_case stream_echo     'PENDING:input-echo' 2 'LITERAL ESCAPE BSPACE:8 ENTER'

echo "===== kimi completion: PASS=$PASS FAIL=$FAIL ====="
echo '===== 现役脚本核对（仓库克隆内不适用）====='
if [ -n "${TMUX_SEND_LIVE:-}" ] && [ -f "${TMUX_SEND_LIVE}" ]; then
  sha256sum "${TMUX_SEND_LIVE}"
else
  echo "SKIP live tmux-send.sh：仓库克隆不读取本机 cli-queue，本项不适用"
fi
echo '===== 被测副本 ====='
sha256sum "$PATCHED"
[ "$FAIL" -eq 0 ]
