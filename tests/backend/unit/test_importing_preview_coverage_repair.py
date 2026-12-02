"""Deterministic synthetic regression for preview branches lost in full-suite coverage."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from app.importing import findings as F
from app.importing.parsers.tdx import TRADES
from app.importing.preview import (
    PreviewContext,
    PreviewOptions,
    RowResult,
    SecurityInfo,
    _choice,
    _market_for,
    _row_warnings,
    preview_bytes,
)
from app.importing.text import display_width

TRADE_DATE = dt.date(2026, 11, 16)
UPLOADED_AT = dt.datetime(2026, 11, 16, 10, tzinfo=dt.UTC)


def context() -> PreviewContext:
    return PreviewContext(
        account_id="synthetic-coverage-repair",
        today=TRADE_DATE,
        uploaded_at=UPLOADED_AT,
        holder_hmac=lambda value: value,
    )


def security() -> SecurityInfo:
    return SecurityInfo(
        code="600000",
        name="合成主数据名称",
        exchange="SH",
        type="stock",
        board="main",
    )


def test_market_prefers_the_supplied_security_master() -> None:
    ctx = context()
    info = security()
    ctx.securities = {info.code: info}
    assert _market_for(info.code, ctx) == "SH"


def test_row_warnings_report_a_security_name_mismatch() -> None:
    ctx = context()
    info = security()
    ctx.securities = {info.code: info}
    row = RowResult(row_no=7, kind="trade", normalized={})
    parsed = {
        7: {
            "security_code": info.code,
            "name": "合成文件别名",
            "side": "sell",
            "net_amount": None,
            "holder_market": None,
            "trade_date": TRADE_DATE,
            "trade_time": None,
            "qty": Decimal(100),
        }
    }

    _row_warnings([row], parsed, ctx)

    assert [finding["code"] for finding in row.findings] == ["IMPORT_NAME_MISMATCH"]
    assert row.findings[0]["params"]["name_raw"] == "合成文件别名"
    assert row.findings[0]["params"]["name"] == info.name


def test_choice_returns_the_recorded_effective_resolution() -> None:
    finding = F.make("IMPORT_UNKNOWN_SECURITY", row_no=7, code="600000")
    finding["resolution"] = {"choice": "skip_row"}
    row = RowResult(row_no=7, kind="trade", normalized={}, findings=[finding])
    assert _choice(row, "IMPORT_UNKNOWN_SECURITY") == "skip_row"
    assert _choice(row, "IMPORT_NAME_MISMATCH") is None


def preview_chain(
    entries: list[tuple[str, str]], *, ctx: PreviewContext | None = None, event: bool = False
) -> list[tuple[int, str]]:
    def line(values: list[str]) -> str:
        return "".join(v + " " * (20 - display_width(v)) for v in values).rstrip()

    names = {column.field: column.name for column in TRADES.columns}
    fields = (
        "trade_date trade_time security_code name biz qty price amount "
        "trade_no net_amount balance other_fee"
    )
    lines = [line([names[field] for field in fields.split()])]
    for i, (clock, balance) in enumerate(entries):
        day, _, tm = clock.rpartition(" ")
        lines.append(
            line(
                [
                    day or "20261116",
                    tm or "0",
                    "999991",
                    "合成",
                    "股息红利税补缴" if event and i == 1 else "证券买入",
                    "100",
                    "5",
                    "500",
                    f"S{i}",
                    "-500",
                    balance,
                    "0",
                ]
            )
        )
    data = ("\n".join(lines) + "\n").encode("utf-8-sig")
    result = preview_bytes(data, "trades", PreviewOptions(), ctx or context())
    assert result.status == "previewed"
    assert [r.row_no for r in result.rows] == list(range(2, len(entries) + 2))
    for r, (clock, balance) in zip(result.rows, entries, strict=True):
        if not balance:
            # TDX treats an absent column in the middle of a line as malformed.
            assert r.has_error
            assert r.normalized is None
            continue
        assert r.normalized is not None
        assert not r.has_error
        assert r.normalized["trade_time"] == (clock.split(" ")[-1] or None)
        assert Decimal(r.normalized["_balance"]) == Decimal(balance)
    return [
        (f["row_no"], f["params"]["diff"])
        for row in result.rows
        for f in row.findings
        if f["code"] == "IMPORT_CASH_CHAIN_BREAK"
    ]


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ([("09:45:00", "1500"), ("10:15:00", "990")], [(3, "-10.00")]),
        ([("10:15:00", "1000"), ("09:45:00", "1500")], []),
        ([("10:15:00", "1500"), ("09:45:00", "1000")], [(2, "1000.00")]),
        ([("10:15:00", "0"), ("20261113 14:20:00", "500")], []),
        ([("09:45:00", "1500"), ("09:45:00", "990")], []),
        ([("09:45:00", "1500"), ("", "1000"), ("10:15:00", "490")], []),
        ([("09:45:00", "1500"), ("10:00:00", ""), ("10:15:00", "500")], []),
        ([("20261113 ", "1500"), ("09:45:00", "1000"), ("10:15:00", "490")], [(4, "-10.00")]),
    ],
)
def test_preview_chain_uses_business_order(
    entries: list[tuple[str, str]], expected: list[tuple[int, str]]
) -> None:
    assert preview_chain(entries) == expected


def test_preview_chain_does_not_join_separate_files_or_skip_another_fill() -> None:
    ctx = context()
    assert preview_chain([("09:45:00", "1500")], ctx=ctx) == []
    assert preview_chain([("10:15:00", "500")], ctx=ctx) == []
    ctx.ledger = [(TRADE_DATE, "10:00:00", "999992", Decimal(100))]
    assert preview_chain([("09:45:00", "1500"), ("10:15:00", "500")], ctx=ctx) == []


def test_preview_chain_does_not_skip_events_or_hide_a_later_proven_break() -> None:
    rows = [("09:45:00", "1500"), ("10:00:00", "900"), ("10:15:00", "510"), ("11:00:00", "0")]
    assert preview_chain(rows, event=True) == [(5, "-10.00")]
