# 资金流水导入页面契约（G-DOC-C11UI）

页面待实现、未验收。后端不必改。REST 契约保留 **v0.2.11，不升版本**，页面复用已约定的接口、字段和错误码。覆盖定义、取数窗口和 `pnl_day` 口径以 #516 合入的 §7.2「资金流水导入」和「`pnl_day` 公式」为准。 [接口契约 §7.2](../api-contract.md#72-账户成交与导入只返回掩码字段)

## 页面行为

以下 API 路径相对于 `/api/v1`。

- **上传**。在 `/portfolio/import` 的「文件类型」加入「资金流水」，沿用 §7.2 的用语，对应 `kind=cash_movements`，支持 `?kind=cash_movements` 预选。选中该类型时展示成对的覆盖起止日，不展示快照时间；可选填 `coverage_from`、`coverage_to`，不填则省略两端。选账户和文件后，沿用 `POST /imports`，以 `multipart/form-data` 发送 `file`、`account_id`、`kind` 及上述可选覆盖字段。`snapshot_as_of` 仅随持仓提交。收到 `201` 后按 `batch_id` 进入 `/portfolio/import/:batchId`。上传页标题、入口按钮、类型校验与拖放说明须覆盖三种类型或改为中性「导入」；「导入持仓快照」等原专用入口可保留。批次页标题按 `kind` 显示「资金流水」，不得沿用硬编码「交割单导入」。
- **预览**。沿用 `GET /imports/{batch_id}`，在 `uploaded`、`parsing` 时以至少 1 秒间隔轮询。展示所选账户名、批次类型「资金流水」、`file_findings`、`stats` 和返回的 `coverage.from/to/source`（声明或推断）。到 `previewed` 后用 `GET /imports/{batch_id}/rows` 分页，复用行状态、去重、提示和 `raw_masked` 列。`kind=cash_movement` 的行按 `normalized.occurred_on`、`occurred_time`、`kind`（银证转入／转出）、`amount`、`balance_after`、`biz_type_raw` 显示，空值显示「—」。金额沿用十进制字符串，原始行仅展示 `raw_masked`。
- **调整与处理**。沿用 `PUT /imports/{batch_id}/options` 重新解析。资金流水的解析器选项取 `tdx_cash_movements_v1`、`cash_movements_csv_v1`，可按 §7.2 成对调整 `coverage_from`、`coverage_to`。资金流水手工列映射的目标键未验证，沿用服务端返回的映射。可处理的提示沿用 `POST /imports/{batch_id}/findings/{finding_id}/resolve`，提交 `choice`、`reason`。
- **提交**。仅 `previewed` 显示确认操作。沿用 `POST /imports/{batch_id}/confirm`，发送 `mode`（`all` 或 `valid_rows_only`）和 `acknowledge_warnings`。`coverage.source=inferred` 时，用户确认所显示的区间后须另传 `acknowledge_coverage: true`。同请求重试复用 `Idempotency-Key`。收到 `200` 且 `status=committed` 后显示「写入资金流水 N 条」，N 取 `written.cash_movements`，允许为 0。`reconciliation=null` 时省略对账结果与入口。部分确认及跨批重复提示按 §7.2，资金流水文案使用「有效行」。
- **导入记录**。`/portfolio?tab=imports` 沿用分页 `GET /imports`（`account_id`），「类型」按 `items[].kind` 显示。`cash_movements` 一律显示「资金流水」，`trades`、`positions` 沿用各自现有中文。仅未识别的响应值回退为「未知」，照常显示该行状态和计数。状态独立取 `status`，`failed` 显示「解析失败」。
- **失败**。上传 `422 IMPORT_FILE_ERRORS` 展示 `error.details.findings`，留在上传页。解析 `failed` 展示「解析失败」、`file_findings` 和批次头 `stats`，保留可用的重解析操作，停用逐行预览和确认。确认拒绝留在预览页并按既有错误信封展示；有 `field` 或行级 `findings` 时定位相应区间、勾选项或问题行。`IMPORT_ROW_ERRORS` 的提示须符合资金流水部分确认限制。

成交、持仓与资金流水共用向导、批次轮询、预览分页、提示处理、确认和记录列表。资金流水的分支只承接已有的类型、字段和对应文案，包含覆盖区间、预览列、写入计数及适用的对账展示。

## 前端逐入口验收（待实施，使用虚构夹具）

| 入口 | 预期 |
| --- | --- |
| 上传类型 | 可选择「资金流水」，请求带 `kind=cash_movements`、账户与文件。选填覆盖时发送两端，资金流水不带快照时间。批次页标题为「资金流水」。交割单和持仓原入口可用。 |
| 预览 | 上传成功进入对应批次，解析后按账户、覆盖来源及资金流水列展示，分页和提示可用，原始行无账号。 |
| 提交 | 推断区间须先由用户确认才发送请求，并传 `acknowledge_coverage: true`。声明区间沿用现有确认。成功显示资金流水条数，仅表头且声明区间的零条结果也显示成功。 |
| 导入记录名称 | 同表中的三种已知类型显示各自中文名。资金流水成功与失败行均显示「资金流水」。 |
| 失败 | 分别模拟上传 422、解析失败和确认拒绝，展示既有问题详情。解析失败不请求 `/rows`。部分确认返回 `IMPORT_ROW_ERRORS` 时留在预览页，显示问题行并提示核对覆盖区间。 |
| 未知兜底 | 返回未识别的 `kind` 时该行显示「未知」，状态和计数仍可读。 |

## 前端实现落点

- `src/frontend/src/pages/portfolio/ImportWizardPage.tsx`（上传、批次详情、预览、确认和结果）、`src/frontend/src/pages/portfolio/PortfolioPage.tsx`（导入记录）。
- `src/frontend/src/api/accountTypes.ts`、`src/frontend/src/api/accountQueries.ts`（既有字段的前端类型与序列化）。
- `src/frontend/src/i18n/importLabels.ts`、`src/frontend/src/lib/importKind.ts`、`src/frontend/src/api/importCodes.ts`（标签、解析器归类和提示文案）。
- 依赖类型文案或 `ImportKind` 联合类型的前端测试随上述文件一并改，不另扩范围。`importParts.tsx` 的提示展示可复用，不必新造组件。
