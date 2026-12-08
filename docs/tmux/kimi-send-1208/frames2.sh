#!/bin/bash
# TB-01 r2 帧发射器（第二段）：claude / opencode / mcode / ASCII 变体。

e_claude_idle() {
cat <<'EOS'
● Bash(cd /tmp && E=/mnt/f/workspace/team/cli-queue/done/decide-d1-1207-1650-SYNC-MAIN/ai1)
  ⎿  receipt changed since my last line:

● 同步仍未执行：ai.0 在 02:03:04 MST 报阻断后，回执没有新行。

────────────────────────────────────────
❯ 
────────────────────────────────────────
  ⏵⏵ bypass permissions on (shift+tab to cycle)
EOS
}

e_claude_echo() {
cat <<'EOS'
● 17:58 MST 已开工，先读派单。

────────────────────────────────────────
❯ 【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见
  /mnt/f/workspace/team/cli-queue/decide-TB-01-TMUX-SEND-1207.md
────────────────────────────────────────
  ⏵⏵ bypass permissions on (shift+tab to cycle)
EOS
}

e_claude_submitted() {
cat <<'EOS'
● Bash(cd /tmp && E=/mnt/f/workspace/team/cli-queue/done/decide-d1-1207-1650-SYNC-MAIN/ai1)
  ⎿  receipt changed since my last line:

❯ 【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 /mnt/f/workspace/team/cli-queue/
  decide-TB-01-TMUX-SEND-1207.md

● 17:58 MST 已开工，先读派单。

────────────────────────────────────────
❯ 
────────────────────────────────────────
  ⏵⏵ bypass permissions on (shift+tab to cycle)
EOS
}

e_claude_hist_running() {
cat <<'EOS'
● Bash(cd /tmp && E=/mnt/f/workspace/team/cli-queue/done/decide-d1-1207-1650-SYNC-MAIN/ai1)
  ⎿  Running in the background (↓ to manage)

● 同步仍未执行：ai.0 在 02:03:04 MST 报阻断后，回执没有新行。

────────────────────────────────────────
❯ 
────────────────────────────────────────
  ⏵⏵ bypass permissions on (shift+tab to cycle)
EOS
}

e_opencode_idle() {
cat <<'EOS'
     - 段二未执行，待 18:45 MST 后且 18:30/18:40 R2 检查实收再按步骤进行。

  ┃
  ┃
  ┃  Build · DeepSeek V4.1 Flash 1017 DeepSeek · max   /mnt/f/ashare-invest-assistant:team-b
  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
   /mnt/f/ashare-invest-assistant   219.8K (21%) · $8.68  ctrl+p commands  • OpenCode 1.19.6
EOS
}

e_opencode_echo() {
cat <<'EOS'
     - 段二未执行，待 18:45 MST 后且 18:30/18:40 R2 检查实收再按步骤进行。

  ┃
  ┃  【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见
  ┃  /mnt/f/workspace/team/cli-queue/decide-TB-01-TMUX-SEND-1207.md
  ┃  Build · DeepSeek V4.1 Flash 1017 DeepSeek · max   /mnt/f/ashare-invest-assistant:team-b
  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
   /mnt/f/ashare-invest-assistant   219.8K (21%) · $8.68  ctrl+p commands  • OpenCode 1.19.6
EOS
}

e_opencode_busy() {
cat <<'EOS'
     - 段二未执行，待 18:45 MST 后且 18:30/18:40 R2 检查实收再按步骤进行。

  ▣  Build · DeepSeek V4.1 Flash 1017 · 1m 48s

  ┃
  ┃
  ┃
  ┃  Build · DeepSeek V4.1 Flash 1017 DeepSeek · max   /mnt/f/ashare-invest-assistant:team-b
  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
   /mnt/f/ashare-invest-assistant   219.8K (21%) · $8.68  ctrl+p commands  • OpenCode 1.19.6
EOS
}

# 输入框无法识别：╹ 上方 ┃ 块的最后一行不是状态行 -> 认不出输入框 -> fail-closed
e_opencode_nocomp() {
cat <<'EOS'
     - 段二未执行，待 18:45 MST 后且 18:30/18:40 R2 检查实收再按步骤进行。

  ┃  tail -25 /tmp/ai0-rt-1215-check.log
  ┃  echo '-- reply'
  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
   /mnt/f/ashare-invest-assistant   219.8K (21%) · $8.68  ctrl+p commands  • OpenCode 1.19.6
EOS
}

