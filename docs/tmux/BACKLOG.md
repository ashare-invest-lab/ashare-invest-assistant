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

## 12-09 21:50 补单（编排者）
- BE-RETRY-UNCERTAIN-1209（ai.1，FIX3-SPOT 后接）：主线＝补采不留缺口。现状：预留保护（prior_reservation）把「网络结果不明／200 空」的码日永久拦住不再重试（G1BF 剩 12-08=4、12-09=2）。目标：对这两类结果做按码日有界重试（次数、间隔上限写明出处或标「未验证」）＋审计记录，不清已有保留、不改历史行。先写一页方案 docs/tmux/BE-RETRY-UNCERTAIN-PLAN.md，ai.2 对抗反证（照这样修缺口会不会真消失、会不会重复扣额度）通过后再写代码；测试只用虚构码 999991–999995；推分支开 draft PR，不自合。做完 tmux-bridge 回执 ai:0.5 并核送达。

## DAILY-REPORT-NOSOURCE-ROOT-1210（编排者 02:55 MST 入队，排在 BE-RETRY-UNCERTAIN-IMPL、QUOTES-FAIL-RULE 之后）
- 主线：日报自 12-03 起每天 partial，每只股票固定 20 项 no_source（close_qfq、rsi、pe_ttm_pit、limit_up_count 等）+ market_regime_idx 等 5 项。编排者裁定：不认作「常态」，属功能未做完。
- 目标：逐项分类（数据没采／采了没接通／功能没做完／按设计不做），同根因合组，出一份根治方案（先查成熟开源项目做法），交非作者反证。
- 边界：只读起步，不调麦蕊；输出不含证券代码。依据 done/DAILY-GAP-CHECK-1210。
