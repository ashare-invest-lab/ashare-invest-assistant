# DS-MIGRATION-1209 alembic 迁移版本链健康检查

- 抬头：2026-12-09 15:08 MST（America/Denver；北京 2026-12-10 06:08 CST）｜执行人：ai.3（%4）｜单据：`pane/DS-MIGRATION-1209.md`
- 固定基线：`origin/main`=`b44ee8c4103cf4a951aae2f3ff1e48f9faab494a`（`git fetch origin main` 后实测；与上次 647f1922 不同，按单据照实测写）；工作树 `.worktrees/DS-MIGRATION-1209`，分支 `cli/DS-MIGRATION-1209`。
- 方法：只读 `src/backend/alembic.ini`（`script_location=%(here)s/migrations`；无显式 `version_locations`，按 Alembic 默认 `migrations/versions`）与 `migrations/env.py`；逐文件 `ast.parse` 读取 `revision`/`down_revision`（字符串/None/元组列表），构建 revision→parents 图；未执行任何 `alembic` 子命令、未连库、未跑 pytest、未读 `.env`、未 `docker inspect`。

## 汇总

- 迁移文件：**52**；revision 节点：**52**；根：**1**；head：**1**；最长链深：**52** 个节点。
- 重复 revision id：**0**；断链：**0**；多 head（head>1）：**否**（1 个）；多根（root>1）：**否**（1 个）；环：**0**。
- 命名不一致（文件名前缀≠revision，仅惯例检查）：**0**。
- 敏感信息命中（只列文件:行与类别，不抄值）：**273** 处。

## 检查明细

| 检查 | 结果 |
|---|---|
| 重复 revision id | 0 |
| 断链（down_revision 指向不存在） | 0 |
| 多 head（无子节点的 revision 数 > 1） | 1（否） |
| 多根（down_revision 为空 > 1） | 1（否） |
| 环 | 0 |
| 命名不一致（惯例，仅报） | 0 |
| 敏感信息（仅 file:line） | 273 |

