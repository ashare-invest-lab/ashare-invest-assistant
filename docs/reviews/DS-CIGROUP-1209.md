# DS-CIGROUP-1209 后端测试分组清单一致性普查

- 抬头：2026-12-09 14:30 MST（America/Denver；北京 2026-12-10 05:30 CST）｜执行人：ai.3（%4）｜单据：`pane/DS-CIGROUP-1209.md`
- 固定基线：`origin/main`=`647f1922931b78d48b37b5d6a5dc6cb2c5cfba6b`（`git fetch origin main` 实测一致）；工作树 `.worktrees/DS-CIGROUP-1209`，分支 `cli/DS-CIGROUP-1209`。
- 方法：只读解析 `tests/ci-groups.yaml`（321 条）；逐文件 `ast.parse` 源码文本，收集 fixture 参数、imports、调用名、字符串/环境变量、monkeypatch/MagicMock 线索；未 import 任何测试模块、未跑 pytest 收集、未连 PG/Redis/Docker、未起服务。
- 口径：A＝登记 parallel 但静态看会请求真实 PG/Redis/Docker/端口；B＝登记 serial_pg/serial_port/serial_shared 但静态看无真实 PG/Redis/Docker/端口线索（纯/mock/内存/临时目录）；C＝`unverified: false` 但仍有无法静态判定的资源线索（建议复核，不算错）。fixture 真实启动按登记组判断；被 monkeypatch/MagicMock 替换但未消除真实 fixture 的仍按资源线索计。

## 汇总

- 清单登记：**321** 条；group 分布：`serial_pg` 167、`parallel` 147、`serial_port` 6、`serial_shared` 1。
- A 类：**1**；B 类：**0**；C 类：**171**（A/B 为疑似不符；C 仅建议复核）。
- `unverified: true`：**2** 条；见末尾逐条。

## A 类：parallel 但有真实资源线索

| file | 登记 group | unverified | 命中线索（行号 + 摘录） | 疑似方向 |
|---|---|---|---|---|
| `tests/backend/unit/test_tb213_realtime_read.py` | parallel | false | :294 `def quote_cache(pg_url, monkeypatch):` | A: parallel 但静态看请求/调用真实 PG/Redis/Docker/端口 |

## B 类：串行组但静态无真实资源线索

| file | 登记 group | unverified | 命中线索（行号 + 摘录） | 疑似方向 |
|---|---|---|---|---|

## C 类：unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错）

