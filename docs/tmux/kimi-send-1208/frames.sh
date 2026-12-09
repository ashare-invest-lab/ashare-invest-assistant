#!/bin/bash
# TB-01 r2 帧发射器：每个 e_* 往 stdout 打一帧。合成帧，版式取自真实窗格。
# 真实帧在 real/ 下，另由 fx_real_* 直接拷贝。

e_codex_idle() {
cat <<'EOS'

▸ Worked for 38s • 17:27

• 17:27 MST 已核。 看板

› Ask Codex to do anything

  GPT-6.2-Sol high fast · /mnt/f/ashare-invest-assistant · 确认席位
  ← for agents · ? for shortcuts          ⚠ 2 warnings · f2 to view
EOS
}

e_codex_echo() {
cat <<'EOS'

▸ Worked for 38s • 17:27

• 17:27 MST 已核。 看板

› 【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 /mnt/f/workspace/team/cli-queue/
  decide-TB-01-TMUX-SEND-1207.md

  GPT-6.2-Sol high fast · /mnt/f/ashare-invest-assistant · 确认席位
  ← for agents · ? for shortcuts          ⚠ 2 warnings · f2 to view
EOS
}

e_codex_submitted() {
cat <<'EOS'

› 【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 /mnt/f/workspace/team/cli-queue/
  decide-TB-01-TMUX-SEND-1207.md

• Working (0m 03s • esc to interrupt)

                    ⚠ weekly limit: only 3% left · resets at 02:53 on 10 Dec · /status

› Ask Codex to do anything

  GPT-6.2-Sol high fast · /mnt/f/ashare-invest-assistant · 确认席位
  ← for agents · ? for shortcuts          ⚠ 2 warnings · f2 to view
EOS
}

e_codex_dirty() {
cat <<'EOS'

▸ Worked for 38s • 17:27

› [tmux-bridge from:%4 pane:%4 id:57c16fca] AI3-SEG2-PREFLIGHT-1207 已写：done/SYNC-MAIN-1207D.result.md「段二预检」。HEAD 9414a265 洁净；
  待重建 ingest/worker/beat/signal-rt（镜像 74dba53a，均 09:54Z 启动）

  GPT-6.2-Sol high fast · /mnt/f/ashare-invest-assistant · 确认席位
  ← for agents · ? for shortcuts          ⚠ 2 warnings · f2 to view
EOS
}

e_codex_mid_prior() {
cat <<'EOS'

▸ Worked for 38s • 17:27

› [tmux-bridge from:%4 pane:%4 id:57c16fca] AI3-SEG2-PREFLIGHT-1207 已写：done/SYNC-MAIN-1207D.result.md「段二预检」。HEAD 9414a265 洁净；
  待重建 ingest/worker/beat/signal-rt（镜像 74dba53a，均 09:54Z 启动）
  【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 /mnt/f/workspace/team/cli-queue/
  decide-TB-01-TMUX-SEND-1207.md

  GPT-6.2-Sol high fast · /mnt/f/ashare-invest-assistant · 确认席位
  ← for agents · ? for shortcuts          ⚠ 2 warnings · f2 to view
EOS
}

e_codex_busy() {
cat <<'EOS'

• Ran git -C .worktrees/ds/g-rt-fix-1207 grep -n -E 'backend-shard:' HEAD -- .github/workflows/ci.yml
  └ HEAD:.github/workflows/ci.yml:850:    timeout-minutes: 5

• Working (30m 28s • esc to interrupt)

                    ⚠ weekly limit: only 4% left · resets at 02:53 on 10 Dec · /status

› Ask Codex to do anything

  GPT-6.2-Sol high fast · /mnt/f/ashare-invest-assistant · 确认席位
  ← for agents · ? for shortcuts          ⚠ 2 warnings · f2 to view
EOS
}

e_codex_stale() {
cat <<'EOS'

› 【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 /mnt/f/workspace/team/cli-queue/
  decide-TB-01-TMUX-SEND-1207.md

▸ Worked for 38s • 17:27

• 17:27 MST 已核。 看板

› Ask Codex to do anything

  GPT-6.2-Sol high fast · /mnt/f/ashare-invest-assistant · 确认席位
  ← for agents · ? for shortcuts          ⚠ 2 warnings · f2 to view
EOS
}

e_codex_min() {
cat <<'EOS'

› Ask Codex to do anything

  GPT-6.2-Sol high fast · /mnt/f/ashare-invest-assistant · 确认席位
  ← for agents · ? for shortcuts          ⚠ 2 warnings · f2 to view
EOS
}

e_kimi_idle() {
cat <<'EOS'
 ● 已写回同回执：

  Worked for 2m 56s · done 5:51 PM
 ╭──────────────────────────────╮
 │ >                            │
 ╰──────────────────────────────╯
 Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [+10]
                    context: 7% (66.2k/1M)
EOS
}

e_kimi_echo() {
cat <<'EOS'
 ● 已写回同回执：

  Worked for 2m 56s · done 5:51 PM
 ╭──────────────────────────────╮
 │ > 【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 │
 │   /mnt/f/workspace/team/cli-queue/decide-TB-01-TMUX-SEND-1207.md   │
 ╰──────────────────────────────╯
 Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [+10]
                    context: 7% (66.2k/1M)
EOS
}

e_kimi_submitted() {
cat <<'EOS'
 ❯ 【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 /mnt/f/workspace/team/cli-queue/
   decide-TB-01-TMUX-SEND-1207.md

 ● 17:58 MST 已开工，先读派单。

  Worked for 1m 6s · done 10:28 AM
 ╭──────────────────────────────╮
 │ >                            │
 ╰──────────────────────────────╯
 Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [±]    ctrl+o expand
                                    context: 7% (68.8k/1M)
EOS
}

e_kimi_dialog() {
cat <<'EOS'
 ● 已写回同回执：

  Worked for 2m 56s · done 5:51 PM

  Cache expired

  ❯ 1. Compact and continue
    2. Start a new session
    3. Continue as-is
    4. Don't ask me again

 Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [+10]
                                    context: 7% (66.2k/1M)
EOS
}

e_kimi_queued() {
cat <<'EOS'
 ❯ 【编排者→ai.5｜TB-01-TMUX-SEND-1207】隔离副本出补丁+自测，ai.2 独审；单子见 /mnt/f/workspace/team/cli-queue/
   decide-TB-01-TMUX-SEND-1207.md

  ↑ to edit · will send after compaction

  Compacting conversation...
 ╭──────────────────────────────╮
 │ >                            │
 ╰──────────────────────────────╯
 Never Ask  K3.1 Pro thinking: high  /mnt/f/ashare-invest-assistant  team-b [+10]
                                    context: 7% (66.2k/1M)
EOS
}
