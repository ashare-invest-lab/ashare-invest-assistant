# G-STRAT-1128b 候选信号门槛复核

选取 S-01 正式卡 v4 和 S-02 的 T-R71 盘后草稿。两张卡均保持 `draft`。S-01 的 13 条规则通过同版本离线夹具；S-02 的 12 条草稿规则中，11 条可复算，结构止损 X1b 仍阻断整卡验收。

## 选择依据

以本轮补证前的逐卡盘点为基线。原盘点汇总的三项各计一缺：缺同版本业务 golden、至少一项参数出处或有效性待证、卡面所需键未全 verified。同分按原盘点的补证顺序；原文将 S-02 与 S-04 并列，两者再按草稿依赖中未具 verified 证据的登记键数排序。共同资格、供值及组合层缺口另列，避免重复计数。依据 `docs/strategies/G-STRAT-1128-shadow.md:69`、`docs/strategies/G-STRAT-1128-shadow.md:76`。

| 排名 | 卡 | golden 缺 | 参数缺 | 键缺 | 合计 | 区分依据及原盘点位置 |
|---:|---|---:|---:|---:|---:|---|
| 1 | S-01 | 1 | 1 | 0 | 2 | v4 有内嵌夹具，8 个声明键均为 verified_doc。见 `docs/strategies/G-STRAT-1128-shadow.md:31`。 |
| 2 | S-02 | 1 | 1 | 1 | 3 | 技术草稿待证 3 键（均额、宽度、环境），结构锚 QFQ-1 待实现。见 `docs/strategies/G-STRAT-1128-shadow.md:38`。 |
| 3 | S-04 | 1 | 1 | 1 | 3 | 除上述 3 键外还缺封板、20 日封板次数；QFQ-2 待实现。见 `docs/strategies/G-STRAT-1128-shadow.md:45`。 |
| 4 | W-02 | 1 | 1 | 1 | 3 | 带宽及其分位、均额、宽度、环境待证，另缺 I1 角色和 X4 的 R 口径。见 `docs/strategies/G-STRAT-1128-shadow.md:52`。 |
| 5 | L-04 | 1 | 1 | 1 | 3 | 目录和知识卡的 250/20 日口径待选；无参考夹具，截面、行业时点与月度组合待补。见 `docs/strategies/G-STRAT-1128-shadow.md:59`。 |

## 同版本 golden

[虚构夹具](golden.yaml)独立给定输入和期望。[检查脚本](check_G-STRAT-1128b.py)读取当前卡文与注册键，调用 `app.strategy.cards.dsl.parse`、`Interpreter.evaluate` 逐条比对真、假、未知；持仓上下文规则在空仓时不适用。再调用 `app.strategy.cards.fixtures.calculate`，核对候选信号状态、动作、命中顺序、不可执行原因及方向。期望值只参与结果比对。

`golden.yaml` 按规则 ID 冻结 S-01 `strategy-spec` 与 S-02 T-R16 §7 的表达式，求值前逐条核对，漂移时报告规则 ID 并退出 1；下表最后三项仅在内存中改动来源文本。

| 版本及范围 | 虚构场景 | 实际结果 |
|---|---|---|
| S-01 v4。校对两块的 key、version_no 与完整规则 ID，读取当前卡内全部 10 例 | FX1–4 入场、不触发、10 根 K 缺数、指数否决；FX5–8 一字涨停、停牌、T+1、时间退出；FX9–10 分别命中 C1、C2。另加可卖量充足的一字跌停卖出例 | 11 例一致，13/13 条均有真值见证。FX3 的 E1、F1、C2 为 null；停牌和涨跌停保留候选信号，返回对应方向的 SUSPENDED 或 LIMIT_LOCKED。 |
| S-02 T-R71，无可导入 version_no。保留草稿 §7 的哈希校验，从其引用的 T-R16 §7 提取表达式，参数取当前 T-R71 §22 | 9 例涵盖 T−2 超卖、−8% 等号、RSI=30 与前高等号、上市不足、历史 RSI／均额缺失、F25 否决及缺失、停牌、一字涨跌停、反证、失效及比例／时间退出 | 11/12 条可执行规则均有真值见证。原样解析第 12 条 X1b 返回 `dsl_unknown_symbol`。聚合比对限于 11 条的内存测试配置；整卡 golden 未通过。 |

夹具给定截至求值点的特征、持仓上下文和方向性封板标志。S-02 的均额、F25 与 RSI 序列是求值器输入；MISSING 例只给当日 RSI 标量，访问旧偏移得到 null。快照实际供值、RSI 固定起点、30 根预热、全平盘返回 null、QFQ-1 冻结及顺延仍需后端证据。S-01 的 10 根缺数例验证了规则窗口缺失，25 根预热在调用入口的实施仍待验。两卡的夹具均不验证撮合或成交。

