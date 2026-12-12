# G5 行业相对强弱（f.ind_rs20×7）零分叉诚实边界契约 v1｜ai.2
- 基线 `origin/main@dada4139`＋DIRECTION 00:35 裁定；**档位：高**。目标仅在证据齐全时消除日报 7 项占位；本契约不授权外呼、启用或历史回填。
1. **V-IDX 硬前置**：受控核证申万一级目标指数与中证全指的精确身份，二者均 adjust=none、本人同证、同一交易日历且至少 21 根有效终值日线；严禁以既有宽基、板块名称、当前成分或自合成序列替代。源未获证前生产读口保持关闭。
2. **G4 强依赖**：每股须有 cutoff 前可见且当日生效的 f.sw_l1；缺 G4、归属冲突或历史不可证即 null＋具体运行缺口。不得用当前归属倒算历史，G4 未生产前 G5 不得出值。
3. **采集与存储**：V-IDX 闭合后才扩现役 `ingest/index_bars.py` 白名单并复用 index_daily_bar_versions；逐指数核目录身份、raw_payload/request_log、body_hash、requested_at<=fetched_at<=finished_at<=cutoff，授权/排程另批且默认不启用。
4. **计算/PIT**：F27=`(R20(所属一级指数)−R20(中证全指))×100`，R20 取 d 与此前第 20 个开市日终值收盘，pct 保留 2 位；D 日报只用原 cutoff 已见同证终值，任一指数缺行/晚到/异证即 null，禁止填 0、前值或插值。
5. **目录与策略隔离**：保 declared；零写 feature_bars_daily/正式策略快照/promotions，零恢复 W-01 C1，W-04 与既有门禁不变。展示证据与覆盖仅入 `daily_reports.summary["industry_relative_strength"]`＋input_hash，ArchivedReport 旧 body 兼容。
6. **页面与移白硬门**：常显「参数未验证｜仅供展示（20 日行业相对强弱，不解除策略门禁）」；仅两类指数源及 G4 生产读口均闭合时，才同 PR 删除 gapFields 的 `sector_market:f.ind_rs20`，逐股覆盖不足仍报运行缺口。
7. **DECIDE（源未获证时）**：A 继续受控核证既有指数源；B 暂停 G5 并如实保留 7 项占位；不得默认改走成分合成或伪造消项，新增外部源须另行审批。
8. **验收**：隔离 PG 覆盖 20 根拒绝/21 根通过、指数身份/跨证/改包、G4 null、微秒 cutoff、晚到与旧归档不变；前端测常显标签和缺口。同步后由 boliu 登录核实际覆盖及外呼计数；回退撤读口并停采集，保留原包与审计。
