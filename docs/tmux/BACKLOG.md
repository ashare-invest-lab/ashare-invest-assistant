# tmux 组取活清单（编排者维护，Git 版为准；box 上旧 rules/TMUX-BACKLOG.md 作废）
更新：2026-12-09 13:22 MST

## Claude（写代码）
1. U10-CLOCK-1209：修 test/BE-A19-accept 上 U10 的冻结时钟与 FastAPI 0.162 冲突（/risk-controls/events 的 since 注解）。只改该用例或其夹具，不改实现；改完用 run-verify.sh 证明 U10 在「实现缺失」下仍是因为业务断言红，而不是因为夹具报错红。推 test/BE-A19-u10fix，回一行。
2. BE-A19 独立复核：后端分支名到了就跑（编排者写在 DIRECTION）。
3. G12-ALERT-1209：契约到了 docs/tmux/contracts/G12-ALERT-1209.md 就写，只推分支。

## DeepSeek（批量、只读）
1. DS-LINT-1209：ruff + mypy 报错归类计数，标近两周改动文件。docs/reviews/DS-LINT-1209.md
2. DS-CHANGELOG-1209：12-01 以来合入 main 的 PR，一行一个。docs/reviews/DS-CHANGELOG-1209.md
3. Claude 推分支前的机械预检（见 DIRECTION 12:58 节第 4 条）。

## mcode 自己
- G1BF 续批，完了做 G12-RENEW（北京 12-15 17:10 截止）。
- 清单上没有能派的活，或某窗格闲置超过 30 分钟：在 tmux/board 推一行「时间｜IDLE｜哪个窗格闲｜需要什么」，这一推会叫醒编排者补单。不要停下来干等。
