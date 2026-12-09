# DS-SKIP-1209 测试跳过条件普查

- 抬头：2026-12-09 14:42 MST（America/Denver；北京 2026-12-10 05:42 CST）｜执行人：ai.3（%4）｜单据：`pane/DS-SKIP-1209.md`
- 固定基线：`origin/main`=`647f1922931b78d48b37b5d6a5dc6cb2c5cfba6b`（`git fetch origin main` 实测一致）；工作树 `.worktrees/DS-SKIP-1209`，分支 `cli/DS-SKIP-1209`。
- 方法：只读扫描 `tests/backend`、`tests/replay`、`src/backend/tests` 下全部 `test_*.py`，`ast.parse` 源码文本；未 import 模块、未跑 pytest（含收集）、未连 PG/Redis/Docker、未起服务、未读 `.env`、未 `docker inspect`。
- CI 依据：只读 `.github/workflows/ci.yml` 的 `backend-shard` job；取 services db/redis、env（TT41/AIA_TEST_DATABASE_URL/AIA_TEST_REDIS_URL/DATABASE_URL/PGHOST/PGPORT/PGUSER/PGPASSWORD/TB116D/MAIRUI_MODE=replay）与 pytest 步骤（`PYTHONPATH=src/backend`、`shard_backend_tests.py` 6 片、`tests/requirements.txt` + pytest-cov 安装）；GitHub 默认 `GITHUB_ACTIONS=true`、`RUNNER_ENVIRONMENT=github-hosted`，`AIA_LIVE_G7`/`AIA_CONTRACT_BASE_URL`/`AIA_TEST_AUTH_CONFIG` 未注入。

## 汇总

- 扫描文件总数：**321**；含跳过机制的文件：**77**；跳过机制条目：**321**。
- 按主类型（E=环境变量、D=Docker、N=网络/外部、M=可选模块、F=固定文件/路径、X=其他/难静态判定）：E **30**、D **0**、N **2**、M **9**、F **0**、X **280**；一条可多类，此处按主要判定归。
- 整文件跳过（模块级 pytestmark/skip/importorskip 或所有测试/类都带 skip/xfail）：**2** 个文件：`tests/backend/contract/test_g7_live.py`、`tests/backend/integration/test_tb58_replay_calibrated.py`。
- CI 下预计：跳过 **16** 条机制（涉及 **6** 个文件）、照跑 **216** 条、未验证 **89** 条（机制级；文件级以表中该文件的机制判定汇总，不把未验证冒充跳过或照跑）。
- CI 下预计跳过的文件：`tests/backend/contract/test_g7_live.py`、`tests/backend/integration/test_tb58_replay_calibrated.py`、`tests/backend/integration/test_tb63_signals.py`、`tests/backend/unit/test_expected_json.py`、`tests/backend/unit/test_p0c_direct_egress_retired.py`、`tests/backend/unit/test_p0c_history_replay.py`。

## 整文件跳过（重点）

| file | 机制 | 行号＋条件摘录 | 类型 | CI 下预计 |
|---|---|---|---|---|
| `tests/backend/contract/test_g7_live.py` | decorator | :79 `pytest.mark.xfail(strict=False, reason=O_G7)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/contract/test_g7_live.py` | call | :79 `pytest.mark.xfail(strict=False, reason=O_G7)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/contract/test_g7_live.py` | call | :61 `pytest.skip("G-7 live 默认 skip：设置 AIA_LIVE_G7=1 及 AIA_LIVE_G7_* 后对测试部署复测")` | E/E | 跳过（CI 未设 AIA_LIVE_G7） |
| `tests/backend/contract/test_g7_live.py` | call | :64 `pytest.skip(f"G-7 live 缺少环境变量 {missing}")` | X/X | 未验证（静态不能判定） |
| `tests/backend/contract/test_g7_live.py` | call | :71 `pytest.skip(f"测试账号登录失败（HTTP {st}），不复测")` | X/X | 未验证（静态不能判定） |
| `tests/backend/contract/test_g7_live.py` | call | :69 `pytest.skip(f"服务不可达：{BASE_URL}（{type(exc).__name__}）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/integration/test_tb58_replay_calibrated.py` | decorator | :69 `pytest.mark.skip(reason="T-T22明确裁定F0610旧取证基准已失效；保留用例，未验收，不重建正式/共享源")` | X/X | 跳过（无条件 skip） |
| `tests/backend/integration/test_tb58_replay_calibrated.py` | decorator | :79 `pytest.mark.skip(reason="T-T22明确裁定F0611–F0612旧取证基准已失效；保留用例，未验收")` | X/X | 跳过（无条件 skip） |
| `tests/backend/integration/test_tb58_replay_calibrated.py` | call | :69 `pytest.mark.skip(reason="T-T22明确裁定F0610旧取证基准已失效；保留用例，未验收，不重建正式/共享源")` | X/X | 跳过（无条件 skip） |
| `tests/backend/integration/test_tb58_replay_calibrated.py` | call | :79 `pytest.mark.skip(reason="T-T22明确裁定F0611–F0612旧取证基准已失效；保留用例，未验收")` | X/X | 跳过（无条件 skip） |

## 逐文件跳过机制