从仓库根目录用带 PyYAML 的 `ckvenv` 解释器运行下列命令。该环境缺 Pydantic，脚本先在其中运行真实 DSL，再用相邻的本地 `codex-backend-venv` 运行完整求值器并传递优化标志。其他布局可用 `--engine-python` 指定已有后端依赖的解释器。依赖或核对失败均返回非零。

```sh
python -B docs/strategies/G-STRAT-1128b/check_G-STRAT-1128b.py
python -B -O docs/strategies/G-STRAT-1128b/check_G-STRAT-1128b.py
```

在上述任一命令末尾加 `--tamper 名称` 可重放单项篡改。两种模式分别得到相同结果。

| 篡改 | 检出的实际差异 | 退出码 |
|---|---|---:|
| s01-rule | FX1 期望删去 E3，求值仍命中 E3 | 1 |
| s01-age | FX1 输入上市年龄降至 59，F2 不再命中 | 1 |
| s02-rsi | T−2 的 RSI 从 29 改成 30，三根均未超卖，E1 消失 | 1 |
| s02-stop | 止盈例删去期望 X2，求值仍命中 X2 | 1 |
| s01-expr-e1 | S-01 E1 入场阈值改为 `p.rs_min - 0.001`，表达式漂移 | 1 |
| s02-expr-e2 | S-02 E2 入场阈值改为 `-p.drop_5d + 0.001`，表达式漂移 | 1 |
| s02-expr-x4 | S-02 X4 持有日数阈值改为 `p.max_hold - 1`，表达式漂移 | 1 |

验收时递归运行 `docs/strategies` 下全部 17 个 `check_*.py`，普通及 `-O` 模式各一次，34 次退出码均为 0。F21 按脚本离线分支报告 `skipped_no_db`，实库覆盖仍未核验。上述七项独立篡改在两种模式下各跑一次，14 次均在预期规则处返回 1。

## 参数出处

逐参数分级针对取值出处。「有据」须有仓内登记的公开 URL 对应相同用途的取值；「机制有据数值未验证」表示仓内公开记录仅支持机制、其他口径或相邻取值；「仓内定义」有可定位的内部定义；找不到出处或尚未裁定记「未验证」。两卡所有策略参数在 A 股的样本外有效性均未验证。以下定位为仓库相对路径，公开文献只引用仓内已登记的 URL，未联网重验。

### 具名默认参数

