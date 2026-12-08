# 授权收据卷（T-O68 L-5 / T-O66b）

ingest 与 worker 把 `<前缀>_aia_receipts` **只读**挂到 `/run/aia/receipts/`。卷根与其中文件须为 **root 所有**（容器用户 10001 只能读，不能改或删）。本手册只讲怎么把收据文件装进去；**装入或删除收据都不能当作恢复麦蕊出口的手段**，见文末。

前缀与 `deploy/scripts/compose.sh --get AIA_VOLUME_PREFIX` 一致（只认 `deploy/env/.env`，不认 shell）。

## 用一次性 root 容器写入

不要 `exec` 进正在跑的 ingest/worker 去写（它们是 :ro，且非 root）。起一个用完即删的临时容器，以 uid 0 挂上同一具名卷：

```bash
prefix="$(deploy/scripts/compose.sh --get AIA_VOLUME_PREFIX)"
# 虚构示例内容；真实收据由授权流程产生，不要把证书明文写进手册或提交进仓库。
docker run --rm --network none --user 0 \
  -v "${prefix}_aia_receipts:/run/aia/receipts" \
  alpine:3.21@sha256:bc21487101ae47172509130ee1092cc273a831968d64b617776d1f69c81e42ab \
  sh -c 'set -e
    install -d -o root -g root -m 0755 /run/aia/receipts
    cat > /run/aia/receipts/mairui-daily.json <<EOF
{"kind":"authorization-receipt","note":"fictional-example-not-a-licence"}
EOF
    chown root:root /run/aia/receipts/mairui-daily.json
    chmod 0644 /run/aia/receipts/mairui-daily.json
  '
```

校验（仍用一次性 root 容器，避免改挂载模式）：

```bash
prefix="$(deploy/scripts/compose.sh --get AIA_VOLUME_PREFIX)"
docker run --rm --network none --user 0 \
  -v "${prefix}_aia_receipts:/run/aia/receipts:ro" \
  alpine:3.21@sha256:bc21487101ae47172509130ee1092cc273a831968d64b617776d1f69c81e42ab \
  sh -c 'set -e
    echo "dir $(stat -c "%U:%G %a %n" /run/aia/receipts)"
    echo "file $(stat -c "%U:%G %a %n" /run/aia/receipts/mairui-daily.json)"
    # 期望：目录 root:root 755；文件 root:root 644。ingest/worker 以 10001 只读打开即可。
  '
```

也可以从已启动的栈里只读查看（不能写入）：

```bash
deploy/scripts/compose.sh exec ingest ls -la /run/aia/receipts
```

临时容器不要加 `aia_egress`，不要调麦蕊。验完若只是练习写入，删掉练习文件即可，**不要**删除整个数据卷，也不要 `down -v`。

## 只删收据文件不能恢复出口

权威来源是**数据库**里的停机状态（如 `upstream_halted`、`ops.data_licence_events` 中 ingest 写入的限流暂停），以及本机停机标志 `/run/aia/state/halt/`（见 `ingest-halt.md`）。收据卷只是授权材料的只读副本。

因此：

- 只删 `/run/aia/receipts/` 下的文件、甚至换一只空的收据卷，**不会**让 ingest 恢复出网。
- 只删停机标志文件同样不够：库一侧的暂停仍在；`ingest-halt.md` 写明「文件丢了也照样停」，解除必须先核对库侧条件，并按 `ingest-halt.md`「解除停机标志」中的授权口径取得批准记录后再删本机标志。不要手工清理 `ops.data_licence_events`（`database.md` §6.1）。

## 主数据首次导入的一次性出网（编排者裁定 ④，2026-11-09）

`maint-cli` 与默认栈**平时不出网**。主数据首导若要联网拉上交所/深交所/北交所官网的公开 HTTPS 名单，只通过 `deploy/scripts/master-bootstrap.sh` 启动 opt-in 服务（加入 `aia_egress`），以保留 `--check`、flock、`--confirm-network-fetch` 和 CI 拒绝。不要 `compose.sh --profile master-bootstrap run …`。走法与 `wrapup-deploy.md` / `master-data.md`「主数据首次导入与词表」相同，不得分歧：先 `--check`；**其它 rc 一律停止**。`--run` 路径跑完容器即删、不常驻、**不调麦蕊**。

```bash
deploy/scripts/master-bootstrap.sh --check; echo "rc=$?"
# rc=10：确认本机可访问上交所、深交所、北交所官网后
deploy/scripts/master-bootstrap.sh --run --confirm-network-fetch --rebuild-search-terms
# rc=0：已有成功导入，不要再 --run；在不出网 worker 上跑离线 CLI（先 dry-run 再 --apply；不要用 maint-cli）
deploy/scripts/compose.sh run --rm --no-deps -T worker sh -c 'python -m app.cli.security_search_terms'
deploy/scripts/compose.sh run --rm --no-deps -T worker sh -c 'python -m app.cli.security_search_terms --apply'
```

不要把该 profile 写进默认 `up.sh` / `AIA_PROFILE=dev|live`。worker 上的每日交易所同步与 SMTP、api/worker 直调 LLM 均未放开出网。

## 沪深个人盘后 1 分钟例行

`ingest` 使用原只读回执卷的 `/run/aia/receipts/personal-minute-close.json`。缺文件时默认关闭。交易日上海时间 17:50（含）至 17:58（不含）每个维护 tick 最多一次，P1，原共享出口与每证限流继续生效。开市、已上市、获准用户、有效证书、本人未归档账户持仓或有效自选会在发出前再次确认。已证收盘停牌或本人该许可已有 240 个页面可用连续分钟时跳过；公开离线参考和他人许可不抵个人缺口。

