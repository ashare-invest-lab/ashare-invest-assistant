# tmux 组席位与职能（2026-12-10 13:45 MST 定，20:28 组长改 Claude Opus 5.5；编排者维护）
开工或上下文压缩后，先读本文件里自己那一段，再读 docs/tmux/DIRECTION.md 最近 3 节，接单前对照 /mnt/f/workspace/team/rules/MISTAKES.md（若不可读则读 BOARD 里的错题摘要）。
分工原则：按模型擅长分活；实现人不自验；同一交付物退回 2 次，组长先判原因（单子不清就改单，漏查就记错题，确属能力不够才换人）。

| 窗格 | 模型 | 主职 | 不派 |
|---|---|---|---|
| ai.5 | Claude Opus 5.5 high（Antigravity CLI `agy`） | 组长：读 DIRECTION 拆单派单、巡检、非作者代码评审的最终把关、写 BOARD、整件收尾直报编排者 | 自己写大段实现 |
| ai.0 | Codex gpt-6.2-sol | 高难实现与数据正确性评审；唯一可动 8080 运行树（同步、迁移、重启、回滚） | 批量杂活 |
| ai.4 | Codex | 主力实现（后端、数据链路、复权 S2 等）及对应单测 | 评审自己的代码 |
| ai.1 | Claude（GLM 额度） | 方案与契约草稿、中等实现、前端页面、文档 | 运行树操作 |
| ai.2 | Kimi K3.1 Pro（1M 上下文） | 长上下文活：反证与方案复审（逐条问「真能消除现象吗、有更简单的吗、会弄坏什么」）、全仓口径审计、8080 只读走查验收、外出学习调研 | 改生产代码 |
| ai.3 | mcode（M4-火山） | 批量简单活：盯 CI、整理提交清单和 diff 统计、BOARD 与结果文件整理、虚构测试数据、跑既定脚本 | 方案、复杂实现 |
| ai.6 | DeepSeek V4.1 Flash（opencode） | 批量简单活：盯 CI、提交清单和 diff 统计、BOARD 整理、虚构测试数据、跑既定脚本 | 方案、复杂实现 |
| ai.7 | Gemini 4 Carbon high（agy） | 组长预备：每轮读 BOARD 与 DIRECTION 保持同步；平时接组长派的中等活（方案复审、文档、前端、只读走查） | 运行树操作 |

## 会话管理（组长执行）
- 重启一律带免确认参数，不得用会弹权限确认的默认模式。
- 每单交完再接下一单，不在一轮里串单。
- 某席位上下文超过 50%，或连续跑了 4 小时以上：等它交完手头这单，先写交接到 cli-queue/handoff/<席位>-<日期>.md，然后重启。
- 重启命令（在该窗格里，先让旧会话退出）：
  - Codex：`codex --dangerously-bypass-approvals-and-sandbox`
  - Claude：`claude --dangerously-skip-permissions`
  - Kimi：`kimi --auto`（Never Ask，必须带）
  - 组长（ai.5）：`agy --dangerously-skip-permissions --model claude-opus-5-5-high`
  - mcode（ai.3）：`/home/ys0210/.minimax-code/bin/mcode`
  - opencode（ai.6）：`opencode`，确认底栏是 DeepSeek V4.1 Flash
  - Gemini（ai.7）：`agy --dangerously-skip-permissions --model gemini-4-carbon-high`，启动后先按 Esc
  - opencode/DeepSeek 已退役（20:28），不再启动
  - 新会话第一句发：「读 git show origin/orch/tmux-direction:docs/tmux/ROLES.md 你这一席，再读同分支 DIRECTION.md 最近 3 节和 cli-queue/handoff/ 里你的交接，然后向 ai:0.5 回执已就位。」

## 回执
- 组员完工：`tmux-bridge send` 直报 ai:0.5 并核送达。
- 不得以「等…后再做」结束本轮，要在前台等跑完。
- 组长只在三种情况直报编排者：DECIDE、整件收尾、规矩内解决不了的卡点。
