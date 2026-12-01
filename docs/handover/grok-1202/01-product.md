# ① 产品功能、优先级、路线图与验收

> 固定基线 main@f26db718。已在仓库的产品文字只给固定链接，不复制。

## 1. 产品定位（已入 Git）
- 愿景与五种核心能力（用户原文 2026-11-01）：[docs/handover/team/vision.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/team/vision.md)
- MVP 主线「持仓/自选的盘后分析 + 盘中实时信号与操作建议」：[docs/plan.md §0A](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan.md)
- 页面与能力映射：[docs/plan.md §2.3–§2.4](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan.md)；接口：[docs/api-contract.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/api-contract.md)

## 2. 现行方向与优先级（仅在聊天/工单中，此处为脱敏正文）
用户方向（经总管理员转述，2026-11-30 至 12-02）：
1. **先把功能补到能每天用**，优先：
   - 实时行情（盘中 15 秒刷新，交易日历驱动）；
   - 市场概览（`/market`，全市场涨跌、宽度；依赖全市场日线覆盖）；
   - 禁投冷静期（`/restrictions`、风控页）；
   - 复盘页（`/reviews`，判断—计划—成交—结果连起来）；
   - 以及日线、名单、权息、复权补到最新（数据自动补全，限流不得写成永久停采）。
2. **规则有效性只看持仓、自选和已给出的建议**：不对全市场或假想组合评价规则。
3. **策略历史复跑（回测）是策略入门闸刀，不是开发主线**；过闸不等于启用。闸刀方案：[docs/strategies/backtest_gate.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/strategies/backtest_gate.md)。
4. 2026-12-01 起分工（t1067u）：Grok 组只做麦蕊全市场日线补全与日报 108 项定稿；其余实现交 tmux 组。

## 3. 路线图（截至 2026-12-02）
| 顺序 | 内容 | 状态 | 依据 |
|---|---|---|---|
| 1 | 全市场日线补全（沪深，首段 13 个交易日 11-13…12-01） | 进行中（运维滚动批） | 05-ops-handoff.md |
| 2 | 日报 108 项缺口：先修通系统缺陷，再补数据 | 方案已定稿合入（#637→57adc02b）；实现 P1–P7 交 tmux | [108 方案](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md) |
| 3 | 麦蕊缺口接口接入 B1（行情、名单、日历、复权权息、指数基准）→ B2（财报、资金、公告、因子按策略依赖） | 方案 r4 已合入（#650）；B1 单 I-B1-1…5 在 tmux | [MAIRUI-GAP-INTEGRATION-PLAN §3–§4](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md) |
| 4 | 读端 READERS-4（本人资金流/财务/股本版本） | PR 链 #625→#626→#630/#642/#643，D-M8-1 股本在评审 | 03-work-status.md |
| 5 | 补采不阻塞实时（G-BE-INGEST-YIELD-1202） | 待 tmux 恢复后实现 | 03 §5 |
| 6 | 策略历史复跑（B2 上线后，按历史当日可知数据） | 未开始 | [#650 §6.2](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md) |

## 4. 验收口径
- **交付 = 用户本机 `http://127.0.0.1:8080/` 上核过、能每天用。合入 main 不算交付，同步到本机才算。**
- 每次同步后：版本（HEAD）、健康（五服务 healthy）、目标页面实读（例如 `/market` 覆盖数、个股收盘与 is_final）。
- 开盘（09:30 北京后）核实时行情 15 秒刷新；收盘（15:00 后、17:15 例行日线）核当日日线入库与日报生成。细则见 04-deploy-ops.md §6。
- 验收包模板（DoR/DoD、给定/当/则例子）：团队规则 ACCEPTANCE-PACK（仓外原稿，要点：目标可观察、契约固定到 SHA、单位/阈值有出处否则标「未验证」默认不生效、只用虚构代码）。
- 数字须有出处；无出处标「未验证」。

## 5. 缺项
- 各页面在本机的逐页现状截图与验收记录：在云端报告与用户本机，未入 Git（含真实持仓画面，不宜入库）。替代：按 §4 现场重核。
