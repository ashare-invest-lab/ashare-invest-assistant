# RCPT-GUARD-1210：回执输入框的两道机械卡口

- 2026-12-10 MST｜ai.3（DeepSeek）｜分支 `ds/RCPT-GUARD-1210`（自 `origin/main@050ece4b`）｜任务 `RCPT-GUARD-1210`
- 结果文件：`done/RCPT-GUARD-1210/RCPT-GUARD-1210.result.md`

## 根因

`tmux-bridge` 的 `message`／`type` 按原设计**只输入文字、不回车**；回车靠成员另发 `keys Enter`。成员忘发，或组长窗格忙时回车被吞，均无任何检查。用户 08:31 指出 ai.0 把回执留在 ai:0.5 输入框没有提交，已多次发生。

## 卡口一：`tmux-bridge send` 自带核验

- `send <target> <text>`：read → 带 `[tmux-bridge from:… id:…]` 头输入 → read → Enter → **8 秒内复核目标窗格输入区**。
- 复核用与守护相同的输入区解析：只取最底部 `›`／`❯` 提示后的文本；若仍含**本条** `id:…`，再补一次 Enter，**最多 2 次**。
- 三次 Enter 后 id 仍在输入区：**退出码 2**，stderr 打印 `STUCK`（含 id 与目标窗格）。
- `message`／`type` 单用时 stderr 打印「请改用 send」；不改变原有行为（只提示，不自动回车）。
- 改动前备份：`~/.local/bin/tmux-bridge.bak-1210`（原 7398 字节）。
- 源文件副本：`docs/tmux/tmux-bridge`。

## 卡口二：`rcpt-guard` 组长窗格守护

- 常驻循环，每 **15 秒**读 `ai:0.0`–`ai:0.5` 各窗格输入区（只取最底部 `›`／`❯` 提示后的文本）。
- 仅当输入区含 **`[tmux-bridge from:`** 且**连续两次内容完全相同**时，补一次 Enter。
- **同一内容最多补 3 次**，之后记 `stuck`，不再动作，直到内容变化。
- 不含该标头的输入（人在打字、界面提示语）**一律不碰**；不发送会清空/改写输入框的按键。
- 日志 `~/.local/state/tmux-bridge/guard.log`：每行仅 `UTC 时间<TAB>窗格<TAB>id<TAB>动作(enter|stuck)`，不记正文。
- 启动/停止/状态：
  - `rcpt-guard start`（`start_new_session` 后台；pid 写 `guard.pid`，stdout/stderr 写 `guard.out`）
  - `rcpt-guard status` / `rcpt-guard stop` / `rcpt-guard run`（前台，测试用）
- 可配置环境变量（生产默认值）：`RCPT_GUARD_TARGETS`=`ai:0.0,…,ai:0.5`、`RCPT_GUARD_INTERVAL`=15、`RCPT_GUARD_LOG`、`RCPT_GUARD_PID`、`RCPT_GUARD_TMUX`=`/usr/local/bin/tmux`。
- 源文件副本：`docs/tmux/rcpt-guard`。

## 安装

```bash
install -m 755 docs/tmux/tmux-bridge ~/.local/bin/tmux-bridge
install -m 755 docs/tmux/rcpt-guard  ~/.local/bin/rcpt-guard
~/.local/bin/rcpt-guard start
~/.local/bin/rcpt-guard status
```

回滚：`rcpt-guard stop`；`cp ~/.local/bin/tmux-bridge.bak-1210 ~/.local/bin/tmux-bridge`；`rm -f ~/.local/bin/rcpt-guard`。

## 开机／重启拉起

任选其一（示例，按本机用户环境安装）：

1. systemd user unit `~/.config/systemd/user/rcpt-guard.service`：

```ini
[Unit]
Description=rcpt-guard (submit pending tmux-bridge receipts)
[Service]
ExecStart=%h/.local/bin/rcpt-guard run
Restart=always
RestartSec=5
[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now rcpt-guard
loginctl enable-linger "$USER"   # 需要未登录时也运行则开启
```

2. crontab：`@reboot /home/ys0210/.local/bin/rcpt-guard start`

守护自己用 `guard.pid` 去重；`start` 不会重复拉起。`guard.log` 只在有动作时创建/追加；`guard.out` 存放启动器输出。

## 自验（2026-12-10，假窗格；生产守护不受影响）

测试环境：独立 tmux 会话 `rcpt-test`，0.0 跑假提示循环（`› ` + `read`，回车即打印 `SUBMITTED` 并给新提示），0.1 跑 `› ` + `sleep 300`（不读输入）。测试守护用 `RCPT_GUARD_TARGETS=rcpt-test:0.0`、独立 `/tmp` 日志；测试后已 kill 该会话。

| # | 验证 | 实测 |
|---|---|---|
| ① | 只 `message` 不回车的假回执 | `message` 于 ~15:38:04Z 输入；守护日志 `2026-12-10T15:38:32Z rcpt-test:0.0 0cf3851a enter`；假窗格出现 `SUBMITTED`（计数 1），输入区标头消失；≤30s 内提交。`message` 同时打印「警告: message 不回车, 请改用 send」。 |
| ② | 人手输入（不含标头）不被碰 | 直接 `tmux send-keys -l "human draft"`（不回车）；守护 25s 内无日志、无动作；`human draft` 仍在提示后，未提交（`SUBMITTED` 计数保持 ① 的 1）。 |
| ③ | `send` 卡住返回 2 并打印 STUCK | 对假 `›`+`sleep` 窗格执行 `tmux-bridge send`：`rc=2`，stderr `tmux-bridge: STUCK: id=5a0db387 still in input of %53 after 3 Enter`。 |

生产守护：`rcpt-guard start` 后 pid 48740，targets `ai:0.0`–`ai:0.5`，`status` alive=True；无人为回执时 `guard.log` 尚无动作，`guard.out` 为空。

## 安全与限制

- 守护只认 `[tmux-bridge from:` 标头；无标头输入（人、提示语）一律不动作；同一内容 3 次上限不放宽。
- 日志只记时间、窗格、id、动作；不记正文，不含口令/令牌/cookie/DSN/证券代码/价格/持仓/金额/user_id/licence_id。
- 输入区解析依赖 opencode 的 `›`／`❯` 提示与分隔线；目标窗格需是正常 TUI 输入框。`tmux-bridge send` 的复核同样只认输入区，不把历史里的 id 当未提交。
- `message`／`type` 仅加警告，不自动回车；未升级的调用方仍可能留下未提交文本，由 `rcpt-guard` 兜底。
- 本文件与脚本副本只含机制说明；完整自验时间线见结果文件。
