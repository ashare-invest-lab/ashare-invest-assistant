# ROOT-1209 外部调研 5 问（EXTERN-STUDY-ROOT1209）

- 2026-12-10 MST｜ai.3（DeepSeek）｜依据：ROOT-1209-plan.md（`orch/tmux-direction@8e57d6ae`）§2「外部做法」与进度节 10:01 MST「外出学习偏差 5 问追加到 tasks/extern-study-questions.md 末节」。
- **未找到**：原 `tasks/extern-study-questions.md` 在 `origin/main`、`origin/orch/tmux-direction`、`origin/tmux/board` 均不存在；原题措辞与原文无法取得。本文件按计划 §2 列出的 5 个外部学习条目（Qlib 2 项、Backtrader 1 项、vn.py 2 项）重建题目并作答；以下出处均已按计划给出的固定提交/文档复核。
- 每题写：出处、结论、对本项目取舍、未验证项。只做调研，不改代码。

## Q1 Qlib 多轮补采：如何避免单标的失败拖垮整批？

**出处**
- [Qlib `scripts/data_collector/base.py@8a165037`](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/scripts/data_collector/base.py)：`BaseCollector` 的 `max_collector_count`（默认 2）；`collector_data()` 按轮循环，每轮 `_collector(instrument_list)` 只把 `_simple_collector` 结果非 `NORMAL_FLAG` 的 symbol 收进 `error_symbol`，下一轮只重取这些 symbol；`check_data_length` 不足的 symbol 进 `mini_symbol_map`（`CACHE_FLAG`）并在后续轮重取；单标的失败不会抛停整批；最后仍不足的只记 warning。

**结论**
- 采集框架把「失败/不足」当作可重试集合，**有界轮次**（默认 2）后停止；正常 symbol 不重复取；单点失败不阻断其余；轮次上限明确。

**对本项目取舍（G1）**
- 采用「页级隔离 + 有界重试」：只对失败/空/结果不明的页重试，正常页不重发；轮次上限固定并写进方案（本项目的次数/间隔仍需裁定，见未验证）。
- 保留现有硬停（HTTP 503、HALT/STOP、熔断）与出箱/额度记账；不做「整组重发」或「无限重试」；partial 的自动续跑仍按 DU-1a A10 保持不自动、走既有 reopen CLI（须批）。
- 复用本项目已有 `daily_bars_*` 的页隔离/补采路径，不新增旁路；重试登记与审计沿用新意图账本。

**未验证**
- 本项目可接受的重试轮次/间隔（Qlib 的 2 轮只是外部默认，不可直接照搬）；页级失败与 503/HALT 的边界；与既有 call-cap/额度账本的交互需在方案里实测。

## Q2 Qlib 复权因子：`factor=adjclose/close`、缺 adjclose 置 1、`$close/$factor` 还原，怎么取舍？

