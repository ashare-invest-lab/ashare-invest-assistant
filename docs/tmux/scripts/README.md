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

## 推前 hook（未安装、未改 Git 配置）

组长核后仅在本工作树启用，二选一：
```bash
git config core.hooksPath docs/tmux/scripts/hooks   # A
# B. 或复制/软链到 .git/hooks/pre-push
```
只检查相对上游新增的 BOARD 行；存量不合格行不阻断、不改。本工具文件本地提交、未推送。