### 敏感信息命中（只报文件名与行号，不抄值）
| 文件 | 行号 | 类别 |
|---|---:|---|
| `0001_baseline.py` | 706 | user/licence id |
| `0001_baseline.py` | 713 | user/licence id |
| `0001_baseline.py` | 720 | user/licence id |
| `0001_baseline.py` | 726 | user/licence id |
| `0001_baseline.py` | 732 | user/licence id |
| `0001_baseline.py` | 747 | user/licence id |
| `0001_baseline.py` | 754 | user/licence id |
| `0001_baseline.py` | 761 | user/licence id |
| `0001_baseline.py` | 766 | user/licence id |
| `0001_baseline.py` | 773 | user/licence id |
| `0001_baseline.py` | 774 | user/licence id |
| `0001_baseline.py` | 779 | user/licence id |
| `0001_baseline.py` | 784 | user/licence id |
| `0001_baseline.py` | 829 | user/licence id |
| `0001_baseline.py` | 834 | user/licence id |
| `0001_baseline.py` | 842 | user/licence id |
| `0001_baseline.py` | 856 | user/licence id |
| `0001_baseline.py` | 862 | user/licence id |
| `0001_baseline.py` | 869 | user/licence id |
| `0001_baseline.py` | 878 | user/licence id |
| `0001_baseline.py` | 883 | user/licence id |
| `0001_baseline.py` | 896 | user/licence id |
| `0001_baseline.py` | 897 | user/licence id |
| `0001_baseline.py` | 902 | user/licence id |
| `0001_baseline.py` | 917 | user/licence id |
| `0001_baseline.py` | 919 | user/licence id |
| `0001_baseline.py` | 922 | user/licence id |
| `0001_baseline.py` | 964 | user/licence id |
| `0001_baseline.py` | 971 | user/licence id |
| `0001_baseline.py` | 973 | user/licence id |
| `0001_baseline.py` | 980 | user/licence id |
| `0001_baseline.py` | 988 | user/licence id |
| `0001_baseline.py` | 991 | user/licence id |
| `0001_baseline.py` | 1036 | user/licence id |
| `0001_baseline.py` | 1050 | user/licence id |
| `0001_baseline.py` | 1057 | user/licence id |
| `0001_baseline.py` | 1069 | user/licence id |
| `0001_baseline.py` | 1071 | user/licence id |
| `0001_baseline.py` | 1076 | user/licence id |
| `0001_baseline.py` | 1081 | user/licence id |
| `0001_baseline.py` | 1082 | user/licence id |
| `0001_baseline.py` | 1087 | user/licence id |
| `0001_baseline.py` | 1097 | user/licence id |
| `0001_baseline.py` | 1103 | user/licence id |
| `0001_baseline.py` | 1113 | user/licence id |
| `0001_baseline.py` | 1119 | user/licence id |
| `0001_baseline.py` | 1131 | user/licence id |
| `0001_baseline.py` | 1137 | user/licence id |
| `0001_baseline.py` | 1143 | user/licence id |
| `0001_baseline.py` | 1216 | user/licence id |
| `0001_baseline.py` | 1232 | user/licence id |
| `0001_baseline.py` | 1300 | user/licence id |
| `0001_baseline.py` | 1334 | user/licence id |
| `0001_baseline.py` | 1346 | user/licence id |
| `0001_baseline.py` | 1516 | user/licence id |
| `0001_baseline.py` | 1533 | user/licence id |
| `0001_baseline.py` | 1535 | user/licence id |
| `0001_baseline.py` | 1595 | user/licence id |
| `0001_baseline.py` | 1616 | user/licence id |
| `0001_baseline.py` | 1662 | user/licence id |
| `0001_baseline.py` | 1679 | user/licence id |
| `0001_baseline.py` | 1689 | user/licence id |
| `0001_baseline.py` | 1704 | user/licence id |
| `0001_baseline.py` | 1706 | user/licence id |
| `0001_baseline.py` | 1712 | user/licence id |
| `0001_baseline.py` | 1758 | user/licence id |
| `0001_baseline.py` | 1764 | user/licence id |
| `0001_baseline.py` | 1766 | user/licence id |
| `0001_baseline.py` | 1778 | user/licence id |
| `0001_baseline.py` | 1779 | user/licence id |
| `0001_baseline.py` | 1785 | user/licence id |
| `0001_baseline.py` | 1822 | user/licence id |
| `0001_baseline.py` | 1830 | user/licence id |
| `0001_baseline.py` | 1849 | user/licence id |
| `0001_baseline.py` | 1875 | user/licence id |
| `0001_baseline.py` | 1880 | user/licence id |
| `0001_baseline.py` | 1899 | user/licence id |
| `0001_baseline.py` | 1912 | user/licence id |
| `0001_baseline.py` | 1956 | user/licence id |
| `0001_baseline.py` | 1973 | user/licence id |
| `0001_baseline.py` | 2002 | user/licence id |
| `0001_baseline.py` | 2013 | user/licence id |
| `0001_baseline.py` | 2046 | user/licence id |
| `0001_baseline.py` | 2055 | user/licence id |
| `0001_baseline.py` | 2097 | user/licence id |
| `0001_baseline.py` | 2133 | user/licence id |
| `0001_baseline.py` | 2141 | user/licence id |
| `0001_baseline.py` | 2152 | user/licence id |
| `0001_baseline.py` | 2182 | user/licence id |
| `0001_baseline.py` | 2196 | user/licence id |
| `0001_baseline.py` | 2204 | user/licence id |
| `0001_baseline.py` | 2212 | user/licence id |
| `0001_baseline.py` | 2219 | user/licence id |
| `0001_baseline.py` | 2235 | user/licence id |
| `0001_baseline.py` | 2237 | user/licence id |
| `0003_t_b02a_contract_v023.py` | 16 | user/licence id |
| `0003_t_b02a_contract_v023.py` | 227 | user/licence id |
| `0005_t_b16_contract_v025.py` | 155 | user/licence id |
| `0005_t_b16_contract_v025.py` | 165 | user/licence id |
| `0007_t_b45_data_licences.py` | 14 | user/licence id |
| `0007_t_b45_data_licences.py` | 54 | user/licence id |
| `0007_t_b45_data_licences.py` | 102 | user/licence id |
| `0007_t_b45_data_licences.py` | 178 | user/licence id |
| `0007_t_b45_data_licences.py` | 186 | user/licence id |
| `0007_t_b45_data_licences.py` | 204 | user/licence id |
| `0007_t_b45_data_licences.py` | 205 | user/licence id |
| `0007_t_b45_data_licences.py` | 225 | user/licence id |
| `0007_t_b45_data_licences.py` | 230 | user/licence id |
| `0007_t_b45_data_licences.py` | 239 | user/licence id |
| `0007_t_b45_data_licences.py` | 245 | user/licence id |
| `0007_t_b45_data_licences.py` | 249 | user/licence id |
| `0007_t_b45_data_licences.py` | 261 | user/licence id |
| `0009_t_b02y_contract_v027.py` | 10 | user/licence id |
| `0009_t_b02y_contract_v027.py` | 166 | user/licence id |
| `0010_t_b03d_licence_holds.py` | 32 | user/licence id |
| `0010_t_b03d_licence_holds.py` | 37 | user/licence id |
| `0010_t_b03d_licence_holds.py` | 39 | user/licence id |
| `0010_t_b03d_licence_holds.py` | 43 | user/licence id |
| `0010_t_b03d_licence_holds.py` | 44 | user/licence id |
| `0010_t_b03d_licence_holds.py` | 46 | user/licence id |
| `0011_t_b16_purge_user.py` | 15 | user/licence id |
| `0011_t_b16_purge_user.py` | 17 | user/licence id |
| `0011_t_b16_purge_user.py` | 18 | user/licence id |
| `0011_t_b16_purge_user.py` | 40 | user/licence id |
| `0011_t_b16_purge_user.py` | 95 | user/licence id |
| `0011_t_b16_purge_user.py` | 97 | user/licence id |
| `0011_t_b16_purge_user.py` | 99 | user/licence id |
| `0011_t_b16_purge_user.py` | 102 | user/licence id |
| `0011_t_b16_purge_user.py` | 104 | user/licence id |
| `0011_t_b16_purge_user.py` | 106 | user/licence id |
| `0011_t_b16_purge_user.py` | 109 | user/licence id |
| `0011_t_b16_purge_user.py` | 111 | user/licence id |
| `0011_t_b16_purge_user.py` | 113 | user/licence id |
| `0011_t_b16_purge_user.py` | 115 | user/licence id |
| `0011_t_b16_purge_user.py` | 117 | user/licence id |
| `0011_t_b16_purge_user.py` | 120 | user/licence id |
| `0011_t_b16_purge_user.py` | 133 | user/licence id |
| `0011_t_b16_purge_user.py` | 134 | user/licence id |
| `0011_t_b16_purge_user.py` | 158 | user/licence id |
| `0011_t_b16_purge_user.py` | 162 | user/licence id |
| `0011_t_b16_purge_user.py` | 164 | user/licence id |
| `0011_t_b16_purge_user.py` | 165 | user/licence id |
| `0011_t_b16_purge_user.py` | 260 | user/licence id |
| `0011_t_b16_purge_user.py` | 262 | user/licence id |
| `0011_t_b16_purge_user.py` | 263 | user/licence id |
| `0011_t_b16_purge_user.py` | 282 | user/licence id |
| `0011_t_b16_purge_user.py` | 294 | user/licence id |
| `0011_t_b16_purge_user.py` | 295 | user/licence id |
| `0011_t_b16_purge_user.py` | 297 | user/licence id |
| `0012_t_b03e_licence_cooldowns.py` | 36 | user/licence id |
| `0012_t_b03e_licence_cooldowns.py` | 41 | user/licence id |
| `0012_t_b03e_licence_cooldowns.py` | 70 | user/licence id |
| `0012_t_b03e_licence_cooldowns.py` | 74 | user/licence id |
| `0013_t_b16_core_r2.py` | 13 | user/licence id |
| `0013_t_b16_core_r2.py` | 14 | user/licence id |
| `0013_t_b16_core_r2.py` | 15 | user/licence id |
| `0013_t_b16_core_r2.py` | 19 | user/licence id |
| `0013_t_b16_core_r2.py` | 66 | user/licence id |
| `0013_t_b16_core_r2.py` | 68 | user/licence id |
| `0013_t_b16_core_r2.py` | 70 | user/licence id |
| `0013_t_b16_core_r2.py` | 73 | user/licence id |
| `0013_t_b16_core_r2.py` | 75 | user/licence id |
| `0013_t_b16_core_r2.py` | 77 | user/licence id |
| `0013_t_b16_core_r2.py` | 80 | user/licence id |
| `0013_t_b16_core_r2.py` | 82 | user/licence id |
| `0013_t_b16_core_r2.py` | 84 | user/licence id |
| `0013_t_b16_core_r2.py` | 86 | user/licence id |
| `0013_t_b16_core_r2.py` | 88 | user/licence id |
| `0013_t_b16_core_r2.py` | 91 | user/licence id |
| `0013_t_b16_core_r2.py` | 93 | user/licence id |
| `0013_t_b16_core_r2.py` | 94 | user/licence id |
| `0013_t_b16_core_r2.py` | 95 | user/licence id |
| `0013_t_b16_core_r2.py` | 96 | user/licence id |
| `0013_t_b16_core_r2.py` | 111 | user/licence id |
| `0013_t_b16_core_r2.py` | 119 | user/licence id |
| `0013_t_b16_core_r2.py` | 120 | user/licence id |
| `0013_t_b16_core_r2.py` | 121 | user/licence id |
| `0013_t_b16_core_r2.py` | 191 | user/licence id |
| `0013_t_b16_core_r2.py` | 195 | user/licence id |
| `0013_t_b16_core_r2.py` | 198 | user/licence id |
| `0013_t_b16_core_r2.py` | 199 | user/licence id |
| `0013_t_b16_core_r2.py` | 270 | user/licence id |
| `0013_t_b16_core_r2.py` | 272 | user/licence id |
| `0013_t_b16_core_r2.py` | 274 | user/licence id |
| `0013_t_b16_core_r2.py` | 277 | user/licence id |
| `0013_t_b16_core_r2.py` | 279 | user/licence id |
| `0013_t_b16_core_r2.py` | 281 | user/licence id |
| `0013_t_b16_core_r2.py` | 284 | user/licence id |
| `0013_t_b16_core_r2.py` | 286 | user/licence id |
| `0013_t_b16_core_r2.py` | 288 | user/licence id |
| `0013_t_b16_core_r2.py` | 290 | user/licence id |
| `0013_t_b16_core_r2.py` | 292 | user/licence id |
| `0013_t_b16_core_r2.py` | 295 | user/licence id |
| `0013_t_b16_core_r2.py` | 322 | user/licence id |
| `0013_t_b16_core_r2.py` | 326 | user/licence id |
| `0013_t_b16_core_r2.py` | 328 | user/licence id |
| `0013_t_b16_core_r2.py` | 329 | user/licence id |
| `0013_t_b16_core_r2.py` | 362 | user/licence id |
| `0013_t_b16_core_r2.py` | 367 | user/licence id |
| `0013_t_b16_core_r2.py` | 374 | user/licence id |
- 其余 73 处略（同规则，仅 file:line）