| 卡及参数 | 值 | 当前卡位置 | 出处分级 | 取值依据及边界 |
|---|---:|---|---|---|
| S-01 `rs_min` | 0.15 | `docs/strategies/cards/st_pullback_ma.md:122` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:46`。 |
| S-01 `touch_pct` | 0.01 | `docs/strategies/cards/st_pullback_ma.md:123` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:47`。 |
| S-01 `shrink_ratio` | 0.7 | `docs/strategies/cards/st_pullback_ma.md:124` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:48`。 |
| S-01 `exit_confirm_days` | 2 | `docs/strategies/cards/st_pullback_ma.md:125` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:49`。 |
| S-01 `hard_stop_pct` | 0.08 | `docs/strategies/cards/st_pullback_ma.md:126` | 机制有据数值未验证 | Syu 等把 8% 列入扣费收益的动态止损网格；本卡用固定收盘价比例。见 `docs/strategies/T-R74/param_audit.md:50`。 |
| S-01 `time_stop` | 5 | `docs/strategies/cards/st_pullback_ma.md:127` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:51`。 |
| S-01 `min_amount` | 50000000.0 | `docs/strategies/cards/st_pullback_ma.md:128` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:52`。 |
| S-01 `min_list_days` | 60 | `docs/strategies/cards/st_pullback_ma.md:129` | 机制有据数值未验证 | 国证方案采用 45 个交易日；本卡 60 日的取值另见 `docs/strategies/cards/st_pullback_ma.md:19`（含 URL）。见 `docs/strategies/T-R74/param_audit.md:53`。 |
| S-01 `slippage_bp` | 10.0 | `docs/strategies/cards/st_pullback_ma.md:130` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:54`。 |
| S-02 `rsi_os` | 30.0 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:176` | 有据 | Gerritsen 给出 RSI<30；文中用简单均值，Wilder 算法及效果另待验。见 `docs/strategies/T-R74/param_audit.md:129`。 |
| S-02 `drop_5d` | 0.08 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:177` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:130`。 |
| S-02 `stop_pct` | 0.03 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:178` | 有据 | Clare 等实测过 3% 入场跌幅止损；仅支持阈值出处。见 `docs/strategies/T-R74/param_audit.md:131`。 |
| S-02 `tp_pct` | 0.06 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:179` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:132`。 |
| S-02 `rsi_exit` | 55.0 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:180` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:133`。 |
| S-02 `max_hold` | 5 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:181` | 机制有据数值未验证 | Li、Tam 使用固定持有期 5 日；本卡在可提前退出条件下使用最大持有期。见 `docs/strategies/T-R74/param_audit.md:134`。 |
| S-02 `min_amount` | 50000000.0 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:182` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:135`。 |
| S-02 `min_list_days` | 60 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:183` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:136`。 |
| S-02 `slippage_bp` | 10.0 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:184` | 仓内定义 | 已登记内部初值。见 `docs/strategies/T-R74/param_audit.md:137`。 |

公开原文可由上述仓内登记定位。S-01 的 8% 动态止损网格及 45 日指数筛选只提供机制旁证。[止损网格 §3.2](https://www.mdpi.com/2227-7390/9/10/1093) · [深证次新股指数编制方案](https://www.cnindex.com.cn/docs/gz_399678.pdf)

S-02 的超卖阈值和收盘价差均值算法见 Gerritsen §2.1.7；3% 止损见 Clare 等表 4B；固定持有期和收益观察窗见 Li、Tam §2.1。后者也支持 S-01 的 20 日收益窗。S-01 的均线窗口另见 Lam 等 §3.4。[RSI](https://research-portal.uu.nl/ws/files/23204603/chartists.pdf) · [止损比例](https://openaccess.city.ac.uk/id/eprint/17842/8/BLACKBOX%20%20%20SSRN-id2126476.pdf) · [持有期及收益观察窗](https://www.mdpi.com/1999-4893/11/11/170) · [均线窗口](https://www.mdpi.com/2227-7099/7/3/92)

### 固定规则、预热及核查参数

同一取值在不同用途分别登记。下表按行计数，表内标为一组的值共享位置、用途和分级。公共交易制度、成本档、环境因子内部公式及跨卡研究网格沿用原登记，参见 `docs/strategies/T-R74/param_audit.md:71`、`docs/strategies/T-R74/param_audit.md:150`。具名默认与固定项分别汇总。

| 卡及项目 | 值 | 位置 | 出处分级 | 依据或限制 |
|---|---|---|---|---|
| S-01 E2/E3/I1/X1 均线窗口 | 5、10、20 根 | `docs/strategies/cards/st_pullback_ma.md:136` | 有据 | 均线研究采用这三个窗口，T-R74 第 55–57 行。 |
| S-01 E1 动量窗口 | 20 根 | `docs/strategies/cards/st_pullback_ma.md:133` | 有据 | 收益观察期有文献取值，T-R74 第 58 行。 |
| S-01 E4 缩量均额窗口 | 5 根 | `docs/strategies/cards/st_pullback_ma.md:142` | 仓内定义 | 含 T。 |
| S-01 F1/C2 均额窗口 | 20 根 | `docs/strategies/cards/st_pullback_ma.md:144` | 仓内定义 | 最近有效 K。 |
| S-01 C1 跌幅／偏移 | 单日 < −5% | `docs/strategies/cards/st_pullback_ma.md:150` | 仓内定义 | 严格小于。 |
| S-01 C2 放量 | >1.5 倍 | `docs/strategies/cards/st_pullback_ma.md:152` | 仓内定义 | 相对含 T 的均额。 |
| S-01 X3 有利幅度 | <1R | `docs/strategies/cards/st_pullback_ma.md:161` | 仓内定义 | R 的供值口径待证。 |
| S-01 卡预热 | 25 根有效 K | `docs/strategies/cards/st_pullback_ma.md:22` | 仓内定义 | 含缓冲。 |
| S-01 候选信号有效期 | 1 交易日 | `docs/strategies/cards/st_pullback_ma.md:165` | 仓内定义 | 只限本次候选信号。 |
| S-01 证伪窗口／超额门槛 | 5 日／行业超额中位数 ≤0 | `docs/strategies/cards/st_pullback_ma.md:57` | 仓内定义 | 需样本外证据。 |
| S-01 证伪数量／胜率 | n≥30／5 日胜率 <45% | `docs/strategies/cards/st_pullback_ma.md:58` | 仓内定义 | 模拟跟踪。 |
| S-01 参数邻域 | rs_min ±0.05、shrink_ratio ±0.1 | `docs/strategies/cards/st_pullback_ma.md:59` | 仓内定义 | 符号翻转检验。 |
| S-01 维度展示阈值 | 0.67／0.33 | `docs/strategies/cards/st_pullback_ma.md:164` | 仓内定义 | bullish／bearish。 |
| S-01 验证回看 | 120 交易日 | `docs/strategies/cards/st_pullback_ma.md:171` | 仓内定义 | 待运行。 |
| S-01 验证观察期 | 1、5 日 | `docs/strategies/cards/st_pullback_ma.md:172` | 仓内定义 | 待运行。 |
| S-01 验证最低样本数 | 30 | `docs/strategies/cards/st_pullback_ma.md:174` | 仓内定义 | 待运行。 |
| S-01 触发率边界 | 0 < rate ≤ 0.30 | `docs/strategies/cards/st_pullback_ma.md:176` | 仓内定义 | 下界见同文件下一行。 |
| S-02 RSI 周期 | 14 根 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:188` | 有据 | Gerritsen 使用 14 日，原文 URL 在本卡第 211 行。 |
| S-02 RSI 指标预热 | 28 根 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:188` | 仓内定义 | Wilder 固定起点。 |
| S-02 E1 超卖回看 | 3 根含 T | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:189` | 仓内定义 | 旧偏移须有数据。 |
| S-02 E2 跌幅窗口 | 5 根偏移 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:190` | 有据 | 文献收益窗见 T-R74 第 141 行。 |
| S-02 I1 失效低点 | 前 5 根，不含 T | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:85` | 仓内定义 | 逐日滚动。 |
| S-02 X1b 结构低点 | 候选日及前 4 根 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:88` | 仓内定义 | 冻结后跨日换算。 |
| S-02 E3/X3 偏移 | 前 1 根 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:191` | 仓内定义 | 对照前高／前收。 |
| S-02 C1 放量 | >1.5 倍 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:192` | 仓内定义 | 相对 F01。 |
| S-02 卡预热 | 30 根有效 K | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:193` | 仓内定义 | 与指标预热分别登记。 |
| S-02 候选信号有效期 | 1 交易日 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:194` | 仓内定义 | 次日有效。 |
| S-02 证伪观察期 | 3 交易日 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:195` | 仓内定义 | 扣费超额中位数条件见第 18 行。 |
| S-02 F1/C1 均额窗口 | 20 交易日，至少 15 根有效 K | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:46` | 仓内定义 | 停牌剔除，均额取整到元。 |
| S-02 持有首日计数 | 0 或 1 待裁定 | `docs/strategies/T-R71/S-02_st_oversold_rebound.md:96` | 未验证 | 尚无已裁定取值。 |

均线窗口及动量窗口的公开 URL 分别登记在 `docs/strategies/T-R74/param_audit.md:55`、`docs/strategies/T-R74/param_audit.md:58`；S-02 的 5 日收益窗口见 `docs/strategies/T-R74/param_audit.md:141`。具名参数的敏感性范围、步长沿用各行所引卡文。

| 分级计数 | 有据 | 机制有据数值未验证 | 仓内定义 | 未验证 | 小计 |
|---|---:|---:|---:|---:|---:|
| S-01 具名默认 | 0 | 2 | 7 | 0 | 9 |
| S-02 具名默认 | 2 | 1 | 6 | 0 | 9 |
| S-01 固定项／组 | 2 | 0 | 15 | 0 | 17 |
| S-02 固定项／组 | 2 | 0 | 10 | 1 | 13 |
| 合计 | 6 | 3 | 38 | 1 | 48 |

## 数据键与晋级证据

按 `feature_spec` §12 的当前显式状态逐键核对。S-01 的 8 个卡面键见 `docs/strategies/cards/st_pullback_ma.md:77`。S-02 的技术、资格、环境依赖见 `docs/strategies/T-R71/S-02_st_oversold_rebound.md:35`、`docs/strategies/T-R71/S-02_st_oversold_rebound.md:73`。下表合并同键，另标共同执行及目录分支。verified_doc 的适用上限为模拟，实际供值须核对来源和时点。

| 数据键 | 用途 | feature_spec 当前状态与位置 | 非 verified 键的晋级证据（来源、字段、校验、负责角色） |
|---|---|---|---|
| f.close_qfq | 两卡 | verified_doc · `docs/strategies/feature_spec.md:1049` | — |
| f.low_qfq | 两卡 | verified_doc · `docs/strategies/feature_spec.md:1051` | — |
| f.high_qfq | S-02 前高 | verified_doc · `docs/strategies/feature_spec.md:1050` | — |
| f.amount | 两卡，元 | verified_doc · `docs/strategies/feature_spec.md:1052` | — |
| f.list_days | 两卡，上市交易日 | verified_doc · `docs/strategies/feature_spec.md:1046` | — |
| f.is_suspended | 两卡，停牌状态 | verified_doc · `docs/strategies/feature_spec.md:1082` | — |
| f.market_regime_idx | S-01 指数环境 | verified_doc · `docs/strategies/feature_spec.md:1059` | — |
| f.limit_up_price | S-01 卡面，两卡执行 | verified_doc · `docs/strategies/feature_spec.md:1069` | — |
| f.limit_locked_up | S-01 卡面，两卡执行 | verified_doc · `docs/strategies/feature_spec.md:1073` | — |
| f.limit_down_price | 两卡卖出执行 | verified_doc · `docs/strategies/feature_spec.md:1070` | — |
| f.limit_locked_down | 两卡卖出执行 | verified_doc · `docs/strategies/feature_spec.md:1074` | — |
| f.rsi14 | S-02 | verified_doc · `docs/strategies/feature_spec.md:1053` | 后端仍须补三个偏移的固定起点 RSI，核对全平盘 null。 |
| f.amount_20d_avg | S-02 F1/C1 | 已登记，未显式标状态 · `docs/strategies/feature_spec.md:1034` | 数据负责人对同码同日定稿日线 a 与收盘快照 cje 核元；后端用交易日历、停牌字段和可见时间重放 20 日窗，核 14/15 根边界、停牌除分母和元取整。 |
| f.market_breadth | S-02 F25 输入 | 已登记，未显式标状态 · `docs/strategies/feature_spec.md:1057` | 数据负责人留存同日沪深 A 股成员、成交状态及收盘快照 pc；后端用日线 close、pre_close 重算分子分母，逐日对账停牌、平盘、除权和缺截面的 null。 |
| f.market_regime | S-02 V1 | declared · `docs/strategies/feature_spec.md:1058` | 数据负责人冻结可见的沪深300指数收盘与 F24 序列；后端逐日回放 MA20/60、宽度 20 日均值、0.5/0.4 严格边界、两日防抖、指数少于 45 根或宽度少于 15 个有效值的 null。 |
| f.is_st | 两卡共同资格 | 已登记，未显式标状态 · `docs/strategies/feature_spec.md:1047` | 主数据负责人提供交易所风险警示公告的代码、risk_flag、可见时刻及生效／撤销日；后端按时点重放变更前后和未知区间。 |
| f.is_delisting_period | 两卡共同资格 | 已登记，未显式标状态 · `docs/strategies/feature_spec.md:1048` | 主数据负责人对照交易所整理期／终止公告及 listing_status 起迄日；后端核首末交易日、摘牌后排除及未知覆盖。 |
| f.close_raw | 共同原价资格 | 建议键，未注册 · `docs/strategies/feature_spec.md:963` | 数据负责人提供可见的同码同日定稿原价 c、币种与单位；后端绑定正式键，核低价等号、除权日原价及缺 K。 |
| f.ann_risk_count_10d | S-02 的 N-01 产品前置 | §12 未显式标状态 · `docs/strategies/feature_spec.md:1056`；另表 declared · `docs/strategies/phase2_daily_dimensions.md:90` | 公告数据负责人提供标题、披露日、first_seen_at 与覆盖清单；后端冻结词表，按交易日重放去重和首次可见边界，区分真零与来源缺失。 |
| f.np_yoy_latest | S-02 目录财务分支 | verified_doc · `docs/strategies/feature_spec.md:1055` | 当前技术草稿未接该分支。目录的「亏损扩大」及布林下轨专用键仍缺登记；财务／行情数据负责人分别提供按披露日可见的两期净利、时点复权收盘序列，研究定义口径后由后端重算及核对边界。 |

`plan.entry_price_qfq`、`ctx.holding_days`、`ctx.max_r_reached` 属账本上下文。后端须以入场原价、交易日、可见因子与账本版本核对同一 T 锚的入场价和计日，另需冻结 1R 口径及最大有利幅度的时点轨迹。S-02 的 `plan.stop_loss_qfq` 尚缺白名单及派生，须验证冻结日、不复权低点、A(s)/A(T)、跨除权与停牌顺延。依据 `src/backend/app/strategy/cards/dsl.py:40`、`docs/strategies/T-R71/S-02_st_oversold_rebound.md:96`。

两张卡仍缺参数有效性、同版本时点供值及运行门禁证据。S-01 的 G6/G7 仍待验；S-02 另缺正式版本、X1b 与数据键晋级证据。可直接影子运行的卡数仍为 0。