回执须由维护方在原受保护目录提供 root 属主的 0444 普通文件。支持字段如下。没有可信的端点权限、总额度规则和预留预算时保持关闭。

| 字段 | 要求 |
|---|---|
| `kind`、`endpoint` | 严格等于 `personal.close.minute`、`mairui.hsstock.today.1m` |
| `user_id`、`licence_id` | 同一获准用户与其有效许可的 UUID |
| `not_before`、`expires_at` | 含时区的授权起止，右端不含 |
| `quota_basis`、`quota_reference` | 本阶段只接受已核实的 `rate_only`，并要求维护方填写该许可证对此端点和额度规则的可追溯依据 |
| `max_calls_per_licence_day` | 正整数，同证当天此例行批准使用的总请求数；更换回执不会清空已耗预算 |

`ops.ingest_request_log` 的 requester 为 `personal.close.minute`。每次行在真正发送之前持久预占，未知回执保持 queued。已知响应先写 HTTP 状态，再将分钟写入与结案放在同一事务。未决、授权/上游失败维持保护；部分有效分钟保留，可以由原页面读取。当日持久例行日线在排队、执行、硬停或存在未决出站结果时，分钟在选中及实际发送前均让行；日线结清后同窗后续维护 tick 可继续。每业务格当天不会自动重发，跨日不会追发前一交易日。此例行去重约束范围是同一自然业务，手动 CLI 仍为单独授权入口，不应在同交易日对同一许可标的重复发起。供应商定稿仍待验证，09:30 竞价单独落表，连续分钟保留真实抓取时间与 `is_final=false`。此例行不构成日线、报告或盘中快照的启动依赖。

## 沪深上市池盘后 1 分钟补缺

在同一受保护卷放置 `listed-minute-close.json`。其字段沿用上表，`kind` 填 `listed.close.minute`，`endpoint` 填 `mairui.hsstock.today.1m`，并填写该许可分配给上市池的当日请求数和有效时段。个人例行与上市池分别累计已用笔数。回执到期、撤除或预算用尽后停止发送。

交易日上海时间 15:00 起，驻留 ingest 每次空闲轮询最多取一只，P2。个人持仓与自选留给原个人窗口，17:58 起才进入上市池补缺。按当天有效上市状态及证券代码排序，跳过已证停牌、同证 240 格完整和当日已预占的证券。09:30 竞价单列。发送前再次检查日线消费者能否派单、共享出口和预算。两类分钟例行共用同人同证券同日的稳定请求标识。查 `ops.ingest_request_log` 的 `listed.close.minute` 可见上市池记录；未决请求保留占用，同证该例行当天暂停。人工单票仍由原操作方协调。

### 跨日继续补最近收盘日

原当日收据到上海午夜结束当日取数。要继续补旧日，需在同一卷单独提供 `listed-minute-history.json`，沿用上表的用户、许可、生效/到期、速率依据、引用和每证上海自然日额度，指定 `kind=listed.close.minute.history`、`endpoint=mairui.hsstock.pro.history.1m`。引用应对应此证的 Pro 历史原价分钟权限和额度。还需填写以下字段。

| 字段 | 含义 |
|---|---|
| `trade_date` | 已收盘的目标日，格式 YYYY-MM-DD |
| `listed_codes_sha256` | 目标日有效沪深上市代码排序后的紧凑 JSON 数组的 UTF-8 SHA-256，由 `listed_sh_sz_history_codes(conn, trade_date)` 取母池，计算 `hashlib.sha256(json.dumps(sorted(codes), separators=(",", ":")).encode()).hexdigest()` |
| `max_calls_total` | 同证对此目标日的累计历史笔数上限，跨午夜、修改收据和重启均累计 |
| `manual_attempts` | 已对账的原人工发出或待决证券代码数组（含相交历史窗），无人工占用时填空数组；人工账未核清时暂缓签发 |

从上海午夜起，休市日及其后首个开市日上海 09:15 前，原空闲 P2 心跳确认从目标日到当前日期日历连续且中间全为休市，再查同证可见的 240 个分钟结束标签、收盘停牌和原个人/上市占用。每轮最多发送一只、一日、一笔 `st/et` 历史请求。历史预留沿用同人的原稳定 ID，`dedup_key` 为目标日。空回包、未决和发送时已跨午夜的原账仍占用证券。已预留的历史调用在本地明确以 `WireNetworkError` 退出，先在工作进程使用的 Redis 保存同证上市历史的原退避截止，再记 `failed/network_result_unconfirmed`，保留该股日占用和完整额度。退避到期后，无关证券仍须逐笔通过原共享出口。退避保存失败、其他未决记录（含本地退出未获证实）及收到 HTTP 200 但响应体未读完整的情况维持原暂停。同证额度、上游限流及其他共享停止继续生效。已齐格保留原观测时间，新增格按历史回包时间可见。

历史上游的成交额字段可缺省。240 格 OHLC 和原始成交量有效时停止请求；量额都齐记 `done/complete`，至少一格缺成交额记 `done/complete_amount_missing`。缺额保留 NULL。发出前最后一次许可或开市时间窗检查拒绝时，出站账保留 `dropped/wire_authorization_denied`，该笔可证未发，不扣历史预算。