## 版本链拓扑摘要

- 根：`0001`；head：`0058`。
- 最长链深：52 个节点（从根到 head 的父指针路径）。
- 分叉点（children>1）：无。
- 汇合点（parents>1）：无。
- 主链关键节点（从 head 沿 down_revision 向根，抽样）：
  - `0058`（0058_m1206_cd02_stop_loss_cooling.py）
  - `0046`（0046_halt_clear_maint_entry.py）
  - `0033`（0033_tb133_daily_bars_tdx_local.py）
  - `0023`（0023_t_b85b_mairui_source.py）
  - `0012`（0012_t_b03e_licence_cooldowns.py）
  - `0002`（0002_contract_v022.py）
  - `0001`（0001_baseline.py）
  - 路径长度（采样链节点）：52；文件总数 52；最大深度 52。

## 未验证与判定口径

- 未执行 `alembic upgrade/downgrade/heads/current/check` 或任何子命令；未连数据库、未建库；未验证实际 `alembic heads` 输出与运行时链。
- 图口径：`down_revision` 为字符串/None/元组列表；空/None 为根；head 为没有任何文件把它当父节点的 revision；断链为父 id 不在本目录；环用 DFS 回边检测；最长链深按父指针路径。
- 命名不一致仅为文件名前缀与 revision 文本比对，属惯例检查，不判错；敏感信息仅按关键词/连接串模式列 file:line，未核语义是否真正秘密，也未抄值。
- `depends_on`/`branch_labels` 本目录未纳入本单解析（若未来迁移使用，需补核）；未验证迁移文件在执行时的实际 SQL/schema 影响。

## 越界与脱敏自述

- 只读：只读迁移源码、`alembic.ini`/`env.py` 与 Git 状态；未跑 `alembic`、未连库、未跑 pytest、未起服务、未读 `.env`、未 `docker inspect`、未动运行树/容器/密钥/HALT；只新建本报告并推 `cli/DS-MIGRATION-1209`。
- 敏感信息只报文件名与行号，未抄连接串/口令/令牌/user_id/licence_id/quota_reference 的值；未输出证券代码、价格、持仓、连接串、证书明文。

## 门禁自检

- UTF-8 无 BOM；抬头完整日期时间带时区；结论/方法/汇总/检查/拓扑/未验证/越界/门禁齐全；52、根/head、重复/断链/环/命名/敏感计数由脚本实测；无真实证券代码、持仓、价格、连接串、证书。

