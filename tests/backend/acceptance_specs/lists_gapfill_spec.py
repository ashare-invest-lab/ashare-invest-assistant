"""名单模块验收规格：§ADMIN-t777③ 与 19:44 裁定（cap=1/2 不拉部分来源）。

本文件不是可收集用例：目录名与文件名都不以 test_ 开头，函数也不以 test_ 开头，
pytest 默认不收集。不要加 pytest.mark、skip、xfail：编排者虽允许先标 xfail，
但 TEAM-RULES 禁用 marker/skip/xfail，故做成未接线验收模块，而不是 xfail 用例。

接线方式（N10 实现落地后按顺序做；不要把本文件直接改名成会无条件失败的收集用例）：

1. 新增 `tests/backend/unit/test_lists_gapfill_t777.py`（或同级可收集文件），导入本模块的
   夹具与 `spec_*` 断言，用假 transport + `AIA_TEST_DATABASE_URL` 隔离临时库驱动产品入口后
   调用断言。
2. 在 `tests/ci-groups.yaml` 把该 `test_` 文件登记为 `serial_pg`。
3. 仅当实现已使断言可绿后，再让该包装文件进入 CI 分片。本文件始终保持为规格源。

给后端 ai.0 对着实现。当前 main 仍为 `daily_delivery.DAILY_HTTP_LIMIT = 1` 且
`live_budget_issue()` 返回 `daily_http_budget_unresolved`，名单链路 0 次 HTTP；实现应按
`docs/contracts/daily-lists-batch.md` 改为 cap 计算，而不是继续硬拦截。

产品入口（接线时）：
`app.master.daily_delivery.request` / `publish_pending` / `apply_batch`，
`app.ingest.daily_lists.tick` / `process`，
`app.ingest.egress.single_egress` / `mairui_get`（同一证书令牌桶），
`app.master.mairui_snapshot.apply_delivery` / `latest_visible_flags` / `read_flags`。

只用虚构代码 999991–999995.SH。真外呼 0 次，不读真实 licence。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")
SOURCES = ("hslt_list", "bj_list", "kc_list")
PATHS = {
    "hslt_list": "/hslt/list/",
    "bj_list": "/bj/list/all/",
    "kc_list": "/kc/list/all/",
}
# 5 只虚构证券，与 t788 夹具号段一致，不使用真实代码。
CODES = (
    "999991.SH",
    "999992.SH",
    "999993.SH",
    "999994.SH",
    "999995.SH",
)
COMPLETE_DAY = dt.date(2026, 11, 12)
INCOMPLETE_DAY = dt.date(2026, 11, 13)
BUDGET_BELOW_COMPLETE = "daily_list_budget_below_complete"


@dataclass(frozen=True)
class HttpCall:
    """一次实际 HTTP（假 transport 记录），不论成功或失败。"""

    source: str
    path: str
    licence_id: UUID


@dataclass(frozen=True)
class TokenDebit:
    """共享证书令牌桶的一次扣额。"""

    licence_id: UUID
    source: str


@dataclass(frozen=True)
class SecurityState:
    code: str
    listing_status: str
    risk_flag: str | None = None


@dataclass
class ListBatchObservation:
    """一次名单批次跑完后的可观察结果。由将来的 test_ 包装填充，不在本模块访问数据库。

    `http_calls` 记录实际发出的请求；`successful_sources` 只含判定为成功合法列表的来源，
    二者不得混用（例如第 2 源 103 仍会进入 http_calls，但不进入 successful_sources）。
    """

    cap: int
    http_calls: list[HttpCall] = field(default_factory=list)
    token_debits: list[TokenDebit] = field(default_factory=list)
    budget_issue: str | None = None
    recorded_cap: int | None = None
    successful_sources: list[str] = field(default_factory=list)
    missing_sources: list[str] = field(default_factory=list)
    batch_stats: dict[str, Any] = field(default_factory=dict)
    parent_stats: dict[str, Any] = field(default_factory=dict)
    batch_id: UUID | None = None
    master_run_id: UUID | None = None
    reused_version_date: dt.date | None = None
    previous_securities: list[SecurityState] = field(default_factory=list)
    securities: list[SecurityState] = field(default_factory=list)
    flags_on_incomplete_day: dict[str, Any] = field(default_factory=dict)
    flags_version_date: dt.date | None = None
    incomplete_day_is_unknown: bool | None = None
    wrote_delisted: bool = False
    wrote_missing_from_list: bool = False
    listing_history_unchanged: bool = False
    risk_history_unchanged: bool = False


def sample_rows(*, trade_date: dt.date = COMPLETE_DAY) -> tuple[dict[str, Any], ...]:
    """完整名单用的虚构行：五码均 listed，名称仅作占位。"""
    px = Decimal("10.0000")
    rows = []
    for code in CODES:
        rows.append(
            {
                "code": code,
                "trade_date": trade_date,
                "name": "虚构" + code[:6],
                "listing_status": "listed",
                "adj_type": "none",
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "source": "mairui",
            }
        )
    return tuple(rows)


def _sources(calls: list[HttpCall]) -> list[str]:
    return [c.source for c in calls]


def _identity(row: SecurityState) -> tuple[str, str, str | None]:
    return (row.code, row.listing_status, row.risk_flag)


def _ledger_missing(obs: ListBatchObservation) -> list[str]:
    batch = obs.batch_stats.get("missing_sources")
    parent = obs.parent_stats.get("missing_sources")
    recorded = batch if batch is not None else parent
    assert recorded is not None, "批次或父运行必须写下 missing_sources"
    return list(recorded)


def spec_three_http_one_per_source_when_cap_at_least_3(obs: ListBatchObservation) -> None:
    """cap≥3：每个交易日三份来源各 1 次，恰好 3 次 HTTP，路径与 LISTS 一致。"""
    assert obs.cap >= 3
    assert obs.budget_issue is None
    assert len(obs.http_calls) == 3
    assert _sources(obs.http_calls) == list(SOURCES)
    assert obs.successful_sources == list(SOURCES)
    for call in obs.http_calls:
        assert call.path == PATHS[call.source]
        assert call.source in SOURCES


def spec_second_source_103_stops_without_third_call(obs: ListBatchObservation) -> None:
    """第 2 份返回 103：共 2 次 HTTP，第 3 份不发；成功来源只有第 1 份。"""
    assert len(obs.http_calls) == 2
    assert _sources(obs.http_calls) == list(SOURCES[:2])
    assert SOURCES[2] not in _sources(obs.http_calls)
    assert obs.successful_sources == [SOURCES[0]]
    assert set(obs.missing_sources) == {SOURCES[1], SOURCES[2]}


def spec_same_day_rerun_and_attempted_sources_do_not_exceed_three(
    first: ListBatchObservation, second: ListBatchObservation
) -> None:
    """同日再次触发：复用同一批次与父运行；已 attempted 的来源不重发；合计 ≤3 次 HTTP。"""
    assert first.batch_id is not None and first.batch_id == second.batch_id
    assert first.master_run_id is not None and first.master_run_id == second.master_run_id
    total = len(first.http_calls) + len(second.http_calls)
    assert total <= 3
    attempted = set(_sources(first.http_calls))
    assert not any(call.source in attempted for call in second.http_calls)
    if attempted == set(SOURCES):
        assert second.http_calls == []


def spec_shared_licence_token_bucket_counts_each_call(obs: ListBatchObservation) -> None:
    """三次名单请求都计入同一张证书的共享令牌桶，不得另设旁路额度。"""
    assert len(obs.http_calls) == 3
    assert len(obs.token_debits) == 3
    licence_ids = {c.licence_id for c in obs.http_calls}
    debit_ids = {d.licence_id for d in obs.token_debits}
    assert len(licence_ids) == 1
    assert licence_ids == debit_ids
    assert _sources(obs.http_calls) == [d.source for d in obs.token_debits]


def spec_cap_below_3_records_and_sends_zero_http(obs: ListBatchObservation) -> None:
    """19:44 裁定：cap 为 1 或 2 时不拉部分来源，0 次 HTTP，记原因与 cap，并保留旧版。"""
    assert obs.cap in (1, 2)
    assert obs.http_calls == []
    assert obs.token_debits == []
    assert obs.successful_sources == []
    assert obs.budget_issue == BUDGET_BELOW_COMPLETE
    assert obs.recorded_cap == obs.cap
    assert obs.batch_stats.get("cap") == obs.cap or obs.parent_stats.get("cap") == obs.cap
    assert obs.listing_history_unchanged is True
    assert obs.risk_history_unchanged is True
    assert obs.wrote_delisted is False
    assert obs.wrote_missing_from_list is False


def spec_incomplete_records_missing_sources(obs: ListBatchObservation) -> None:
    """三份不齐：按实际成功来源求差集，并写在批次与父运行账本上。"""
    expected = [name for name in SOURCES if name not in obs.successful_sources]
    assert expected, "本断言只用于不齐批次"
    assert list(obs.missing_sources) == expected
    assert not set(obs.missing_sources) & set(obs.successful_sources)
    ledger = _ledger_missing(obs)
    assert list(ledger) == expected
    if "missing_sources" in obs.batch_stats and "missing_sources" in obs.parent_stats:
        assert list(obs.batch_stats["missing_sources"]) == list(obs.parent_stats["missing_sources"])


def spec_version_date_is_last_complete_and_incomplete_day_not_impersonated(
    obs: ListBatchObservation,
) -> None:
    """读取方看到的版本日是上一完整交易日；不齐当日逐码为 null+gap，不得冒充最新。"""
    assert obs.reused_version_date == COMPLETE_DAY
    assert obs.flags_version_date == COMPLETE_DAY
    assert obs.incomplete_day_is_unknown is True
    assert set(obs.flags_on_incomplete_day) == set(CODES)
    for code in CODES:
        value = obs.flags_on_incomplete_day[code]
        assert isinstance(value, dict), f"{code} 须返回 flag 字典"
        assert value.get("f.is_st") is None, f"{code} 不齐当日不得回填旧 flag"
        assert value.get("gap") is True, f"{code} 不齐当日须记 gap"


def spec_incomplete_keeps_previous_complete_version(obs: ListBatchObservation) -> None:
    """三份不齐时保留上次的完整版本：主表 listing_status / risk_flag 与历史均不变。"""
    assert obs.previous_securities, "须提供上一完整版本主表快照以便逐项对照"
    assert obs.listing_history_unchanged is True
    assert obs.risk_history_unchanged is True
    assert {row.code for row in obs.securities} == set(CODES)
    assert {_identity(row) for row in obs.securities} == {
        _identity(row) for row in obs.previous_securities
    }
    assert all(row.listing_status == "listed" for row in obs.securities)


def spec_incomplete_does_not_batch_delist(obs: ListBatchObservation) -> None:
    """不齐时不写 delisted，不写 missing_from_list，不做任何批量退市。"""
    assert obs.wrote_delisted is False
    assert obs.wrote_missing_from_list is False
    assert all(row.listing_status not in {"delisted", "missing_from_list"} for row in obs.securities)
