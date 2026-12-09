#!/bin/bash
# 三窗格长短消息 dry-run 对比（本机运行树专用；新 clone 验收不适用，默认跳过）。
# 需要显式提供：TMUX_SEND_LIVE（现役脚本路径）、TMUX_SEND_WRAPDIR（记录型 tmux 包装目录，
# 内含可执行的 tmux）、DRYRUN_SHORT / DRYRUN_LONG（短/长消息文件）。
# 本仓库克隆不含上述本机依赖，直接运行会打印 SKIP 并以 0 退出，避免读取本机 cli-queue 或
# 捕获任何真实窗格。输出目录可用 TMUX_SEND_DRYRUN_OUT 指定。
set -u
BASE="$(cd "$(dirname "$0")" && pwd)"
NEW="$BASE/tmux-send.kimi-1208.sh"
LIVE="${TMUX_SEND_LIVE:-}"
LOG="${TMUX_SEND_WRAPDIR:-}"
OUT="${TMUX_SEND_DRYRUN_OUT:-$BASE/dryrun}"
MSG_SHORT="${DRYRUN_SHORT:-$BASE/dryrun-short.txt}"
MSG_LONG="${DRYRUN_LONG:-$BASE/dryrun-long.txt}"
if [ -z "$LIVE" ] || [ ! -f "$LIVE" ]; then
  echo "SKIP dryrun-compare：仓库克隆内无现役 cli-queue/tmux-send.sh（依赖本机运行树，本单验收不适用）"
  exit 0
fi
if [ -z "$LOG" ] || [ ! -x "$LOG/tmux" ]; then
  echo "SKIP dryrun-compare：需 TMUX_SEND_WRAPDIR 指向记录型 tmux 包装目录（本单验收不适用）"
  exit 0
fi
if [ ! -f "$MSG_SHORT" ] || [ ! -f "$MSG_LONG" ]; then
  echo "SKIP dryrun-compare：缺少 dryrun 短/长消息（仓库未提交，本单验收不适用）"
  exit 0
fi
mkdir -p "$OUT"
fail=0
for msg in "$MSG_SHORT" "$MSG_LONG"; do
  mtag="$(basename "$msg" .txt)"
  for p in %3 %4 %5; do
    for which in live new; do
      if [ "$which" = live ]; then s="$LIVE"; else s="$NEW"; fi
      TMUX_CALL_LOG="$OUT/calls-$which-$p-$mtag.log" \
      PATH="$LOG:$PATH" TMUX_SEND_DRYRUN=1 TMUX_SEND_LOG="$OUT/send.log" \
        bash "$s" "$p" "$msg" > "$OUT/out-$which-$p-$mtag.txt" 2>"$OUT/err-$which-$p-$mtag.txt"
      echo "rc=$? $which $p $mtag" >> "$OUT/rcs.txt"
      # 只保留冒号后的字段比较，时间戳不参与
      sed -e 's/^DRYRUN [^ ]* [0-9:]* //' -e 's/^PENDING [^ ]* [0-9:]* //' \
          "$OUT/out-$which-$p-$mtag.txt" > "$OUT/cmp-$which-$p-$mtag.txt"
      keys="$(grep -c 'send-keys' "$OUT/calls-$which-$p-$mtag.log" 2>/dev/null || true)"
      [ "$keys" = 0 ] || { echo "KEYS-SENT $which $p $mtag count=$keys"; fail=1; }
    done
    if ! cmp -s "$OUT/cmp-live-$p-$mtag.txt" "$OUT/cmp-new-$p-$mtag.txt"; then
      echo "DIFF $p $mtag"; diff -u "$OUT/cmp-live-$p-$mtag.txt" "$OUT/cmp-new-$p-$mtag.txt"; fail=1
    else
      echo "SAME $p $mtag: $(cat "$OUT/cmp-new-$p-$mtag.txt")"
    fi
  done
done
exit "$fail"
