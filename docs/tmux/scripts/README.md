# board_lint（tmux/board 新增行五列检查）

依据：DIRECTION@8f075a25（2026-12-12 11:30 MST）第 4 条。每行固定：
`- YYYY-MM-DD HH:MM MST｜单号｜DONE/BLOCK/WIP/PASS/DECIDE｜一句结论｜路径`

严格模式：新增行逐个都须五列，**新增空白行也拒**；只查新增行，存量不改。

## 文件

- `board_lint`：检查器（Python 3，无第三方依赖）。stdin 逐行或 `--git-diff` 按 hunk 内 `+` 取新增内容（hunk 内以 `++` 开头的内容不当文件头略过）。
- `test_board_lint.sh`：stdin 通过/拒绝、`--git-diff`、`++` 坏内容、上游缺失、hook 行为与语法，共 25 项。
- `hooks/pre-push`：只拦 `refs/heads/tmux/board`；读 stdin 旧→新 SHA，对 `docs/tmux/BOARD.md` 仅新增行调 `board_lint`；不合格、上游对象取不到或 diff 失败均 exit 非零；其他 ref 放行。

## 调用

```bash
python3 docs/tmux/scripts/board_lint < added_lines.txt
python3 docs/tmux/scripts/board_lint --git-diff <OLD_SHA> <NEW_SHA> --path docs/tmux/BOARD.md
bash docs/tmux/scripts/test_board_lint.sh
```

## 推送前检查

已在 `.worktrees/tmux-board` 启用工作树专属 `pre-push`。只检查推往 `refs/heads/tmux/board` 的新增记录。历史行保持原样，其他工作树沿用原配置。

同一工作树可用下列命令核查安装范围及实际路径。

```bash
git config --show-scope --get core.hooksPath
git rev-parse --git-path hooks/pre-push
```

重建看板工作树后，先确认分支为 `tmux/board`，仓库已启用 `extensions.worktreeConfig`，并确认没有其他生效的 hook 需要保留。在该工作树根目录执行：

```bash
git config --worktree core.hooksPath "$PWD/docs/tmux/scripts/hooks"
```