e_opencode_nocomp_key() {
cat <<'EOS'
     - 段二未执行，待 18:45 MST 后且 18:30/18:40 R2 检查实收再按步骤进行。

  ┃  tail -25 /tmp/ai0-rt-1215-check.log
  ┃  【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 /mnt/f/workspace/team/cli-queue/decide-TB-01-TMUX-SEND-1207.md
  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
   /mnt/f/ashare-invest-assistant   219.8K (21%) · $8.68  ctrl+p commands  • OpenCode 1.19.6
EOS
}

e_mcode_idle() {
cat <<'EOS'
  ● 已开工，先读派单。

    ────────────────────────────────────────
  ›  Ask Mcode to do anything
    ────────────────────────────────────────
  /mnt/f/ashare-invest-assistant │ ⎇ team-b │ Full access │ ✦ M4 · Effort default │ Context 93% left
EOS
}

e_mcode_echo() {
cat <<'EOS'
  ● 已开工，先读派单。

    ────────────────────────────────────────
  ›  【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见
     /mnt/f/workspace/team/cli-queue/decide-TB-01-TMUX-SEND-1207.md
    ────────────────────────────────────────
  /mnt/f/ashare-invest-assistant │ ⎇ team-b │ Full access │ ✦ M4 · Effort default │ Context 93% left
EOS
}

e_mcode_submitted_busy() {
cat <<'EOS'
   › 【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 /mnt/f/workspace/team/cli-queue/
     decide-TB-01-TMUX-SEND-1207.md

  ● 已开工，先读派单。

    ⠴ Running 1min0s · ⚡ 141 tok/s · Ctrl+Q queue · Enter steer · Ctrl+O details · Esc stop
    ────────────────────────────────────────
  ›  Ask Mcode to do anything
    ────────────────────────────────────────
  /mnt/f/ashare-invest-assistant │ ⎇ team-b │ Full access │ ✦ M4 · Effort default │ Context 93% left
EOS
}

e_mcode_suggestion() {
cat <<'EOS'
  ● 已开工，先读派单。

    ────────────────────────────────────────
  ›  读 done/TB-01-TMUX-SEND.result.md 并回执
    Suggested next message · Tab accept
    ────────────────────────────────────────
  /mnt/f/ashare-invest-assistant │ ⎇ team-b │ Full access │ ✦ M4 · Effort default │ Context 93% left
EOS
}

# ---- ASCII 消息变体（KEYSHORT 全 ASCII，验 iconv 边界回退）----
e_ascii_codex_echo() {
cat <<'EOS'

▸ Worked for 38s • 17:27

• 17:27 MST 已核。 看板

› SYNC-MAIN-1207B-INDEPENDENT｜ai.2 独验：只读核运行树与库状态，单子见 /mnt/f/workspace/team/cli-queue/
  pane/SYNC-MAIN-1207B-INDEPENDENT.md

  GPT-6.2-Sol high fast · /mnt/f/ashare-invest-assistant · 确认席位
  ← for agents · ? for shortcuts          ⚠ 2 warnings · f2 to view
EOS
}

e_ascii_kimi_echo() {
cat <<'EOS'
 ● 已写回同回执：

  Worked for 2m 56s · done 5:51 PM
 ╭──────────────────────────────╮
 │ > SYNC-MAIN-1207B-INDEPENDENT｜ai.2 独验：只读核运行树与库状态，单子见 │
 │   /mnt/f/workspace/team/cli-queue/pane/SYNC-MAIN-1207B-INDEPENDENT.md   │
 ╰──────────────────────────────╯
 Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [+10]
                    context: 7% (66.2k/1M)
EOS
}

e_ascii_kimi_queued() {
cat <<'EOS'
 ❯ SYNC-MAIN-1207B-INDEPENDENT｜ai.2 独验：只读核运行树与库状态，单子见 /mnt/f/workspace/team/cli-queue/
   pane/SYNC-MAIN-1207B-INDEPENDENT.md

  ↑ to edit · will send after compaction

  Compacting conversation...
 ╭──────────────────────────────╮
 │ >                            │
 ╰──────────────────────────────╯
 Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [+10]
                                    context: 7% (66.2k/1M)
EOS
}
