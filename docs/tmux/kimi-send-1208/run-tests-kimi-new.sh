#!/bin/bash
# Two new regressions for r-next2 only: synthetic opencode frames, fake tmux, no real pane.
set -u
BASE="$(cd "$(dirname "$0")" && pwd)"
PATCHED="$BASE/tmux-send.kimi-1208.sh"
FAKE="$BASE/bin"
PASS=0; FAIL=0
. "$BASE/frames2.sh"

fx_deep() {
  printf 'DEEP-INDENT-TARGET-999991\n' > "$1/msg.txt"
  e_opencode_idle > "$1/pre.txt"
  {
    printf '  ┃\n'
    printf '  ┃  %60sOTHER-DRAFT-999992\n' ''
    printf '  ┃  DEEP-INDENT-TARGET-999991\n'
    printf '  ┃  Build · DeepSeek V4.1 Flash 1017 DeepSeek · max   /mnt/f/ashare-invest-assistant:team-b\n'
    printf '  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\n'
  } > "$1/mid-1.txt"
  e_opencode_busy > "$1/post-1.txt"
}

fx_longspace() {
  printf 'ALPHA%60sBETA-999993\n' '' > "$1/msg.txt"
  e_opencode_idle > "$1/pre.txt"
  {
    printf '  ┃\n'
    printf '  ┃  ALPHA%60sBETA-999993\n' ''
    printf '  ┃  Build · DeepSeek V4.1 Flash 1017 DeepSeek · max   /mnt/f/ashare-invest-assistant:team-b\n'
    printf '  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\n'
  } > "$1/mid-1.txt"
  e_opencode_busy > "$1/post-1.txt"
}

run_case() {
  local name="$1" want="$2" wantrc="$3" wantsends="$4" c st out rc first got reason sends
  c="$BASE/cases-rnext2/$name"; st="$c/state"
  rm -rf "$c"; mkdir -p "$st"
  "fx_$name" "$st"
  echo "===== CASE $name ====="
  out="$(env FAKE_STATE="$st" PATH="$FAKE:$PATH" TMUX_SEND_LOG="$st/send.log" \
        TMUX_SEND_TRIES=4 TMUX_SEND_INTERVAL=0 TMUX_SEND_KEYGAP=0 TMUX_SEND_DEBUG=1 \
        bash "$PATCHED" %99 "$st/msg.txt" 2>"$st/dbg.txt")"
  rc=$?
  printf '%s\n' "$out"
  sed 's/^/  dbg: /' "$st/dbg.txt"
  sends=0
  [ -f "$st/sends.log" ] && sends="$(grep -c -e '^LITERAL' -e '^ENTER' "$st/sends.log" || true)"
  printf '  sends=%s expected=%s rc=%s\n' "$sends" "$wantsends" "$rc"
  first="$(printf '%s\n' "$out" | head -1)"
  got="$(printf '%s' "$first" | awk '{print $1}')"
  reason="$(printf '%s' "$first" | sed -n 's/.*reason=\([^ ]*\).*/\1/p')"
  [ -n "$reason" ] && got="$got:$reason"
  if [ "$got" = "$want" ] && [ "$rc" = "$wantrc" ] && [ "$sends" = "$wantsends" ]; then
    echo "  PASS"; PASS=$((PASS+1))
  else
    echo "  FAIL expected=$want/$wantrc/sends=$wantsends got=$got/$rc/sends=$sends"; FAIL=$((FAIL+1))
  fi
  echo
}

run_case deep 'PENDING:input-echo-with-prior-text-no-enter' 2 1
run_case longspace 'DELIVERED' 0 2
echo "===== r-next2 new regressions: PASS=$PASS FAIL=$FAIL ====="
echo '=== active script (repo clone: n/a) ==='
if [ -n "${TMUX_SEND_LIVE:-}" ] && [ -f "${TMUX_SEND_LIVE}" ]; then
  sha256sum "${TMUX_SEND_LIVE}"
else
  echo "SKIP live tmux-send.sh：仓库克隆不读取本机 cli-queue，本项不适用"
fi
echo '=== candidate ==='
sha256sum "$PATCHED"
[ "$FAIL" -eq 0 ]