| file | 机制 | 行号＋条件摘录 | 类型 | CI 下预计 |
|---|---|---|---|---|
| `src/backend/tests/test_tb171_unavailable_recompute.py` | call | :41 `pytest.skip("AIA_TEST_DATABASE_URL or TT41_DATABASE_URL is required")` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `src/backend/tests/test_tb172b1a_horizon_versions_pg.py` | call | :36 `pytest.skip("AIA_TEST_DATABASE_URL 未设置")` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `src/backend/tests/test_tb172b1b_completion_evidence_pg.py` | call | :36 `pytest.skip("AIA_TEST_DATABASE_URL 未设置")` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `src/backend/tests/test_tb178_today_alerts.py` | call | :43 `pytest.skip("AIA_TEST_DATABASE_URL is required; no database fallback")` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/api_app/test_architect_rulings_t_t25.py` | call | :34 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_architect_rulings_t_t25.py` | call | :100 `pytest.skip(f"{d} 下没有 api-contract.md / plan.md")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_architect_rulings_t_t25.py` | call | :123 `pytest.xfail(f"{O_DOCS}：docs 版本 v{'.'.join(map(str, d.ver))}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_architect_rulings_t_t25.py` | call | :147 `pytest.xfail(O_SETTINGS_SWITCH + "；Settings 没有 data_licence_settings_enabled")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_architect_rulings_t_t25.py` | call | :134 `pytest.xfail(_t23.O_B02Y)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_auth_t_b03.py` | decorator | :1101 `pytest.mark.xfail(strict=False, reason=B_V025_INSTANCES)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_auth_t_b03.py` | call | :1101 `pytest.mark.xfail(strict=False, reason=B_V025_INSTANCES)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_auth_t_b03.py` | call | :44 `pytest.skip("后端没有 app/auth/sessions.py（依赖 T-B03 合入，f44b6ee）", allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_auth_t_b03.py` | call | :1087 `pytest.xfail("后端 T-B47（c9e1e73：GET /horizon-assessments 未推 origin）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_auth_t_b03.py` | call | :49 `pytest.skip(f"缺少依赖包 {_pkg}（用后端 venv：uv sync --frozen，见 CI backend job）", allow_module_level=True)` | E/E | 未验证（静态不能判定） |
| `tests/backend/api_app/test_auth_t_b03.py` | call | :1053 `pytest.xfail(B_V025_AUTH + f"（PUT /me/profile 拒绝 v0.2.5 画像体：{r.status_code}）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config.py` | call | :280 `pytest.xfail("T-B02（config/*.yaml 的 pydantic 模型）未实现：未知键未被拒绝（plan §6.1）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config.py` | call | :293 `pytest.xfail("T-B02（config/*.yaml 的 pydantic 模型）未实现：敏感键未被拒绝（plan §6.1）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config.py` | call | :90 `pytest.skip("依赖后端 T-B02（34641ae）：Settings.with_business_overrides 运行时覆盖层未实现（plan §6.1）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_config.py` | call | :95 `pytest.skip("依赖后端 T-B02（34641ae）：业务配置环境变量白名单 business_env_layer 未实现（plan §6.1）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_config.py` | call | :225 `pytest.xfail("T-B02（config/*.yaml 的 pydantic 模型）未实现：多余文件未被拒绝（plan §6.1）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config.py` | call | :233 `pytest.xfail("T-B02（config/*.yaml 的 pydantic 模型）未实现：缺文件未被拒绝（plan §6.1）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config.py` | call | :299 `pytest.skip("旧后端无 plan §6.1 文件集校验（T-B02）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_config.py` | call | :307 `pytest.xfail(f"后端 T-B25/T-B02：plan v0.2.2 的 llm.yaml 无法加载——{why}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :501 `pytest.skip(f"{CONFIG_DIR}/{name}.yaml 尚未创建（依赖 T-B01 后续 / T-B02：plan §6.1 文件由后端创建）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :397 `pytest.xfail(OWNER["imports"] + "；当前后端仍为 business.ingest.imports.*")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :399 `pytest.skip("后端没有上传上限配置（T-B02a 未落地）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :422 `pytest.xfail("plan §6.1 尚无 imports.yaml/auth.yaml：架构师 7c62f59 未推到 origin（运维推送）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :424 `pytest.xfail(V027_DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :432 `pytest.xfail(f"plan §6.1 尚无 {name}.yaml：架构师 7c62f59 未推到 origin（运维推送）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :434 `pytest.xfail(V027_DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :438 `pytest.xfail(V025_DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :440 `pytest.xfail(V026_DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :442 `pytest.xfail(V029_DOCS_PENDING_BY.get(name, V029_DOCS_PENDING))` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :458 `pytest.skip("后端没有 app.config_files（plan §6.1 的 pydantic 模型未落地：T-B02）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :469 `pytest.xfail("后端 BUSINESS_FILES 缺 " + "、".join(missing) + "：" + "；".join(OWNER[m] for m in missing))` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :477 `pytest.xfail(f"后端没有 {name}.yaml 的模型：{OWNER.get(name, 'T-B02')}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :500 `pytest.xfail(f"{CONFIG_DIR.name}/{name}.yaml 未创建（plan §6.1）：{OWNER[name]}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :516 `pytest.xfail(V029_BACKEND_PENDING_BY.get(name, V029_BACKEND_PENDING))` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :518 `pytest.xfail(f"仓库 config/{name}.yaml 与 plan §6.1 快照不一致 {diffs[:8]}：{OWNER[name]}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :525 `pytest.skip(f"{CONFIG_DIR} 下没有 plan §6.1 的 yaml（依赖 T-B01 后续 / T-B02）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :446 `pytest.xfail(C5_DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :450 `pytest.xfail(TR10_DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :484 `pytest.xfail(V029_BACKEND_PENDING_BY.get(name, V029_BACKEND_PENDING))` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_config_yaml_defaults.py` | call | :487 `pytest.xfail(f"后端模型拒绝 plan §6.1 快照的 {name}.yaml（{locs}）：{OWNER[name]}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_t_a11_t_f22.py` | call | :44 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_t_a11_t_f22.py` | call | :94 `pytest.skip(f"{d} 下没有 api-contract.md")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_t_a11_t_f22.py` | call | :98 `pytest.xfail(f"{O_DOCS439}：docs 版本 {'v' + '.'.join(x or '0' for x in m.groups()) if m else '?'}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_t_a11_t_f22.py` | call | :304 `pytest.xfail(f"{O_A11_ENUMS}；缺 {missing}，version={r.json().get('version')}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_t_a11_t_f22.py` | call | :625 `pytest.xfail(f"{O_SSE}（T-A11 验收 11 的 SSE 部分）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_t_a11_t_f22.py` | call | :656 `pytest.xfail(f"{O_F22_IDEMP}；新增 {[(k, after[k] - before[k]) for k in after if after[k] != before[k]]}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_t_a11_t_f22.py` | call | :757 `pytest.xfail(f"{O_F22_NOTIFY}；pause（active → paused_by_admin）后该用户无新增通知")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v022.py` | call | :275 `pytest.skip("接口已出现，需登录后取数：待 T-B03 鉴权夹具接入后用 validate_horizon_assessment 断言（T-B30）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v022.py` | call | :281 `pytest.skip("接口已出现：待 T-B03 鉴权与信号夹具就绪后补“只有 veto 命中 / 只有 null → 422”两例（T-B34）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v022.py` | call | :285 `pytest.skip("依赖 T-B33（G-01 原因码落点）；端到端用例“一字涨停 → entry_ok + LIMIT_LOCKED，打开后自动重评”归 T-T17")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v022.py` | call | :300 `pytest.skip("依赖 T-B25（/admin/llm/providers 的 api_key_source、PATCH api_key → 422）与 T-B03（管理员登录夹具）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v022.py` | call | :266 `pytest.skip("后端尚无 RuleRef 模型：依赖 T-B42（求值器三值输出）/ T-B33（信号 rule_refs）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v022.py` | call | :274 `pytest.skip("后端尚无 /horizon-assessments：依赖 T-B30（周期分类器 v1：四周期 scores、reasons.horizon/polarity、inputs_missing）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v022.py` | call | :280 `pytest.skip("后端尚无 POST /plan-drafts：依赖 T-B34（P1b 新判定）与 T-B33（信号/RuleRef）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v022.py` | call | :296 `pytest.skip("后端 app.market_rules 尚无风险警示 50 万股上限：依赖 T-B36；边界值单测归 T-T19")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :544 `pytest.xfail(f"{O_QUOTES}；端点挂载后补行情夹具再严格断言（3 位小数字符串）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :551 `pytest.xfail(f"{O_IMPORT}；端点挂载后补导入夹具再严格断言")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :40 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :103 `pytest.xfail(f"{owner}；后端 /meta/enums.version = {v}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :130 `pytest.xfail(f"{owner}；{method} {path} 未挂载")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :219 `pytest.skip("工作树没有 src/frontend")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :224 `pytest.xfail(f"{O_FRONT_ENUMS}；当前 {m.group(1)}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :288 `pytest.xfail(f"{O_B03D}；service.ingest_licences 不存在")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :472 `pytest.xfail(f"{O_B02Y}；迁移 0009 未应用")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :841 `pytest.skip("工作树没有 src/frontend/src/app/routes.tsx")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :848 `pytest.xfail(f"{O_FRONT_HOME}；当前重定向到 {m.group(1)}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v028_t_t23.py` | call | :197 `pytest.xfail(f"{owner}；{name} 不存在")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :210 `pytest.xfail(O_PORTFOLIO + "：导入夹具（含可转债行的交割单）待端点落地后补")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :321 `pytest.xfail(O_SEED)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :427 `pytest.xfail(O_SEED)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :457 `pytest.xfail(O_SEED)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :470 `pytest.xfail(O_SEED + "（mine/site 比较需策略版本与跟踪数据）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :479 `pytest.xfail(O_SEED)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :513 `pytest.xfail(O_SEED)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :40 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :80 `pytest.skip(f"{d} 下没有 api-contract.md")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :89 `pytest.xfail(f"{O_DOCS29}：docs 版本 v{'.'.join(map(str, d.ver))}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :174 `pytest.xfail(f"{O_ENUMS29}；当前 version = {body.get('version')}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :185 `pytest.skip(f"工作树没有 src/frontend/src/{rel}")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :196 `pytest.xfail(f"{O_FRONT29}；当前 {m.group(1)}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :333 `pytest.xfail(f"{O_FRONT29}；mock cause 含 {bad}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :449 `pytest.xfail(f"{O_ENUMS29}；/meta/enums reason_codes 中 {wrong} 的 manually_releasable 仍为 true")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :489 `pytest.skip(f"{config_dir} 下没有 market_rules.yaml")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :564 `pytest.skip("planQueries.ts 没有 discard 调用")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :566 `pytest.xfail(f"{O_FRONT29}；planQueries.ts discard 仍发 note")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :588 `pytest.xfail(O_REG)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_contract_v029_t_t25.py` | call | :267 `pytest.xfail(f"{O_SEED}：{type(exc).__name__}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_data_licence_backend_t_t22.py` | call | :75 `pytest.skip(f"{CONFIG_DIR.name}/ingest.yaml 不存在")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_data_licence_backend_t_t22.py` | call | :78 `pytest.xfail(B04A_CFG + "：仓库 ingest.yaml 尚无 data_sharing 段")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_data_licence_t_t22.py` | decorator | :409 `pytest.mark.xfail(strict=False, reason=T_B45_B04A)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_data_licence_t_t22.py` | call | :409 `pytest.mark.xfail(strict=False, reason=T_B45_B04A)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_data_licence_t_t22.py` | call | :35 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_data_licence_t_t22.py` | call | :364 `pytest.skip("测试库未施加 T-O10 分库角色（aia_api 不存在）；由 deploy/db/roles 在部署时施加")` | E/E | 未验证（静态不能判定） |
| `tests/backend/api_app/test_data_licence_t_t22.py` | call | :366 `pytest.xfail(T_B45)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_data_licence_t_t22.py` | call | :402 `pytest.skip("测试环境 ingest 暂停（503 INGEST_PAUSED），无法计数")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_delete_user_data_cli_t_t24.py` | call | :42 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_delete_user_data_cli_t_t24.py` | call | :64 `pytest.xfail(f"{O_B16}：库 head = {v}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_delete_user_data_cli_t_t24.py` | call | :58 `pytest.xfail(O_B16 + "：app.cli.delete_user_data 不存在")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_errors_and_validation.py` | call | :191 `pytest.skip("非管理员（已登录普通用户 / 未 approved）对 /admin/* 用错方法 → 404（契约 v0.2.1 起统一 404）：依赖 T-B03 鉴权与 /admin 路由；未登录场景已由 test_contract_v022.py 覆盖")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_errors_and_validation.py` | call | :98 `pytest.skip("ERROR_CODES 已无 row 级码（T-B01 v0.2 修订后预期如此）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_errors_and_validation.py` | call | :164 `pytest.xfail("T-B01 v0.2 修订未完成：405 仍映射为 404 NOT_FOUND 且去掉 Allow（契约 v0.2 §4 METHOD_NOT_ALLOWED）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_errors_and_validation.py` | call | :185 `pytest.xfail("T-B01 v0.2 修订未完成：ErrorCode 缺 METHOD_NOT_ALLOWED（契约 v0.2 §4）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_health.py` | call | :37 `pytest.xfail(f"{TODO}：{path} 未实现")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_health.py` | call | :44 `pytest.xfail(f"{TODO}：响应缺 checked_at/version")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_health.py` | call | :249 `pytest.xfail(f"{TODO}：心跳仍按纯数字解析，未支持 JSON {{ts,…}}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_health.py` | call | :290 `pytest.xfail(f"{TODO}：Redis 不可用时应 ingest=unknown、503 down（现状 stale、200 degraded）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | decorator | :76 `pytest.mark.xfail(strict=True, reason=O_B30A)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | decorator | :103 `pytest.mark.xfail(strict=True, reason=O_B30_PERSIST)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | decorator | :154 `pytest.mark.xfail(strict=True, reason=O_B30)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | decorator | :167 `pytest.mark.xfail(strict=True, reason=O_B30 + "（生成 proposed strategy_instances；确认在 T-B32）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | call | :76 `pytest.mark.xfail(strict=True, reason=O_B30A)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | call | :103 `pytest.mark.xfail(strict=True, reason=O_B30_PERSIST)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | call | :154 `pytest.mark.xfail(strict=True, reason=O_B30)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | call | :167 `pytest.mark.xfail(strict=True, reason=O_B30 + "（生成 proposed strategy_instances；确认在 T-B32）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | call | :38 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_horizon_t_b30a_acceptance.py` | call | :70 `pytest.skip(f"{p} 不存在")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_integration_t_t25c.py` | call | :51 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_integration_t_t25c.py` | call | :107 `pytest.xfail(O_REG_GATE)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_integration_t_t25c.py` | call | :158 `pytest.xfail(O_COOLDOWN + "：库里没有 app.user_data_licence_cooldowns")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_integration_t_t25c.py` | call | :250 `pytest.xfail(O_COOLDOWN + "：所测后端没有可注入时钟的冷却判定函数")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_integration_t_t25c.py` | call | :343 `pytest.xfail(f"{O_F22_IDEMP}：重复 resume 新增审计 {fx2['audit'] - fx1['audit']} 条")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_integration_t_t25c.py` | call | :471 `pytest.xfail(f"{O_PURGE_TRIGGERS}：dry-run 未列出白名单外触发器")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_integration_t_t25c.py` | call | :491 `pytest.xfail(f"{O_PURGE_TRIGGERS}：--execute 未拒绝（rc 0，另存 {loot} 行，只含 id，测试值）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_market_rules_lots_t_t19.py` | call | :39 `pytest.xfail(O_LOTS)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :165 `pytest.xfail(DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :168 `pytest.xfail(DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :171 `pytest.xfail(DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :174 `pytest.xfail(DOCS_PENDING_029)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :227 `pytest.xfail(DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :249 `pytest.xfail("docs 仍为 v0.2.5：契约 v0.2.6（T-A07 308afd3）不在所用 docs 中")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :263 `pytest.xfail(B_V026_ENUMS)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :276 `pytest.xfail(DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :289 `pytest.xfail(B_V027_ENUMS + f"；当前 version = {payload['version']}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :301 `pytest.xfail(DOCS_PENDING)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :314 `pytest.xfail(B_V028_ENUMS + f"；当前 version = {payload['version']}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :327 `pytest.xfail(f"{TODO}：{what} 与契约不一致：" + "; ".join(diff[:12]) + (" …" if len(diff) > 12 else ""))` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :343 `pytest.xfail(B_V025_ENUMS + "：reason_codes 仍含 PROFILE_OR_CONSENT_MISSING")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :374 `pytest.xfail(f"{TODO}：/meta/enums 缺 version / import_codes（契约 v0.2 §7.10）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :376 `pytest.xfail(B_V029_ENUMS)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :378 `pytest.xfail(f"后端（T-B02y，v0.2.8 同步，本地 main 457a211 未推 origin）：app/schemas/enums.py 的 CONTRACT_VERSION 仍为 "                      f"{payload['version']}，应改为 {CONTRACT_VERSION}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :404 `pytest.xfail(f"{TODO}：命名空间重名 {sorted(overlap)}（v0.2 将 error_codes.DATA_STALE 改为 FRESH_DATA_REQUIRED）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :463 `pytest.xfail(DOCS_PENDING_T_B50 + f"：§3 无 {name}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :472 `pytest.xfail(B_T_B50 + f"：enums 缺 {name}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :480 `pytest.xfail(B_T_B50 + f"：enums 缺 {name}（T-A04 #33）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :488 `pytest.xfail(B_T_B50 + "：error_codes 缺 URI_TOO_LONG（#34）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_meta_enums.py` | call | :496 `pytest.xfail(DOCS_PENDING_T_B50 + "：§4 无 URI_TOO_LONG")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_migration_0008_to_0011_t_t24.py` | call | :85 `pytest.xfail(f"迁移 {','.join(missing)} 不在本版本（alembic 只到 {(_present() or ['?'])[-1]}）；owner：{OWNERS}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_migration_0008_to_0011_t_t24.py` | call | :233 `pytest.skip("依赖上一用例的升级结果")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_review_116cb7e_t_t24.py` | call | :36 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_review_116cb7e_t_t24.py` | call | :60 `pytest.xfail(O_B03E + "；库中无 app.user_data_licence_cooldowns")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | decorator | :372 `pytest.mark.xfail(strict=False, reason=f"{O_R8}：格式合法但不在主数据（或推断不出市场）→ 404，本地 main 照常分类返回 200")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | decorator | :391 `pytest.mark.xfail(strict=False, reason=f"{O_R8}：snapshot_id 应是 data_snapshots 中 purpose=horizon、user_id=本人的真实行，本地 main 为哈希")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | decorator | :399 `pytest.mark.xfail(strict=False, reason=f"{O_R8}：同一输入两次请求应复用同一条评估记录（symbol_horizon_assessments，trigger=on_demand）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | decorator | :427 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：per_minute_limit 必须在截断前汇总（licences 500 行上限不影响预算）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | decorator | :438 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：无租约（或租约已过期）时 leader 应为 null，本地 main 返回全 null 字段的对象")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | decorator | :448 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：queues[].oldest_age_s 不应只回看 24 小时")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | decorator | :459 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：freshness 固定 6 行（quotes、minute_bars、daily_bars、financials、announcements、security_master），本地 main 为 []")` | E/E | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | decorator | :465 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：alerts 必须是列表（无告警为 []，不为 null / 缺省）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | decorator | :470 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：invalid 证书 → critical 告警；告警文案不含证书、IP、暂停原因")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :372 `pytest.mark.xfail(strict=False, reason=f"{O_R8}：格式合法但不在主数据（或推断不出市场）→ 404，本地 main 照常分类返回 200")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :391 `pytest.mark.xfail(strict=False, reason=f"{O_R8}：snapshot_id 应是 data_snapshots 中 purpose=horizon、user_id=本人的真实行，本地 main 为哈希")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :399 `pytest.mark.xfail(strict=False, reason=f"{O_R8}：同一输入两次请求应复用同一条评估记录（symbol_horizon_assessments，trigger=on_demand）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :427 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：per_minute_limit 必须在截断前汇总（licences 500 行上限不影响预算）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :438 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：无租约（或租约已过期）时 leader 应为 null，本地 main 返回全 null 字段的对象")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :448 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：queues[].oldest_age_s 不应只回看 24 小时")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :459 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：freshness 固定 6 行（quotes、minute_bars、daily_bars、financials、announcements、security_master），本地 main 为 []")` | E/E | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :465 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：alerts 必须是列表（无告警为 []，不为 null / 缺省）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :470 `pytest.mark.xfail(strict=False, reason=f"{O_R10}：invalid 证书 → critical 告警；告警文案不含证书、IP、暂停原因")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :600 `pytest.xfail(f"{O_WRITERS[purpose]}：尚无 {purpose} 快照写入方")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :620 `pytest.importorskip("schemathesis")` | M/M | 照跑（CI 安装 tests/requirements 与后端 dev 依赖） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :45 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :248 `pytest.xfail(f"{O_R6}：broker_position_snapshots 缺列")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :332 `pytest.xfail(f"{O_R6X}：T-T25 裁定 #6——security_type=null 的行仍采用了快照参考价"                      f"（estimated={row['estimated']}，market_value={row['market_value']}）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :377 `pytest.skip("该代码已被其他用例写入主数据")` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :388 `pytest.xfail(f"{O_R8_B30A}：caps={json.dumps(caps, ensure_ascii=False)[:200]}")` | E/E | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :489 `pytest.xfail(f"{O_D_COL}：data_snapshots 没有 user_id 列")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :550 `pytest.xfail(f"{O_GRANTS}：工作树没有 grants.sql")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :627 `pytest.xfail(f"{O_R6}：{path} 未挂载")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` | call | :678 `pytest.xfail(f"{O_G7}：他人/不存在账户返回 200 + 空列表")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_o11_t_t25e.py` | call | :30 `pytest.skip(str(exc), allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/api_app/test_rulings_t_o11_t_t25e.py` | call | :123 `pytest.xfail(f"后端 T-B10（app.research.content 不存在：{exc.name}）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_o11_t_t25e.py` | call | :141 `pytest.xfail(O_LOTS)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_rulings_t_o11_t_t25e.py` | call | :152 `pytest.xfail(O_LOTS + "：config/market_rules.yaml 无 t0_round_trip")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/api_app/test_t_t137_rv03_rv06.py` | call | :1088 `pytest.mark.xfail(             strict=True, raises=_PostCutoffVoidMissing,             reason="T-B246：截止后作废的成交须由写入路径保留在冻结快照",         )` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/contract/test_auth_live.py` | call | :44 `pytest.skip("目标服务没有认证路由（T-B03 未部署）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/contract/test_auth_live.py` | call | :42 `pytest.skip(f"服务不可达，跳过认证 live 用例：{BASE_URL}（{type(exc).__name__}）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/contract/test_g7_live.py` | decorator | :79 `pytest.mark.xfail(strict=False, reason=O_G7)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/contract/test_g7_live.py` | call | :79 `pytest.mark.xfail(strict=False, reason=O_G7)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/contract/test_g7_live.py` | call | :61 `pytest.skip("G-7 live 默认 skip：设置 AIA_LIVE_G7=1 及 AIA_LIVE_G7_* 后对测试部署复测")` | E/E | 跳过（CI 未设 AIA_LIVE_G7） |
| `tests/backend/contract/test_g7_live.py` | call | :64 `pytest.skip(f"G-7 live 缺少环境变量 {missing}")` | X/X | 未验证（静态不能判定） |
| `tests/backend/contract/test_g7_live.py` | call | :71 `pytest.skip(f"测试账号登录失败（HTTP {st}），不复测")` | X/X | 未验证（静态不能判定） |
| `tests/backend/contract/test_g7_live.py` | call | :69 `pytest.skip(f"服务不可达：{BASE_URL}（{type(exc).__name__}）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/contract/test_gateway_live.py` | call | :73 `pytest.skip("/healthz 由 nginx 自答；直连后端不适用")` | X/X | 未验证（静态不能判定） |
| `tests/backend/contract/test_gateway_live.py` | call | :127 `pytest.skip("413 PAYLOAD_TOO_LARGE 由网关（nginx client_max_body_size）产生；直连后端不适用")` | X/X | 未验证（静态不能判定） |
| `tests/backend/contract/test_gateway_live.py` | call | :47 `pytest.skip(f"服务不可达，跳过网关 live 用例：{BASE_URL}（{type(exc).__name__}）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/contract/test_r11_exceptions.py` | call | :29 `pytest.importorskip("fastapi")` | M/M | 照跑（CI 安装 tests/requirements 与后端 dev 依赖） |
| `tests/backend/contract/test_r11_exceptions.py` | call | :379 `pytest.skip(f"{p} 不存在（tests-only 检出）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/golden/test_golden.py` | call | :18 `pytest.importorskip("hypothesis", reason="optional golden property-test dependency")` | M/M | 照跑（CI 安装 tests/requirements 与后端 dev 依赖） |
| `tests/backend/golden/test_golden.py` | call | :75 `pytest.skip(f"{case['id']}：subject={case['subject']} 的实现尚未落地")` | X/X | 未验证（静态不能判定） |
| `tests/backend/integration/test_tb58_replay_calibrated.py` | decorator | :69 `pytest.mark.skip(reason="T-T22明确裁定F0610旧取证基准已失效；保留用例，未验收，不重建正式/共享源")` | X/X | 跳过（无条件 skip） |
| `tests/backend/integration/test_tb58_replay_calibrated.py` | decorator | :79 `pytest.mark.skip(reason="T-T22明确裁定F0611–F0612旧取证基准已失效；保留用例，未验收")` | X/X | 跳过（无条件 skip） |
| `tests/backend/integration/test_tb58_replay_calibrated.py` | call | :69 `pytest.mark.skip(reason="T-T22明确裁定F0610旧取证基准已失效；保留用例，未验收，不重建正式/共享源")` | X/X | 跳过（无条件 skip） |
| `tests/backend/integration/test_tb58_replay_calibrated.py` | call | :79 `pytest.mark.skip(reason="T-T22明确裁定F0611–F0612旧取证基准已失效；保留用例，未验收")` | X/X | 跳过（无条件 skip） |
| `tests/backend/integration/test_tb63_signals.py` | decorator | :99 `pytest.mark.skipif(     os.environ.get("GITHUB_ACTIONS") == "true"     and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted",     reason="Grok 2026-11-12 B1: fixed tb58 ident` | E/E | 跳过（无条件 skip） |
| `tests/backend/integration/test_tb63_signals.py` | call | :99 `pytest.mark.skipif(     os.environ.get("GITHUB_ACTIONS") == "true"     and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted",     reason="Grok 2026-11-12 B1: fixed tb58 ident` | E/E | 跳过（无条件 skip） |
| `tests/backend/unit/test_be_1710a_s1_terminal.py` | call | :81 `pytest.skip("隔离 PG 缺少验收所需表")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_be_pnlday_1710.py` | call | :91 `pytest.skip(f"隔离 PG 缺少验收所需表 {table.fullname}")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_be_rd1_tracking.py` | call | :76 `pytest.skip(f"隔离 PG 缺少已迁移的表 {table.fullname}")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_daily_bars_source_impl_a_t_t70.py` | call | :429 `pytest.skip(f"无法在目标实例上创建临时库：{type(exc).__name__}")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_db_metadata.py` | call | :16 `pytest.importorskip("app.db.base", reason="等待后端 T-B02 数据库元数据落地")` | M/M | 照跑（CI 安装 tests/requirements 与后端 dev 依赖） |
| `tests/backend/unit/test_db_metadata.py` | call | :17 `pytest.importorskip("app.db.tables")` | M/M | 照跑（CI 安装 tests/requirements 与后端 dev 依赖） |
| `tests/backend/unit/test_expected_json.py` | decorator | :363 `pytest.mark.skip(reason=BACKEND_IMPORTS_PENDING)` | X/X | 跳过（无条件 skip） |
| `tests/backend/unit/test_expected_json.py` | decorator | :368 `pytest.mark.skip(reason=BACKEND_IMPORTS_PENDING)` | X/X | 跳过（无条件 skip） |
| `tests/backend/unit/test_expected_json.py` | decorator | :373 `pytest.mark.skip(reason=BACKEND_IMPORTS_PENDING)` | X/X | 跳过（无条件 skip） |
| `tests/backend/unit/test_expected_json.py` | call | :363 `pytest.mark.skip(reason=BACKEND_IMPORTS_PENDING)` | X/X | 跳过（无条件 skip） |
| `tests/backend/unit/test_expected_json.py` | call | :368 `pytest.mark.skip(reason=BACKEND_IMPORTS_PENDING)` | X/X | 跳过（无条件 skip） |
| `tests/backend/unit/test_expected_json.py` | call | :373 `pytest.mark.skip(reason=BACKEND_IMPORTS_PENDING)` | X/X | 跳过（无条件 skip） |
| `tests/backend/unit/test_expected_json.py` | call | :270 `pytest.skip("依赖后端 T-B19（对账引擎：摊薄成本重建计入 account_events 的红利与税费）及 T-B18 导入框架；接口就绪后按本用例的 ledger → /reconciliation 断言 items")` | E/E | 未验证（静态不能判定） |
| `tests/backend/unit/test_expected_json.py` | call | :283 `pytest.skip(f"{d} 不是 api-contract ≥ v0.2.2（依赖 T-A02 文档合入 main；可用 AIA_DOCS_DIR 指定）")` | E/E | 未验证（静态不能判定） |
| `tests/backend/unit/test_expected_json.py` | call | :347 `pytest.skip("docs 早于 v0.2.4：处理选项表来自契约 v0.2.4（T-A05 35f4880，未推到 origin）；可用 AIA_DOCS_DIR 指定")` | E/E | 未验证（静态不能判定） |
| `tests/backend/unit/test_g7_board_in_universe_prod_t_t66.py` | call | :151 `pytest.skip(f"无法在目标实例上创建临时库：{type(exc).__name__}")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_import_cases_skeleton.py` | call | :118 `pytest.skip(f"{case['id']}：等待解析器 {PARSER_MODULE} 落地（T-B 系列；期望已就绪：expected.json）")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_import_codes_generated.py` | call | :46 `pytest.xfail(f"{gid}：app.importing.registry 已存在，但运行时构造器尚未编写（T-T 后续）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_import_codes_generated.py` | call | :45 `pytest.skip(f"{gid}（{case['code']}）：等待 app.importing.registry 落地（T-B 系列）；期望已就绪")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_import_resolutions_t_b02x.py` | call | :25 `pytest.importorskip("app.importing.resolutions", reason="后端 T-B02x：app.importing.resolutions 未落地")` | M/M | 照跑（CI 安装 tests/requirements 与后端 dev 依赖） |
| `tests/backend/unit/test_import_resolutions_t_b02x.py` | call | :29 `pytest.skip(f"后端模块导入失败（T-B02x）：{exc.__class__.__name__}: {exc}", allow_module_level=True)` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_m1206_cd02_cooling_off.py` | call | :91 `pytest.skip("未设置 AIA_TEST_DATABASE_URL")` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_m1206_cd02_cooling_off.py` | call | :103 `pytest.skip("测试库须指定回环 PostgreSQL 地址与端口，且不带查询参数")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_m1206_cd02_cooling_off.py` | call | :95 `pytest.skip("只使用独立 PostgreSQL 测试库")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_m1206_cd02_cooling_off.py` | call | :118 `pytest.skip("隔离 PG 连不上")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_m1206_cd02_cooling_off.py` | call | :123 `pytest.skip("隔离 PG 缺少既有迁移所需的维护角色")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_m1206_cd03_cooling_archive.py` | call | :115 `pytest.skip("未执行，隔离 PG 仅允许回环地址的 5432、55431 或 55432 端口")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_m1207_surrogate_400_pg.py` | call | :60 `pytest.skip("未设置 AIA_TEST_DATABASE_URL 或 TT41_DATABASE_URL")` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_m1207_surrogate_400_pg.py` | call | :66 `pytest.skip("测试 DSN 必须指向 PostgreSQL")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_m1207_surrogate_400_pg.py` | call | :64 `pytest.skip("测试 PostgreSQL DSN 格式无效")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_m1207_surrogate_400_pg.py` | call | :74 `pytest.skip("无法连接环境变量指定的测试 PostgreSQL")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_mairui_close_compare_pg.py` | call | :66 `pytest.skip("缺 AIA_TEST_DATABASE_URL")` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_mairui_close_compare_pg.py` | call | :77 `pytest.skip("临时 PostgreSQL 无法连接")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_p0c_direct_egress_retired.py` | call | :68 `pytest.mark.skipif(     sys.platform == "win32", reason="TB86 离线预检依赖 POSIX flock 和文件权限" )` | X/X | 跳过（无条件 skip） |
| `tests/backend/unit/test_p0c_history_replay.py` | decorator | :363 `pytest.mark.skipif(os.name != "posix", reason="权限负控需要 POSIX 文件模式")` | X/X | 跳过（无条件 skip） |
| `tests/backend/unit/test_p0c_history_replay.py` | call | :363 `pytest.mark.skipif(os.name != "posix", reason="权限负控需要 POSIX 文件模式")` | X/X | 跳过（无条件 skip） |
| `tests/backend/unit/test_pn03_entry_wiring.py` | call | :705 `pytest.skip("PG17 自检需要 WSL 与隔离 PG17；当前无 wsl.exe")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_pn03_entry_wiring.py` | call | :721 `pytest.skip("PG17 自检需要可用 WSL 与隔离 PG17；当前环境不满足")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_pn03_entry_wiring.py` | call | :726 `pytest.skip("PG17 自检需要隔离 PG17；CI 仅提供 PG16")` | E/E | 未验证（静态不能判定） |
| `tests/backend/unit/test_pn06_entry_wiring.py` | call | :974 `pytest.skip('PG17 自检需要 WSL 与隔离 PG17；当前无 wsl.exe')` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_pn06_entry_wiring.py` | call | :982 `pytest.skip('PG17 自检需要可用 WSL 与隔离 PG17；当前环境不满足')` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_pn06_entry_wiring.py` | call | :984 `pytest.skip('PG17 自检需要隔离 PG17；CI 仅提供 PG16')` | E/E | 未验证（静态不能判定） |
| `tests/backend/unit/test_rt03_adj01_quotes_pg.py` | call | :134 `pytest.skip("未设置 AIA_TEST_DATABASE_URL")` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_rt03_adj01_quotes_pg.py` | call | :165 `pytest.skip(message)` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_rt03_adj04_daily_status_pg.py` | call | :58 `pytest.skip("未设置 AIA_TEST_DATABASE_URL，跳过隔离 PG 用例")` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_rt03_adj04_daily_status_pg.py` | call | :75 `pytest.skip(message)` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_rt03_quote_pit.py` | decorator | :344 `pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-02")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_rt03_quote_pit.py` | decorator | :900 `pytest.mark.xfail(strict=True, reason="T-M1206-RT-03 并入 TZ-09（未验证映射）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_rt03_quote_pit.py` | decorator | :951 `pytest.mark.xfail(strict=True, reason="T-M1206-RT-03 并入 TZ-08（未验证映射）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_rt03_quote_pit.py` | decorator | :961 `pytest.mark.xfail(strict=True, reason="T-M1206-RT-03 并入 TZ-07（未验证映射）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_rt03_quote_pit.py` | call | :344 `pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-02")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_rt03_quote_pit.py` | call | :900 `pytest.mark.xfail(strict=True, reason="T-M1206-RT-03 并入 TZ-09（未验证映射）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_rt03_quote_pit.py` | call | :951 `pytest.mark.xfail(strict=True, reason="T-M1206-RT-03 并入 TZ-08（未验证映射）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_rt03_quote_pit.py` | call | :961 `pytest.mark.xfail(strict=True, reason="T-M1206-RT-03 并入 TZ-07（未验证映射）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_ta172_confirmation_material.py` | call | :35 `pytest.mark.xfail(     strict=True,     raises=pytest.fail.Exception,  # 只容许预期的“应拒绝却未抛错”，不掩盖构造错误。 )` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_ta173_quotes_unusable_licence.py` | call | :217 `pytest.skip(             "TT41_DATABASE_URL 未设置：T-A173 真实旧日线验收需要显式提供的隔离 PostgreSQL"         )` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_ta75_ip_limit_escalation_t_t41.py` | call | :44 `pytest.skip(             "TT41_DATABASE_URL 未设置：T2/T5/B-1/L-2 需要隔离 PG；"             "请 export TT41_DATABASE_URL=postgresql+psycopg://… 后重跑（T-A79 L-4）"         )` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_ta81_l6781_t_t45.py` | call | :39 `pytest.skip(             "TT41_DATABASE_URL 未设置：T-T45 L-6/L-7/L-8 需要隔离 PG；"             "请 export TT41_DATABASE_URL=postgresql+psycopg://… 后重跑"         )` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_ta95_r6_g1_g3_t_t61.py` | call | :75 `pytest.skip(f"无法在目标实例上创建临时库：{type(exc).__name__}")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_tb113_l1_l10_runner_h12_h17_t_t46.py` | call | :43 `pytest.skip(             "TT41_DATABASE_URL 未设置：T-T46 L-10 需要隔离 PG；"             "请 export TT41_DATABASE_URL=postgresql+psycopg://… 后重跑"         )` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_tb114_bootstrap_restart_t_t47.py` | call | :71 `pytest.skip(             "TT41_DATABASE_URL/TB114_DATABASE_URL 未设置：T-B114 两启计数需隔离 PG（T-T47）"         )` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_tb115_o66b_paths_b2_t_t47.py` | call | :91 `pytest.skip("root 下 chmod 拒写无意义")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_tb117_session_filter_t_t61.py` | call | :15 `pytest.importorskip("requests", reason="optional p11 analysis import dependency; no requests sent")` | N,M/N | 照跑（CI 安装 tests/requirements 与后端 dev 依赖） |
| `tests/backend/unit/test_tb117_session_filter_t_t61.py` | call | :48 `pytest.skip(         f"{RUN_NAME} 不在工作树且未设置 TT61_P11_RUN；本单只用已有结果文件，不重跑探针"     )` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_tb143_register_minutes.py` | call | :20 `pytest.importorskip("pyarrow")` | M/M | 照跑（CI 安装 tests/requirements 与后端 dev 依赖） |
| `tests/backend/unit/test_tb143_register_minutes.py` | call | :122 `pytest.skip("creating a local symlink requires host support")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_tb213_realtime_collect.py` | call | :652 `pytest.skip("live collection requires AIA_TEST_DATABASE_URL for isolated PostgreSQL")` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_to63_gate_missing_apply_t_t44.py` | call | :28 `pytest.skip(             "AIA_DB_ROLE_PASSWORD_DIR 未设置或不是目录："             "T-A80 L-4 需要 apply-roles 口令目录（T-T44）"         )` | E/E | 未验证（静态不能判定） |
| `tests/backend/unit/test_to63_gate_missing_apply_t_t44.py` | call | :33 `pytest.skip(             "PGHOST/PGPORT/PGUSER 未齐：T-A80 L-4 需在 o61-pg 临时库上跑 apply-roles（T-T44）"         )` | E/E | 照跑（CI backend-shard 已注入该 env） |
| `tests/backend/unit/test_tt109_restrictions_r1_r3.py` | call | :74 `pytest.xfail(f"T-B200 未实现：app.api.v1.restrictions 模块不存在（{label}）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt109_restrictions_r1_r3.py` | call | :553 `pytest.xfail("未对齐 #337@b85cd820 §7.5：cooling_off 缺少未来 until 未返回 400 VALIDATION_ERROR")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt109_restrictions_r1_r3.py` | call | :574 `pytest.xfail("POST /restrictions 返回框架级 405，端点未实现")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt109_restrictions_r1_r3.py` | call | :589 `pytest.xfail("POST /restrictions 返回框架级 405，端点未实现")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt109_restrictions_r1_r3.py` | call | :602 `pytest.xfail("POST /restrictions 返回框架级 405，端点未实现")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt109_restrictions_r1_r3.py` | call | :613 `pytest.xfail("POST /restrictions 返回框架级 405，端点未实现")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt109_restrictions_r1_r3.py` | call | :638 `pytest.xfail("POST /restrictions 返回框架级 405，端点未实现")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt109_restrictions_r1_r3.py` | call | :655 `pytest.xfail("POST /restrictions 返回框架级 405，端点未实现")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt109_restrictions_r1_r3.py` | call | :689 `pytest.xfail("重复 DELETE 仍返回 404，未对齐 #337@b85cd820：应返回 200 且 removed_at 与首删相同")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :113 `pytest.xfail("公开入口尚不能注入含指数的合成批次以核验股票口径过滤，待 T-B203 真调")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :157 `pytest.xfail("U1/U8 单位未验证，待 T-B203 真调")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :190 `pytest.xfail("U1 15:05 来源完成标记与终值未验证，待 T-B203 真调")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :215 `pytest.xfail("公开入口尚不能注入仅含 pc 的批次以核验不得用 ±10% 推算涨跌停，待 T-B203 真调")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :223 `pytest.xfail("U4 涨跌停池字段、发布时间、覆盖及特殊规则未验证，待 T-B203 真调")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :279 `pytest.xfail("U8 1m 晚到修订、fetched_at 选择及冻结信号未验证，待 T-B203 真调")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :297 `pytest.xfail("U8 1m 供应商字段、单位、结束标签及 ETF 覆盖未验证，待 T-B203 真调")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :36 `pytest.xfail(reason)` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :98 `pytest.xfail("资格池过滤未落地，待 T-B203 真调；不得把全市场行数当沪深股票分母")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :106 `pytest.xfail("资格池计数未落地，待 T-B203 真调；不得把全市场行数当沪深股票分母")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt111_a216_market_caliber.py` | call | :213 `pytest.xfail("公开入口尚不能注入仅含 pc 的批次以核验不得用 ±10% 推算涨跌停，待 T-B203 真调")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt113_market_overview.py` | decorator | :1189 `pytest.mark.xfail(strict=True, reason="待 #182/T-A172 §10.10 可信证据投影（后续单）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt113_market_overview.py` | call | :1189 `pytest.mark.xfail(strict=True, reason="待 #182/T-A172 §10.10 可信证据投影（后续单）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt113_market_overview.py` | call | :634 `pytest.xfail(f"T-B210 未实现：{reason}")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt113_market_overview.py` | call | :706 `pytest.xfail("T-B210 未实现：空态须含契约 §7 的 market.regime/no_source")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt113_market_overview.py` | call | :1029 `pytest.xfail("T-B210 未实现：F25/G-02 未批准时 regime 门控，契约 §7/§9")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt113_market_overview.py` | call | :1169 `pytest.xfail("待 #182/T-A172 §10：BJ 门闩运行能力尚未接入")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt113_market_overview.py` | call | :1195 `pytest.xfail("待 #182/T-A172 §10：BJ 门闩运行能力尚未接入")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt114_realtime_read_chain.py` | call | :310 `pytest.xfail(             "T-B205/#365@9585dd62 未合入：rc1 盘中读尚未改为 market.quotes_snapshot:raw"         )` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt114_realtime_read_chain.py` | call | :446 `pytest.xfail(             "T-A209 basis 未定稿，本轮排除（G-FIX-1128d 裁定）"         )` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt114_realtime_read_chain.py` | call | :561 `pytest.xfail("INTRADAY_ENABLED 尚未接线，随盘中规则（本轮排除）后做（G-FIX-1128d 裁定）")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt118_ingest_collection.py` | decorator | :392 `pytest.mark.xfail(     condition=not _ENTRY_AVAILABLE,     strict=True,     reason="T-B221 未实现：没有可调用的 ingest 公共实时采集入口", )` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt118_ingest_collection.py` | decorator | :416 `pytest.mark.xfail(     condition=not _ENTRY_AVAILABLE,     strict=True,     reason="T-B221 未实现：没有可调用的 ingest 公共实时采集入口", )` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt118_ingest_collection.py` | call | :392 `pytest.mark.xfail(     condition=not _ENTRY_AVAILABLE,     strict=True,     reason="T-B221 未实现：没有可调用的 ingest 公共实时采集入口", )` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt118_ingest_collection.py` | call | :416 `pytest.mark.xfail(     condition=not _ENTRY_AVAILABLE,     strict=True,     reason="T-B221 未实现：没有可调用的 ingest 公共实时采集入口", )` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt118_ingest_collection.py` | call | :84 `pytest.xfail("T-B221 未实现：没有可调用的 ingest 公共实时采集入口")` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt128_reviews_e2e.py` | call | :201 `pytest.mark.xfail(                 strict=True,                 raises=RouteUnavailable,                 reason=f"T-T128 缺路由 {missing}，等 T-B242/#362",             )` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt130_same_template_cooldown.py` | call | :549 `pytest.mark.xfail(             strict=True,             raises=AssertionError,             reason="转绿条件：release_condition 字段须为精确约定值，单号 T-B244",         )` | X/X | 照跑（xfail；不计 skip） |
| `tests/backend/unit/test_tt81_multi_source_contract.py` | call | :149 `pytest.importorskip("probes.tb140_history_load", reason="随 #142 合入生效")` | M/M | 照跑（CI 安装 tests/requirements 与后端 dev 依赖） |
| `tests/backend/unit/test_tt81_multi_source_contract.py` | call | :765 `pytest.importorskip("pyarrow", reason="optional local Parquet reader")` | M/M | 照跑（CI 安装 tests/requirements 与后端 dev 依赖） |
| `tests/backend/unit/test_tt99_market_clock_fixed.py` | call | :46 `pytest.skip("PostgreSQL unavailable; skipping isolated calendar tests")` | X/X | 未验证（静态不能判定） |
| `tests/backend/unit/test_unix_test_resources_r_b2.py` | call | :144 `pytest.skip("synthetic missing socket")` | N/N | 未验证（网络/端口条件，CI 无 live 8080） |
| `tests/replay/test_licence_t_t22.py` | decorator | :312 `pytest.mark.xfail(strict=False, reason=B04A)` | X/X | 照跑（xfail；不计 skip） |
| `tests/replay/test_licence_t_t22.py` | call | :312 `pytest.mark.xfail(strict=False, reason=B04A)` | X/X | 照跑（xfail；不计 skip） |

## 未验证与限制

- 未跑 pytest（含 --collect-only），不能确认测试实际的收集/跳过计数；本报告是源码静态普查，不是运行时验收。
- CI 判定只依据 `backend-shard` job 的 env/services 与测试步骤；GitHub 托管 runner 的 Docker/网络实际状态未在本地验证；`AIA_CI_*` 由步骤注入，具体值未读取。
- `pytest.skip(..., allow_module_level=True)` 中含运行时 try/except 条件、`pytest.xfail`/`skipif` 对代码特性（如 T-B02/T-B25 文档/接口是否已落地）的动态判定、网络/端口可达性和固定文件存在性，部分只能标「未验证」，不猜跳过或照跑。
- 本报告未展开 `conftest.py` 夹具级 skip（例如 pg_url/redis_url 在 Docker 不可用时的 skip）；按任务范围只扫 test_*.py 源码，夹具级条件需另行专项。

## 越界与脱敏自述

- 只读：只读源码、`.github/workflows/ci.yml` 与 Git 状态；未改代码、未跑 pytest、未连 PG/Redis/Docker、未起服务、未读 `.env`、未 `docker inspect`、未动运行树/容器/密钥/HALT；只新建本报告并推 `cli/DS-SKIP-1209`。
- 摘录只含跳过条件代码/标识、env 名、模块名与路径；未出现真实证券代码、价格、持仓、密钥、令牌、口令、user_id、licence_id、连接串明文。

## 门禁自检

- UTF-8 无 BOM；抬头完整日期时间带时区；结论/方法/汇总/整文件/逐文件/未验证/越界/门禁齐全；321、含 skip 文件数、机制条目、类型与 CI 计数均由脚本统计；无真实证券代码、持仓、价格、连接串、证书。