| file | 登记 group | unverified | 命中线索（行号 + 摘录） | 疑似方向 |
|---|---|---|---|---|
| `src/backend/tests/test_g_data_autogapfill_n1.py` | serial_pg | false | :16 `import httpx` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `src/backend/tests/test_g_be_report_wire.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `src/backend/tests/test_tb171_unavailable_recompute.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_admin_contract_current.py` | serial_pg | false | :18 `from app.auth.deps import get_engine, get_session_store` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_admin_users_patch_t_b150.py` | serial_pg | false | :3 `Real PostgreSQL/Redis cases reuse T-B03's isolated database and session fixtures.` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_architect_rulings_t_t25.py` | serial_pg | false | :36 `authdb, sql, app_client, mkuser, session, make_settings = (` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_auth_t_b03.py` | serial_pg | false | :3 `- 后端没有 ``app/auth/sessions.py``（T-B03 未合入）时整组 skip；缺 argon2/alembic/sqlalchemy/redis 时 skip（原因写明）。` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_contract_t_a11_t_f22.py` | serial_pg | false | :39 `_spec = importlib.util.spec_from_file_location("tt25b_cli_t24", _HERE / "test_delete_user_data_cli_t_t24.py")` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | serial_pg | false | :45 `sql = _auth.sql` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | serial_pg | false | :43 `authdb, sql, app_client, mkuser, session, make_settings = (` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_data_licence_backend_t_t22.py` | parallel | false | :18 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_data_licence_t_t22.py` | serial_pg | false | :3 `真实 PG/Redis（复用 ``test_auth_t_b03.py`` 的 authdb/session 夹具，独立临时库），进程内 TestClient，不联网。` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_delete_user_data_cli_t_t24.py` | serial_pg | false | :6 `非超级用户、NOINHERIT；被测树有 ``deploy/db/roles/grants.sql`` 时按其中 ``$maint$`` 段原样授权（运维 T-O11），` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | serial_pg | false | :40 `authdb, sql, app_client, mkuser, session, make_settings = (` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_http_diagnostics.py` | parallel | false | :134 `def seed_user_strategy_version(sql, owner):` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_ingest_halt_alert.py` | parallel | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_integration_t_t25c.py` | serial_pg | false | :16 `② 以数据库对象（触发器 / 函数 / 关触发器 / session_replication_role）绕过或篡改这道门、` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_migration_0008_to_0011_t_t24.py` | serial_pg | false | :27 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_review_116cb7e_t_t24.py` | serial_pg | false | :38 `authdb, sql, app_client, mkuser, session, make_settings = (` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | serial_pg | false | :11 `- D   data_snapshots 写入方：plan/horizon 必须带 user_id（库级 CHECK）、合规行可写、grants.sql 角色级别` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_rulings_t_o11_t_t25e.py` | serial_pg | false | :32 `authdb, sql, app_client, mkuser, session, make_settings = (` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_security_dataset_applicability.py` | serial_pg | false | :16 `authdb, sql, app_client, mkuser, session, make_settings = (` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_tb134_t_view_db_r25.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/contract/test_auth_live.py` | serial_port | false | :16 `import urllib.error` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/contract/test_gateway_live.py` | serial_port | false | :19 `import urllib.error` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/integration/test_p2n10_loop.py` | serial_pg | false | :13 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/milestone/test_enqueue_diagnostics.py` | parallel | false | :6 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_be_rd1_tracking.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_multiday.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_market_close_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_gapfill.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_consumer_c2.py` | serial_pg | false | :751 `requests = []` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_auto_backfill.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_bj_capture_entry.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_bj_price_write_0548.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_bj_listed_prices.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_index_bars.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_financial_report_versions_protection_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_financials_http_read_path_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_egress_shared_limiter_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_halt_clear_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_outbox_c2.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_se1_pg.py` | serial_pg | false | :10 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_source_impl_a_t_t70.py` | serial_pg | false | :748 `"httpx",` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_fixtures_fmt_a.py` | parallel | false | :18 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_g7_board_in_universe_prod_t_t66.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_gdata_c11_cash_import.py` | serial_pg | false | :12 `from tests.backend.api_app.test_auth_t_b03 import session as session` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_mairui_close_compare_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_exchange_roster_1650.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_exchange_roster_delivery_1736.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_pn03_entry_wiring.py` | serial_pg | false | :17 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_pn06_entry_wiring.py` | serial_pg | false | :12 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_quotes_empty_s3.py` | parallel | false | :7 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_sector_fund_flows_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_slice1_dailyuse.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_rt03_adj01_quotes_pg.py` | serial_pg | false | :484 `requests = world.ingest_count()` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_rt03_adj04_daily_status_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_rt03_quote_pit.py` | serial_pg | false | :41 `from app.auth.sessions import SessionStore` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_http_quote_time_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tb210_market_overview.py` | parallel | false | :249 `def clock(session: MarketSession = MarketSession.MORNING, day: dt.date = DAY) -> m.MarketClock:` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_ta172_entry_bj_gates.py` | parallel | false | :19 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_ta173_quotes_unusable_licence.py` | serial_pg | false | :17 `from sqlalchemy import create_engine, event, select` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_ta81_l6781_t_t45.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_ta87_m1_a1_a24_t_t50.py` | serial_pg | false | :44 `libpq_sqlalchemy_url,` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_ta91_a28_a32_t_t55.py` | serial_pg | false | :12 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_ta93_b4_admit_lease_audit_t_t58.py` | serial_pg | false | :12 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_ta95_r6_g1_g3_t_t61.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tb113_l1_l10_runner_h12_h17_t_t46.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tb114_bootstrap_restart_t_t47.py` | serial_pg | false | :10 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tb114_zz_hook_isolation.py` | parallel | false | :11 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tb143_day_load_cli.py` | parallel | false | :15 `from sqlalchemy import literal, select` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tb143_multi_source_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tb143_register_minutes_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tb197_p0_plan.py` | parallel | false | :19 `"session",` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tdx_day_receipt_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_to63_gate_missing_apply_t_t44.py` | serial_pg | false | :46 `def _psql_env(env: dict[str, str], db: str) -> dict[str, str]:` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tt106_i2_isolation.py` | serial_pg | false | :10 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tt107_i3_p0_plan.py` | parallel | false | :60 `def _clock(session: MarketSession) -> MarketClock:` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_pg_fixture_configuration.py` | parallel | false | :4 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tt99_market_clock_fixed.py` | serial_pg | false | :61 `("time", "session"),` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tt99b_rc1_load_clock_fixed.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_unix_test_resources_r_b2.py` | parallel | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_ta157_bj_routing.py` | parallel | false | :217 `def execute(self, sql, params=None):` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_aggregates_calendar_clock.py` | parallel | false | :1 `"""S7-04: deterministic offline coverage for the named-session return path."""` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tb213_realtime_collect.py` | parallel | false | :16 `from urllib.parse import parse_qs, quote, urlsplit` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_slice1_be3_sse.py` | serial_pg | false | :18 `from urllib.parse import urlsplit` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_rt_code_invalid_pg.py` | serial_pg | false | :19 `from urllib.parse import parse_qs, urlsplit` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `src/backend/tests/test_tb172b1a_horizon_versions_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `src/backend/tests/test_tb172b1b_completion_evidence_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tt113_market_overview.py` | parallel | false | :52 `from app.auth.sessions import SESSION_COOKIE` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tt129_market_overview.py` | parallel | false | :156 `def make_client(monkeypatch: pytest.MonkeyPatch, state: State, session: MarketSession) -> TestClient:` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tt118_ingest_collection.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tt130_same_template_cooldown.py` | serial_pg | false | :25 `from sqlalchemy import create_engine, literal, select, text` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_m1206_cd02_cooling_off.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_m1206_cd03_cooling_archive.py` | serial_pg | false | :26 `from sqlalchemy import (` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_m1206_cd03_test_extra.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tt127_delete_recheck_real_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_tt128_reviews_e2e.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_m1206_rv01_review_frozen_evidence.py` | serial_pg | false | :15 `from urllib.parse import parse_qsl, unquote, urlsplit` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_be47_acceptance.py` | serial_pg | false | :11 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_gbe_gap_582_market_overview_pg.py` | serial_pg | false | :40 `CLOCK = MarketClock(trade_date=NOW.date(), session=MarketSession.MORNING)` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_gdoc_546_align_ip_limited_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_gdata_a1b_adjust_factors_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_gdata_c3_report_close_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_report_close_limits.py` | serial_pg | false | :27 `from sqlalchemy import delete, event, insert, select, update` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_close_recon_alert.py` | serial_pg | false | :17 `import httpx` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_market_close_bulk.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_adj_factors_p1_base_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_listed_minute_history_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_minute_bars_today_pg.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_minute_bars_history_pg.py` | serial_pg | false | :224 `def test_fully_covered_day_needs_no_requests(isolated_pg: Engine, mixed_finality: bool) -> None:` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_i_b1_1_calendar.py` | serial_pg | false | :0 `` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_p0c_direct_egress_retired.py` | serial_port | false | :8 `import subprocess` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_mairui_guard.py` | parallel | false | :7 `import urllib.request` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_daily_report_late_closes.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_health.py` | serial_pg | false | :16 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/api_app/test_report_fund_flow_observation.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/contract/test_contract_live.py` | serial_port | false | :14 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/contract/test_g7_live.py` | serial_port | false | :17 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/integration/test_tb63_signals.py` | serial_pg | false | :7 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/milestone/test_tt21_migrations.py` | serial_pg | false | :2 `import pytest` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/milestone/test_tt22_baselines.py` | serial_pg | false | :7 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/b05_routes/test_s2_owned_daily_bars.py` | serial_pg | false | :3 `from selfchecks.test_s2_owned_daily_bars import (` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/b05_routes/test_owned_minute_bars.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_today_opening_auction_hint.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_terminal_cash_clock.py` | serial_pg | false | :3 `from decimal import Decimal` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_backfill_latest_start_c2.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_settled_empty_pg.py` | serial_pg | false | :3 `import uuid` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_bj_market_close_pg.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_benchmark_close.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_gdata_c2t_daily_bars.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_first_batch_cap.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_fund_flow_raw_pg.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_income_statement_raw_pg.py` | serial_pg | false | :9 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_gdata_d2_listed_pg.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_grant_and_trade_date_t_t73b.py` | serial_pg | false | :13 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_http_budget_t_t73.py` | serial_pg | false | :14 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_late_history_c2.py` | serial_pg | false | :2 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_listed_expired_tail.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_listed_expired_tail_twoday.py` | serial_pg | false | :3 `from dataclasses import replace` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_recover_plan.py` | serial_pg | false | :5 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_recover_primitives.py` | serial_pg | false | :5 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_resume_c2.py` | serial_pg | false | :2 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_source_impl_a_t_t72.py` | serial_pg | false | :11 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_time_gate_c2.py` | serial_pg | false | :2 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_window_consumer_c2.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_snapshot_impl_b.py` | serial_pg | false | :15 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_portfolio_cash_scope.py` | serial_pg | false | :3 `from decimal import Decimal` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_mairui_licence_bind_t_b141.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_set_licence_retain_id_t_b141.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_ta87_m1_a1_a27_t_t52.py` | serial_pg | false | :8 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_t850_adj04_early_frame.py` | serial_pg | false | :4 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_t850_quotes_read_edge.py` | serial_pg | false | :4 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_verify_licence_t_b141.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_close_limit_1418_pg.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_market_rule_seed_pg.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_report_f50.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_report_prior_roster.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_routine_1130_rec.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_routine_miss_alert.py` | serial_pg | false | :2 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_recover_552_halt.py` | serial_pg | false | :3 `import http.client` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_fm1119_halt_evidence_independent.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_fm1119_transport_evidence.py` | serial_pg | false | :2 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_fm1119_b_verify_independent.py` | serial_pg | false | :2 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_recover_552.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_recover_552_wake.py` | serial_pg | false | :3 `from app.db.tables.market import securities` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_daily_bars_recover_552_legacy.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_close_recon.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_personal_minute_close_pg.py` | serial_pg | false | :3 `from __future__ import annotations` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_post_close_reference_pg.py` | serial_pg | false | :3 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |
| `tests/backend/unit/test_m1206_mo03_daily_rows_pg.py` | serial_pg | false | :4 `import datetime as dt` | C: unverified=false 但仍有无法静态判定的资源线索（建议复核，不算错） |

## `unverified: true` 条目

| file | group | reason（YAML 原文摘要） |
|---|---|---|
| `tests/backend/integration/test_tb58_replay_calibrated.py` | serial_shared | 未验证：固定 /tmp 外部取证副本的并发读写隔离未实跑，当前全文件 skip；输出仅用 tmp_path_factory，保守串行。 |
| `tests/backend/unit/test_ta91_a1r_runtime_t_t55.py` | serial_port | 未验证：固定 UNIX socket/私网目标是否存在服务未探测，保守隔离客户端；环境写入和审计钩子仅在子进程。 |

## 结论与未验证

- A/B 是静态规则与登记 group 的疑似不符，供后续小单取活；C 只是建议复核，不判错。group 分布、A/B/C 与 unverified 计数均由脚本实测，未凭印象。
- 未验证：未跑 pytest 收集或实际测试；未验证 fixture 的真实定义/helper 链（本次仅读登记文件源码，未展开 import 的 helper/conftest 运行行为）；未连 PG/Redis/Docker；未验运行时资源占用；未验证 `keywords` 与实际运行完全一致。
- 注释、合成 DSN、只读常量按 YAML 头声明不单独判 PG；C 类的 subprocess/socket/httpx/helper 等动态或间接线索均保守列「建议复核」。

## 越界与脱敏自述

- 只读：只读 YAML、测试源码文本与 Git 状态；未改任何代码、未改 `tests/ci-groups.yaml`、未跑 pytest 收集、未连 PG/Redis/Docker、未起服务、未动运行树/容器/.env/密钥/HALT；只新建本报告并推 `cli/DS-CIGROUP-1209`。
- 未读取密钥、麦蕊数据、私有样本、股东代码、持仓、日志原文；摘录只含资源线索代码/标识，未输出真实证券代码、价格、连接串、证书、口令、Cookie、令牌或环境值。

## 门禁自检

- UTF-8 无 BOM；抬头完整日期时间带时区；结论/方法/汇总/A/B/C/未验证/越界/门禁齐全；321、各 group 数目、A/B/C 与 unverified 计数自洽；无真实证券代码、持仓、价格、连接串、证书。

