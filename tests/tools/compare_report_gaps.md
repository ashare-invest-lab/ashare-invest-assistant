# 日报缺项离线比对

在仓库根目录用 Python 3.12 或更新版本运行。工具从两个本地文件读取 UTF-8 JSON，向标准输出写匿名汇总与逐项引用。退出 0 表示完成比对，退出 2 表示输入无效。也可调用 `tests.tools.compare_report_gaps.compare_reports(baseline_dict, later_dict)`。

```powershell
python tests/tools/compare_report_gaps.py baseline.json later.json
python -m unittest -v tests.tools.test_compare_report_gaps
```

## 准备输入

- 同一人及同一账户范围，两份文件共用一个明确分配的 `scope-N`。每张卡使用同一个 `CN`，卡片移除后也保留原映射，新增卡另外编号。卡清单包含当份日报全部卡，包括没有缺项的卡。映射和真实标识保留在原取证环境。
- 输入完整的主 `gaps` 数组，`n` 是当份日报从 1 开始的原序号。按脱敏后的原键匹配，例如 `stocks.C1.capital.f.amount`。账户卡片价格键写作 `account.C1.price`。108 项原编号来自 [108 方案](../../docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md)第 6 节。市场子缺项若进入新版主数组，保留原子键。
- `reason` 是统一的小写原因码，允许下划线和数字。冻结日报的原原因码均为 `no_source`，若取证已确认具体原因，用同一套原因码在两份快照整理，例如 `missing_input_or_warmup`。保留冻结原号，去除原消息及自由文本。
- 对准备核实的条目，在原缺项和新报同字段核验中填相同的 `basis`、`value_type` 和 `unit`。匿名 `basis-N` 绑定取证人员核对过的字段含义、单位、账户/卡片覆盖、适用条件及取值口径。变更口径时换编号。原项可省略这三项，之后仍可比对缺项清单。已知的成交额和日盈亏使用 `number` / `cny`，涨跌停布尔键使用 `boolean` / `bool`。
- 可选的 `checks` 给出新报实际字段读数。核对读数有效交易日 `for_trade_date`、新报采用的时点 `for_cutoff` 和读数最早可见时刻 `available_at`。日报 `cutoff` 应使用冻结生成所用的知识截止时刻。历史公告等读数可以较早发布，取证人员须确认该读数在指定交易日及截止时点有效。日线、日盈亏等要求当期读数的字段须核对真实归属。
- `status` 可为 `qualified`、`unknown`、`not_applicable` 或 `unqualified`。类型 `number` 使用有限数值，包括 `0`。类型 `boolean` 使用 `true` 或 `false`。已核实并可匿名化的文本或复合读数使用类型 `token` 和 `"value-N"`。未知读数写 `null`。实测账户读数可填 `"value":null,"value_ref":"value-N"`，原值和对应类型的核验记录留在原取证环境。没有证据引用时将 `evidence` 填为 `null`，有引用时使用当地可追溯的 `evidence-N`。
- `strategy_active` 用 `true`、`false` 或 `null` 表示。策略管道和单股建议要求两份日报均有已启用策略才允许判恢复。表内字段只接受约定形状，原始回包与账户或持仓明细无需进入输入文件。

### 合成基线 `baseline.json`

```json
{
  "schema_version": 1, "scope": "scope-1", "trade_date": "2026-12-01",
  "cutoff": "2026-12-01T17:30:00+08:00", "strategy_active": false,
  "cards": ["C1"],
  "gaps": [{
    "n": 1, "key": "stocks.C1.capital.f.amount", "reason": "no_source",
    "basis": "basis-1", "value_type": "number", "unit": "cny"
  }]
}
```

### 合成新报 `later.json`

```json
{
  "schema_version": 1, "scope": "scope-1", "trade_date": "2026-12-02",
  "cutoff": "2026-12-02T17:30:00+08:00", "strategy_active": false,
  "cards": ["C1"], "gaps": [],
  "checks": [{
    "key": "stocks.C1.capital.f.amount", "basis": "basis-1",
    "value_type": "number", "unit": "cny", "status": "qualified",
    "value": 0, "for_trade_date": "2026-12-02", "for_cutoff": "2026-12-02T17:30:00+08:00",
    "available_at": "2026-12-02T17:10:00+08:00", "evidence": "evidence-1"
  }]
}
```

## 读取结果

- `still_listed` 含原键仍在的条目，其中 `reason_changed` 是原因码改变的子集。按 `original_gaps` 的原序号回看，重排卡片只改变 `later_n`。
- 原键随卡移除计入 `on_removed_cards`。新缺项分为新卡的 `new_on_new_cards` 和原范围内的 `new_in_existing_scope`。
- `no_longer_listed` 是仍在原账户或卡片范围、而新主数组没列该键的项。子集 `comparable_no_longer_listed` 要求同键、同口径、适用交易日和截止匹配、并满足当地策略条件。
- 只有 `verified_recovered` 计入已证恢复。可比后仍需合格非空读数、截止前可见时间和匿名证据号。其余未列项计入 `unverified`。市场总缺项拆成子项后，仍有市场子缺项时总缺项保持未证实。

结果中的 `verification_scope=provided_anonymized_evidence` 表示判定依据是提交的匿名证据。原件完整性、账户与卡片别名归属、来源与单位、读数质量和证据真实性由取证人核实，匿名编号仅用于回查。工具只读取给定的本地文件，输出匿名引用与计数。