**出处**
- [Qlib `scripts/data_collector/yahoo/collector.py@8a165037` L455-472](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/scripts/data_collector/yahoo/collector.py#L455-L472)：`YahooNormalize1d.adjusted_price` 中 `df["factor"] = df["adjclose"] / df["close"]`（并 `ffill`）；若数据里没有 `adjclose`，`df["factor"] = 1`；随后价格乘 factor、量除 factor；`_manual_adj_data` 再把价格按首日 close 归一。
- [Qlib Data Layer 文档](https://qlib.readthedocs.io/en/latest/component/data.html)：Qlib 的价量是调整后价格（首日归一为 1），`$close / $factor` 可还原原始 close；并说明停牌时 OHLCV/factor 置 NaN。

**结论**
- Qlib 的 factor 是**采集归一化阶段的固定产物**，与价格同批落库；缺 adjclose 时用 1 兜底，是一种「源端缺失的降级」；factor 表达的是源端调整比例，不是除权事件的独立账本。

**对本项目取舍（G2）**
- 保持本项目既定口径「**缺因子不以 1 补齐**」（`G-ARCH-extern-gap-r2.md:58` 的取舍）：缺事件/缺快照时返回空与缺口，不用 1 假装有因子。
- 因子生产仍走本地事件链（除权事件 → `ex_rights` 依赖版本 + none 日线 → `produce_adjust_factors`），并把写方/白名单补上；Qlib 的 `factor` 可作为交叉校验/外部对照，不作为 PIT 主来源。
- `f`（麦蕊前复权行情）只作验证基准与个股页 qfq 读源；其「全史随基准日重写」不适合直接喂 PIT 版本链，若要直连须单独立项（规模按 L4），不得复用本方案的 L3 假设。
- 前端 qfq→none 回落保留，直到 G2 读回通过。

**未验证**
- 结果不明/缺 adjclose 的标的在本项目 qfq 读口的实际表现；`f` 的复权基准日、字段与可见时点（T003 补测未做）；「1 兜底」与「失败即空」的边界在真实上游的分布。

## Q3 Backtrader 周K重采样：`resampledata(timeframe=Weeks)` 如何对齐？

**出处**
- [Backtrader Data Resampling 文档](https://www.backtrader.com/docu/data-resampling/data-resampling/)：`cerebro.resampledata(data, timeframe=bt.TimeFrame.Weeks, compression=1)` 由日K聚合周K；`compression` 可把 n 根合成 1 根；`bar2edge` 默认 True（按时间边界对齐）、`adjbartime` 默认 True（用边界时间作 bar 时间）、`rightedge` 默认 True（用右边界）、`boundoff` 可偏移边界。文档示例：日K→周K、周K 3 合 1。

**结论**
- Backtrader 周K是按**时间边界**聚合（不是「每 7 天滑窗」），默认用右边界作 bar 时间；聚合前先定时间框架/边界，再压缩；不是简单按自然周截断。

**对本项目取舍（G3）**
- 周K从日K按**交易日历/周边界**聚合：周开=周内首个交易日开、周收=周内最后交易日收、高低=周内极值、量额求和；bar 时间取右边界（周末交易日），与 Backtrader 默认一致。
- 停牌/节假日不得用零填充拉低 low/量；无交易日的周按日历规则处理并标注，不用 7 天滑窗。
- qfq 周K必须「先日K复权，再聚合」，不得先聚合后复权；这与计划 G3 验收第 2 条一致。
- hfq/none 周K同口径；none 周K可先做（不等 G2）。

**未验证**
- 本项目交易所日历的周边界与 Backtrader 的通用时间边界是否完全一致；停牌周、跨节假日周的实际页面口径；`rightedge` 与现有读口 `bars_read` 的字段/时区映射。

## Q4 vn.py CTA：init/start 两阶段生命周期与人工逐步操作，怎么取舍？

**出处**
- [vnpy_ctastrategy `engine.py@7a8768de` L679-735](https://github.com/vnpy/vnpy_ctastrategy/blob/7a8768de9784dda35a7b261a7ade1dbfbff50919/vnpy_ctastrategy/engine.py#L679-L735)：`init_engine()` 初始化数据服务、加载策略类/配置/数据并注册事件；`init_strategy()`/`_init_strategy()` 先查 `strategy.inited`，执行 `on_init`、恢复变量、订阅行情，最后置 `inited=True`；`start_strategy()` 若未 `inited` 直接拒绝（「请先初始化」），若 `trading` 拒绝（「请勿重复操作」），执行 `on_start` 后置 `trading=True`；`stop_strategy()` 执行 `on_stop`、置 `trading=False`、撤全部活动委托、同步数据；`remove_strategy()` 在 `trading` 时拒绝（「请先停止」）。
- 同文件 UI/引擎调用链：策略由人在界面逐步执行「初始化→启动→停止→移除」，不是自动放行。

**结论**
- 成熟实现把「初始化/校验」与「启动/交易」严格分开，并在每一步做状态守卫（未初始化不能启动、运行中不能重复启动/移除、停止先撤单）；状态是显式的 `inited`/`trading`。

**对本项目取舍（G6）**
- 采用两阶段：先初始化/校验（加载 `config.spec`、`kind=rule_template`、依赖输入、可见时点、许可/回执），再启动（置 active/trading）；未通过初始化不得启动。
- 状态守卫：draft/approved/published、simulating/published/system_only 分开；重复启动/移除前先停止并撤单；simulating 可产信号、H-01 system_only 需 published；实盘启用仍须用户本人批准。
- 人工逐步操作 + 明确日志/状态回读；不把「合入」当启用，验收以用户入口读回为准。

**未验证**
- 本项目 status 与 `inited/trading` 的精确映射；S-01 v4 的 `config.spec` 与 G1–G7 重跑；模拟实例能否进入现有初选（计划称两处只看 `status='active'`，需按实际代码复核）。

## Q5 vn.py PaperAccount：独立模拟账户（实盘行情、本地撮合、不碰真钱），怎么取舍？

**出处**
- [vnpy_paperaccount README@1167dec5](https://github.com/vnpy/vnpy_paperaccount/blob/1167dec502331c3f4385972631de2e89dac80f71/README.md)：PaperAccount 是本地仿真交易模块，用户通过 UI 基于**实盘行情**做本地化模拟交易；独立模块，模板/安装独立，不接真实资金。

**结论**
- 模拟交易被做成独立模块：行情是真、撮合在本地、资金是虚拟；与实盘账户/通道隔离，避免把模拟当实盘。

**对本项目取舍（G6/G7）**
- 模拟/演练走独立 paper/simulating 路径，使用真实行情、本地撮合、虚拟资金；与 live 通道、真实委托、真实回执隔离。
- 策略启用分级：draft→approved→published 的审核链不变；simulating 只用于产信号/演练，不等同实盘；H-01 system_only 走系统挂载且需 published；任何 live/真实资金动作须用户本人批准。
- 页面/日志明确标注「模拟」与数据时点，避免把 paper 结果当实盘业绩。

**未验证**
- 本项目是否已有等价 paper 账户/撮合口径；模拟成交的滑点/费用/停牌处理；与 G6 现有 `simulating` 实例的实际接线。

## 未找到与未验证汇总

- **未找到**：原 `tasks/extern-study-questions.md` 在 `origin/main`、`origin/orch/tmux-direction`、`origin/tmux/board` 均不存在；计划进度节只留「10:01 追加 5 问」的记录，原始 5 问题措辞无法取得。本题按计划 §2 的 5 个外部学习条目重建（Qlib base/collector、Backtrader resample、vn.py CTA/PaperAccount）。
- **未验证**：Qlib 轮次/间隔对本项目 G1 的可接受值；Qlib factor 对本项目 qfq 读口的分布；Backtrader 周界与交易所日历的差异；vn.py 两阶段与本项目 status 的映射；PaperAccount 与本项目模拟账户的等价性。以上均需在 ROOT-1209 方案定稿前用只读探针/测试补齐。
- 本文件只做外部做法调研，不改变 ROOT-1209 方案结论；取舍以计划/编排者裁定为准。
