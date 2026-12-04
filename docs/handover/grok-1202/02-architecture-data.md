# ② 架构、数据源/许可/单位、全市场补采与自动刷新、日报 108、读端、策略历史复跑

> 固定基线 main@f26db718。仓库已有内容只给固定链接；仅在云端的裁定写成正文。

## 1. 架构（已入 Git）
- 总体架构、模块、数据模型、存储：[docs/plan.md §1–§3A](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan.md)
- 采集服务 ingest 是**唯一调用麦蕊的服务**（硬约束）：[docs/plan.md §2.1A](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan.md)
- 每用户自用麦蕊证书（2026-11-02 用户定）：[docs/plan.md §2.1B](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan.md)
- 运行形态：用户本机 Windows + WSL + Docker Compose，五服务 api / worker / beat / signal-rt / ingest，PostgreSQL 16 + TimescaleDB：[deploy/compose/docker-compose.yml](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/compose/docker-compose.yml)、[docs/runbook/windows-local.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/runbook/windows-local.md)
- ADR：[docs/adr/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/adr)

## 2. 数据源
| 来源 | 用途 | 依据 |
|---|---|---|
| 麦蕊（主） | 实时、日线、分钟、名单、权息、财务、资金流等 | [docs/plan.md §4](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan.md)、[docs/mairui-fit-matrix.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/mairui-fit-matrix.md)、[docs/mairui-verified.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/mairui-verified.md)、接入方案 [docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md)（246 个接口逐条判定、分批、23 项未验证） |
| 通达信本地文件（补历史） | 历史日线补段；真实全量导入经用户 2026-11-14 授权，**仍须走 upsert_daily_bars 并过写库门闩** | [docs/contracts/daily-bars-tdx.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/contracts/daily-bars-tdx.md)；离线转换器草稿 PR #629 |
| 交易日历 | 交易时段与补采选日 | [docs/contracts/trading-calendar-exrights.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/contracts/trading-calendar-exrights.md)；入库实现 #652（I-B1-1） |

## 3. 许可（只写边界）
- 证书按用户自有、只在 ingest 内使用；不打印、不写入、不提交、不交外部模型。证书相关值与官方链接**一律不入 Git**（历史上曾因文档写入链接触发 S1 扫描）。
- 档位口径（t1153 更正）：所持档位日量、总量不限，但仍受**各端点限频**；方案一律按端点限频取较低值。「专属服务器不限频」属企业档，不适用。
- 共享出口：同一证书全部请求滚动 60 秒共享上限 5000（t1148）；补采首档 3000/分，实时和例行优先；唯一出口在运维席（t1139）；禁止第二出口。
- 麦蕊返回 STOP、103、429 立即停止，不重试。
- 数据许可管理页：`/admin/data-licences`、`/settings/data-licence`（仓库实现）。

## 4. 单位（现行裁定）
- 日线成交量/额、分钟量单位：见 [docs/mairui-fit-matrix.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/mairui-fit-matrix.md)、[docs/strategies/feature_spec.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/strategies/feature_spec.md)。
- 分钟量：以「手」核，×100 换股；1 分钟量单位**未验证**（MIN-UNIT r6′，PR #645/#618/#619；接口响应头契约 X-Volume-Unit 草稿 #613）。
- 股本 zgb：按 feature_spec 定为「股」核对；不设逐行单位守卫；只在缺失、'-'、<=0 时留空（D-M8-1 裁定，见 03 §5）。
- 四表字段单位核对草稿：#633（STRAT-R4-UNITS）、#634。
- 无出处的参数一律标「未验证」，默认不生效。

## 5. 全市场补采与自动刷新
- **首段（当前源内可补范围）**：13 个交易日 2026-11-13…12-01（按 `market.trading_calendar`），沪深全市场不复权日线；北交所 355 只/日无回补路由暂排除。运维滚动批按日轮转补，详见 05。
- **全历史目标（与首段分开）**：11-12 及更早沪深已有终态行（11-04…11-12 缺口 0）；更早日期的全市场核对未做，只登记；各数据集授权最早可得日与滚动续补见 [#650 §2.1a](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md)。全历史补完需按 #650 分批（B1/B2）和限速器（#653）逐档放量。
- 自动刷新（G-DATA-AUTO-GAPFILL，总管理员 t754）：
  - 每日查最近 X 个交易日（默认 20，可配）缺口：交易日历 × 授权范围 × 当日可证名单 × 本地有效收盘/分钟；已有跳过，相邻缺口合批；
  - 实时、例行、分钟、历史共用同一出口与总预算：当期优先，历史用剩余额度；限流退避；重启续补；结果不明的请求先对账、不重发；
  - 已合入：#608（N1）、#609、#610（分钟历史短窗 CLI）；待合：#611（日线经出箱调度补拉）→ #648（按股合并缺日）；#616 名单批次。
- 例行日线：每交易日约 17:15 北京（`app.daily_bars_outbox` 中 batch_kind=daily）。
- 已知缺陷：补采批在 ingest 主循环内同步执行，阻塞实时约 31 分钟/批 → 根治单 G-BE-INGEST-YIELD-1202；临时错峰守卫见 05 §4。

## 6. 日报 108 项
- 定稿方案（含根因总表 R1–R7、逐条 108 行对照、派工 P1–P7）：[docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md)（#637 合入 57adc02b）。
- 根因汇总：R1 市场栏 1、R2 策略实例 1、R3 日盈亏 1、R4 单股无建议 5、R5 帧键 25、R6 普通标量 55、R7 硬排除 20，合计 108。
- 在途实现（tmux）：#623→#646（REPORT-WIRE r7）→#647（P2 复权因子与 RSI14）→#649（涨跌停与近 20 日涨停次数）；前端 #620。

## 7. 读端
- 方案：#622 G-ARCH-READERS-4-WRITE（四表写入链，open 非草稿）；契约目录 [docs/contracts/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/contracts)。
- 实现链：#625（四工厂接共用读取层）→#626（个股页与日报共用 Reader）→#630（资金流/财务版本表迁移 0047）/#642/#643。
- 股本 D-M8-1 与涨跌停来源 I-B1-5 裁定见 03 §5。
- 读端时点：只按 pit_visible_from 过滤；committed_at 只作审计。

## 8. 策略历史复跑
- 闸刀方案（入门筛子，非主线）：[docs/strategies/backtest_gate.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/strategies/backtest_gate.md)；特征定义 [docs/strategies/feature_spec.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/strategies/feature_spec.md)。
- 按历史当日可知数据复跑的验收例：[#650 §6.2](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md)，B2 上线后执行。
- 策略数据对照表（所需字段/历史长度/麦蕊是否覆盖/替代来源）：草稿 #638。
- 研究文档：#627（S-01 §6 离线复算）、#631（S-01 严格时点缺口）。

## 9. 缺项
- 麦蕊全接口审计（MAIRUI-API-FULL-AUDIT-1201，246 接口，808 行）：脱敏全文已归档入 Git，固定链接 [docs/handover/grok-1202/mairui-api-audit-1201.md@d4e802a6](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/d4e802a68faece76b1f255fa9b90e8148576fceb/docs/handover/grok-1202/mairui-api-audit-1201.md)（同目录 [mairui-api-audit-1201.md](mairui-api-audit-1201.md)）；脱敏只删官网链接、证书占位与套餐日期，结论已并入 #650。官方限额核对页面原稿含官方页面链接，留在原处。
- 108 各角色取证原件（冻结日报导出、逐条表）：含真实持仓代码，留在原处；结论已在 108 方案（编号脱敏为 C1–C5）。
