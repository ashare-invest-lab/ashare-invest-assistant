"""契约 §1.3–§1.4、§3.1 和 §6.1 的响应模型与存档兼容验收。"""

import datetime as dt
import json

import pytest
from app.aggregates import models as aggregates
from app.reports import models as reports
from pydantic import ValidationError

PUBLIC_FIELDS = {
    "account_snapshot_as_of": "2026-12-05T15:00:00+08:00",
    "account_snapshot_stale": True,
}
OLD_FIELDS = {"status": "not_imported", "as_of": None}
COUNTS = {"diff_count": 0, "important_count": 0}


@pytest.mark.parametrize(
    "model,old",
    [
        (reports.Reconciliation, OLD_FIELDS | COUNTS),
        (aggregates.Reconciliation, OLD_FIELDS | COUNTS),
        (aggregates.ReconciliationResult, OLD_FIELDS | {"items": []}),
    ],
    ids=["daily-report", "today", "reconciliation"],
)
def test_f4_models_round_trip_snapshot_fields(model, old):
    """契约 §3.1 A19-F4 — 三个响应模型往返保留快照键；会让它失败的错误实现：只改了 dict 而模型未声明，被 response_model 静默丢键；只改一个入口。"""
    defaults = model.model_validate_json(json.dumps(old)).model_dump(mode="json")
    assert defaults == old | {
        "account_snapshot_as_of": None,
        "account_snapshot_stale": False,
    }  # 捕获模型漏声明字段、默认字段或破坏既有对账块
    result = model.model_validate_json(json.dumps(old | PUBLIC_FIELDS))
    assert result.account_snapshot_as_of == dt.datetime.fromisoformat(
        PUBLIC_FIELDS["account_snapshot_as_of"]
    )  # 捕获未声明字段或把快照时间误用为 run 时间
    dumped = result.model_dump(mode="json")
    assert (
        dt.datetime.fromisoformat(dumped["account_snapshot_as_of"]).utcoffset()
        is not None
    )  # 捕获丢失时区
    assert dumped["account_snapshot_stale"] is True  # 捕获未声明字段或被默认值覆盖
    with pytest.raises(ValidationError):
        model.model_validate_json(
            json.dumps(old | PUBLIC_FIELDS | {"account_snapshot_stale": None})
        )


def test_f9_report_accepts_old_and_new_archive_during_rollback():
    """契约 §3.1 A19-F9、§6.1 — 旧对账块有默认值，新存档在回退计算后仍可读；会让它失败的错误实现：字段无默认值 → 校验报错 500；回退时连模型声明一起删除。"""
    old = OLD_FIELDS | COUNTS
    legacy = reports.Reconciliation.model_validate_json(json.dumps(old)).model_dump(
        mode="json"
    )
    assert (
        "account_snapshot_as_of" in legacy
        and legacy["account_snapshot_as_of"] is None
        and legacy.get("account_snapshot_stale") is False
    )  # 捕获旧存档缺省键丢失或值错误
    current = reports.Reconciliation.model_validate_json(
        json.dumps(old | PUBLIC_FIELDS)
    ).model_dump(mode="json")
    assert current["account_snapshot_stale"] is True  # 捕获回退时禁止新存档字段
