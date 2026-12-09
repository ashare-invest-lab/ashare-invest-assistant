#!/bin/bash
# 用法: tmux-send.sh <窗格> <消息文件>。送达判据：窗格出现消息前 8 字，或发送后进入忙碌态（esc interrupt/Running/Working/Thinking）
P="$1"; M="$(cat "$2")"; KEY="${M:0:8}"; L="${TMUX_SEND_LOG:-/mnt/f/workspace/team/cli-queue/send.log}"
tmux send-keys -t "$P" -l "$M"; sleep 1; tmux send-keys -t "$P" Enter
for i in $(seq 1 12); do sleep 5
  C="$(tmux capture-pane -p -J -t "$P" -S -300 | tr -d '┃│ ')"
  if grep -qF "$(echo "$KEY" | tr -d ' ')" <<<"$C" || grep -qE 'escinterrupt|Running|Working|Thinking|Esc(stop|tointerrupt)' <<<"$C"; then
    echo "DELIVERED $P $(date +%T)"; echo "$(date '+%F %T') OK $P $KEY" >> $L; exit 0; fi
done
echo "NOT-DELIVERED $P"; echo "$(date '+%F %T') FAIL $P $KEY" >> $L; exit 1