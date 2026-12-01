# 产品基线与报价时点口径（脱敏正文）

> 来源（均为仓外原稿，未曾入 main）：tmux 只读单 PW-D1-546-ACCEPT-RO 的 `baseline.md`（ai.0）与 `quote-time.md`（ai.4），2026-11-30 MST；Grok 云端副本在 `reports/G-OPS-D1-doc-evidence-inputs/PW-D1-546-ACCEPT-RO.{baseline,quote-time}.md`，用户机原件在 `<团队目录>/cli-queue/done/`。
> 已入 Git 的替代：结论写在草稿 PR #548（`docs/D1-doc-handoff`@c8f6019481e9512fc0f7e0f08f4b2f4df98ac9b2）的 `docs/handover/START-HERE.md` 第 73–75 行；#547（@01df597b）已关闭。
> 本文去掉了账户标识、证券代码和截图，只留口径、结论与只读核法。

## 1. 产品基线（11-30 例行日线，部署树 b556e62c）
| 项 | 实测（2026-11-30 09:49 MST 只读） |
|---|---|
| 例行应覆盖 | 5 只（已批准用户的合格持仓 ∪ 未移除自选，type=stock 且 listed，去重） |
| 该日行数 / close 非空 | 0 / 0 |
| 缺数 | 5 |
| 8080 实际报价时点 | 未取得（匿名请求只得 SPA 外壳，数据接口 401 AUTH_REQUIRED） |
口径出处（代码，main 可查）：`src/backend/app/marketdata/daily_bars.py` 的 `daily_universe`、`_approved_owners`；默认账户取最早建立的未归档账户（`src/backend/app/aggregates/service.py`）；例行定义 `src/backend/app/ingest/daily_bars_consumer.py`。完成版/日报有效 K 的更窄判定见 [docs/contracts/daily-snapshot-from-bars.md §14.1–14.2](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/contracts/daily-snapshot-from-bars.md)（例行就绪、来源与本人 active 证书绑定、北京 17:10–17:30 可见；停牌算缺口）。
后续：11-30 原例行以 batch_expired 结束；之后由全市场补采覆盖（11-30 正由全市场补采覆盖，缺口见 05）。

## 2. 报价时点口径（产品）
- 页面（交易终端、今日关注）页头显示「交易日」与「报价时点」；每行价格的日期以行情行为准，**页头交易日只说明页面所属日，不代表每行报价时点**。
- 当日数据齐（SSE 推 `fresh`）：页头交易日、报价时点、各行价格一起切到新交易日（收盘后为当日 15:00）。
- 部分缺（SSE 推 `partial`，接口对应 `stale`）：页头切新日；已到的行显示新收盘；未到的行保留旧值并标「收盘价·MM-DD」（旧日期）。
- 依据：R5b/B1b 回放验收（G-REVIEW-552-POST，健康 SSE 长连、断线轮询、重载断言全过，外网 0）。
- 实盘核对：须登录后从行情行读日期时间；11-30 那次只读补核未登录，**未取得**，至今未在真实页面补核。

## 3. 只读核法
- 8080 匿名探测（只输出状态码与内容类型）：
  ```sh
  for route in / /market /api/v1/today /api/v1/market/overview; do
    printf '%s ' "$route"
    curl -q --noproxy '*' -s -S --max-time 6 -o /dev/null -w '%{http_code} %{content_type}\n' "http://127.0.0.1:8080$route"
  done
  ```
  数据接口需登录（AuthDep），匿名 401 属正常。
- 应覆盖/缺数：原稿附有只发 SELECT 的汇总 SQL（只输出计数，不输出账户与代码），因涉及用户账户与持仓表，**不入库**；用户机原件位置见文首。替代：全市场覆盖用 [ops-templates/03-coverage-day.sql](ops-templates/03-coverage-day.sql)。
