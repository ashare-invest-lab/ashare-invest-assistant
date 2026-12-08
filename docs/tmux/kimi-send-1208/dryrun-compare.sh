#!/bin/bash
set -u
BASE="$(cd "$(dirname "$0")" && pwd)"
TB="$(cd "$BASE/.." && pwd)"
Q="$(cd "$TB/.." && pwd)"
LIVE="$Q/tmux-send.sh"
NEW="$TB/tmux-send.kimi-1208.sh"
LOG="$BASE/bin"
mkdir -p "$BASE/dryrun"
fail=0
for msg in "$TB/dryrun-short.txt" "$TB/dryrun-long.txt"; do
  mtag="$(basename "$msg" .txt)"
  for p in %3 %4 %5; do
    for which in live new; do
      if [ "$which" = live ]; then s="$LIVE"; else s="$NEW"; fi
      TMUX_CALL_LOG="$BASE/dryrun/calls-$which-$p-$mtag.log" \
      PATH="$LOG:$PATH" TMUX_SEND_DRYRUN=1 TMUX_SEND_LOG="$BASE/dryrun/send.log" \
        bash "$s" "$p" "$msg" > "$BASE/dryrun/out-$which-$p-$mtag.txt" 2>"$BASE/dryrun/err-$which-$p-$mtag.txt"
      echo "rc=$? $which $p $mtag" >> "$BASE/dryrun/rcs.txt"
      # 只保留冒号后的字段比较，时间戳不参与
      sed -e 's/^DRYRUN [^ ]* [0-9:]* //' -e 's/^PENDING [^ ]* [0-9:]* //' \
          "$BASE/dryrun/out-$which-$p-$mtag.txt" > "$BASE/dryrun/cmp-$which-$p-$mtag.txt"
      keys="$(grep -c 'send-keys' "$BASE/dryrun/calls-$which-$p-$mtag.log" 2>/dev/null || true)"
      [ "$keys" = 0 ] || { echo "KEYS-SENT $which $p $mtag count=$keys"; fail=1; }
    done
    if ! cmp -s "$BASE/dryrun/cmp-live-$p-$mtag.txt" "$BASE/dryrun/cmp-new-$p-$mtag.txt"; then
      echo "DIFF $p $mtag"; diff -u "$BASE/dryrun/cmp-live-$p-$mtag.txt" "$BASE/dryrun/cmp-new-$p-$mtag.txt"; fail=1
    else
      echo "SAME $p $mtag: $(cat "$BASE/dryrun/cmp-new-$p-$mtag.txt")"
    fi
  done
done
exit "$fail"
