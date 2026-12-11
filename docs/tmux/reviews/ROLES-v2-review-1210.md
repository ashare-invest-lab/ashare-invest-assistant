**结论：必改。** 八席模型与启动命令通过，运行树专属权和独立复核保留。组长职责、换模接任和红线仍需写清。 [职责草案](/workspace/team/wt-tmux-dir/docs/tmux/ROLES-v2-draft.md)

**PASS**

- 运行树只由 ai.0 同步、迁移、重启和回滚。草案保留「实现人不自验」，ai.0／ai.4 可实现也可复核他人交付，ai.2 负责反证复核。依据为草案「分工原则」「跨席规则」和 20:32 节。
- 八席模型及启动命令均与最新裁定一致。ai.0／ai.4 为 Codex，ai.1 为 Claude-GLM，ai.2 为 Kimi K3.1 Pro，ai.3 为 mcode M4，ai.5 为 agy Opus 5.5，ai.6 为 opencode DeepSeek 批量席，ai.7 为 agy Gemini 组长预备兼中等活。21:00 节已取代现行文件残留的「opencode／DeepSeek 已退役」。 [现行职责](/workspace/team/wt-tmux-dir/docs/tmux/ROLES.md) · [近期裁定](/workspace/team/wt-tmux-dir/docs/tmux/DIRECTION.md)
- 正常回执链通过。组员用 `tmux-bridge` 直报 ai:0.5 并核送达，组长仅在 DECIDE、整件收尾、规矩内无法解决的卡点直报编排者。依据为 08:42、20:28 节。

**必改清单**

1. **契约未兑现｜组长可被派小段实现。** 草案只禁「大段实现」，沿用 20:32 节的措辞。按本次评审要求，明确当值组长只调度、裁定和把关，任何实现代码均交实现席。
2. **正常路径可误放｜红线和合入门禁只有概括。** 将「红线不变」「门禁核验与合入」改为明确条款或准确引用。写清删用户数据、花钱、以用户名义对外发送、启用策略、恢复外网出口须本人批准，PR 评论也受对外发送授权约束。密钥、麦蕊原始返回和私有样本不得交给外部模型，麦蕊结果只出获准的字段名和计数。仅允许普通 merge，禁 rebase、强推和 admin 绕过，合入须同一头 SHA 最新检查全绿且非作者评审通过。 [DIRECTION 13:58、21:12、21:28 节](/workspace/team/wt-tmux-dir/docs/tmux/DIRECTION.md) · [威胁模型「硬红线」](/workspace/team/wt-tmux-dir/docs/threat-model.md)
3. **契约未兑现｜两条换模流程共用触发条件。** 草案同时要求 ai.5 先写交接再手切、qwatch 触线即自动切。按 21:40 节明确 qwatch 主流程、核页脚后通知及自动切回，写清交接何时就绪、何时才手动接管。ai.7 临时接任时，还须明确组员回执地址、直报署名和合入权限，解决固定发 ai:0.5 与 ai.7「不派合入」的冲突。 [DIRECTION 21:00、21:40 节](/workspace/team/wt-tmux-dir/docs/tmux/DIRECTION.md)
4. **分工含糊｜ai.3／ai.6 同盯 CI，ai.6／ai.7 都接大 diff。** 每单指定唯一负责人，明确 ai.6 批量统计与初筛、ai.3 独立实跑与 CI 收尾、ai.7 深度对证。写清 ai.7 代 Kimi 反证仅在限额或满载时启用，并同步到「分段送审」条款。 [职责草案「席位表」「跨席规则」](/workspace/team/wt-tmux-dir/docs/tmux/ROLES-v2-draft.md)

全程只读，未修改文件或执行部署、取数、推送。