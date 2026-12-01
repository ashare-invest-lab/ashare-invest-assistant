"""使用虚构行情验证实时代码匹配和脱敏计数。"""

# ruff: noqa: S101

from __future__ import annotations

import datetime as dt
import logging
import uuid
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.marketdata import realtime_collect

TS = "2030-06-11T10:00:00+08:00"
NOW = dt.datetime.fromisoformat(TS)
REQUESTED = ["600000.SH", "000001.SZ"]
SH_ONLY = ["600000.SH"]
AMBIGUOUS = ["600000.SH", "600000.SZ"]


@pytest.mark.parametrize(
    ("dm_values", "mapped_codes"),
    [
        (("600000.SH", "000001.sz"), (None, None)),
        (("sh600000", "SZ000001"), (None, None)),
        ((" 600000 ", "000001"), (None, None)),
        (("600000", "000001"), (" sh600000 ", "000001.sz")),
    ],
    ids=["suffix", "prefix", "whitespace", "digits-with-mapped-code"],
)
def test_normalise_supported_code_forms(
    dm_values: tuple[str, str],
    mapped_codes: tuple[str | None, str | None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    rows = [
        {"dm": dm, "code": code, "ts": TS} for dm, code in zip(dm_values, mapped_codes, strict=True)
    ]
    normalised = realtime_collect._normalise_rows(REQUESTED, iter(rows), NOW)

    assert [row["code"] for row in normalised] == REQUESTED
    assert [row["ts"] for row in normalised] == [NOW.astimezone(dt.UTC)] * 2
    assert [row["payload"] for row in normalised] == rows
    assert caplog.messages == []


@pytest.mark.parametrize("dm", ["830001.bj", "Bj830001"])
def test_normalise_bj_exchange_forms(dm: str) -> None:
    normalised = realtime_collect._normalise_rows(["830001.BJ"], [{"dm": dm, "ts": TS}], NOW)

    assert [row["code"] for row in normalised] == ["830001.BJ"]


@pytest.mark.parametrize(
    ("requested", "fields", "expected"),
    [
        pytest.param(SH_ONLY, [{}], {"dm_missing": 1, "form_other": 1}, id="missing-dm"),
        pytest.param(SH_ONLY, [{"dm": None}], {"dm_missing": 1, "form_other": 1}, id="null-dm"),
        pytest.param(SH_ONLY, [{"dm": 600000}], {"dm_format": 1, "form_other": 1}, id="integer"),
        pytest.param(SH_ONLY, [{"dm": "60000"}], {"dm_format": 1, "form_other": 1}, id="short"),
        pytest.param(
            SH_ONLY, [{"dm": "600000.XX"}], {"dm_format": 1, "form_other": 1}, id="bad-suffix"
        ),
        pytest.param(
            SH_ONLY, [{"dm": "hk600000"}], {"dm_format": 1, "form_other": 1}, id="bad-prefix"
        ),
        pytest.param(
            SH_ONLY, [{"dm": "600000.SZ"}], {"unmatched": 1, "form_suffix": 1}, id="wrong-exchange"
        ),
        pytest.param(
            SH_ONLY, [{"dm": "600001"}], {"unmatched": 1, "form_digits": 1}, id="unrequested"
        ),
        pytest.param(
            SH_ONLY,
            [{"dm": "600000.SH"}, {"dm": "sh600000"}],
            {"duplicate": 1, "form_suffix": 1, "form_prefix": 1},
            id="duplicate",
        ),
        pytest.param(REQUESTED, [], {"coverage": 2}, id="empty-response"),
        pytest.param(
            REQUESTED,
            [{"dm": "600000.SH", "code": "sz000001"}],
            {"unmatched": 1, "form_suffix": 1},
            id="mapped-code-mismatch",
        ),
        pytest.param(
            SH_ONLY,
            [{"dm": "600000.SH", "code": 600000}],
            {"unmatched": 1, "form_suffix": 1},
            id="mapped-code-format",
        ),
        pytest.param(
            AMBIGUOUS, [{"dm": "600000"}], {"unmatched": 1, "form_digits": 1}, id="ambiguous-dm"
        ),
        pytest.param(
            AMBIGUOUS,
            [{"dm": "600000.SZ"}, {"dm": "sh600000"}],
            {"unmatched": 2, "form_suffix": 1, "form_prefix": 1},
            id="ambiguous-dm-with-exchange",
        ),
        pytest.param(
            REQUESTED,
            [{"dm": "600000.SH"}, {"dm": "sh600000"}, {}, {"dm": "bad"}, {"dm": "600001"}],
            {
                "dm_missing": 1,
                "dm_format": 1,
                "unmatched": 1,
                "duplicate": 1,
                "form_digits": 1,
                "form_suffix": 1,
                "form_prefix": 1,
                "form_other": 2,
            },
            id="counts-whole-batch",
        ),
    ],
)
def test_invalid_code_batch_logs_only_counts(
    requested: list[str],
    fields: list[dict[str, object]],
    expected: dict[str, int],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [{**row, "ts": TS, "price": "synthetic-payload"} for row in fields]
    timestamp = Mock(wraps=realtime_collect._quote_timestamp)
    monkeypatch.setattr(realtime_collect, "_quote_timestamp", timestamp)

    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match=r"^realtime_code_invalid$"
    ):
        realtime_collect._normalise_rows(requested, iter(rows), NOW)

    timestamp.assert_not_called()
    _assert_code_log(caplog, requested, rows, matched=0, expected=expected)


def _assert_code_log(
    caplog: pytest.LogCaptureFixture,
    requested: list[str],
    rows: list[dict[str, object]],
    *,
    matched: int,
    expected: dict[str, int],
) -> None:
    counts = {
        "requested": len(requested),
        "rows": len(rows),
        "matched": matched,
        "dm_missing": 0,
        "dm_format": 0,
        "unmatched": 0,
        "duplicate": 0,
        "coverage": len(requested) - matched,
        "form_digits": 0,
        "form_suffix": 0,
        "form_prefix": 0,
        "form_other": 0,
        **expected,
    }
    heading = "实时行情代码部分覆盖" if matched else "实时行情代码校验失败"
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING
    assert caplog.messages == [
        heading + " " + " ".join(f"{key}={value}" for key, value in counts.items())
    ]
    for code in requested:
        assert code.split(".", 1)[0] not in caplog.text
    for row in rows:
        for value in row.values():
            assert str(value) not in caplog.text


@pytest.mark.parametrize(
    ("discarded", "expected"),
    [
        pytest.param([], {"form_digits": 1}, id="missing-response"),
        pytest.param(
            [{"dm": "bad"}, {"dm": "600002"}],
            {"dm_format": 1, "unmatched": 1, "form_digits": 2, "form_other": 1},
            id="invalid-rows",
        ),
        pytest.param(
            [{"dm": "600000"}, {"dm": "600000.SH"}, {"dm": "sh600000"}],
            {"duplicate": 2, "form_digits": 2, "form_suffix": 1, "form_prefix": 1},
            id="discard-all-duplicates",
        ),
    ],
)
def test_partial_batch_keeps_only_matched_rows_and_logs_counts(
    discarded: list[dict[str, object]],
    expected: dict[str, int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    valid = {"dm": "000001", "ts": TS}
    rows = [{**row, "t": "synthetic-invalid-time"} for row in discarded]
    rows.insert(1, valid)

    normalised = realtime_collect._normalise_rows(REQUESTED, iter(rows), NOW)

    assert [row["code"] for row in normalised] == ["000001.SZ"]
    assert [row["payload"] for row in normalised] == [valid]
    _assert_code_log(caplog, REQUESTED, rows, matched=1, expected=expected)


@pytest.mark.parametrize("t", ["2030-06-11 10:00:00", TS])
def test_t003_fields_take_precedence_over_legacy_keys(t: str) -> None:
    (row,) = realtime_collect._normalise_rows(
        SH_ONLY,
        [
            {
                "dm": "600000",
                "t": t,
                "ts": "invalid-legacy-time",
                "p": "12.34",
                "price": "90",
                "pc": "1.20",
                "pct_change": "9",
                "cje": "123400.00",
                "amount": "900",
                "v": "100",
                "tv": "5",
                "pv": "8",
                "is_suspended": True,
                "limit_up": True,
                "limit_down": True,
            }
        ],
        NOW,
    )

    assert row["ts"] == dt.datetime(2030, 6, 11, 2, tzinfo=dt.UTC)
    assert (row["price"], row["pct_change"], row["amount"]) == ("12.34", "1.20", "123400.00")
    for key in ("volume", "is_suspended", "limit_up", "limit_down"):
        assert row[key] is None


def test_null_t003_fields_fall_back_to_legacy_keys() -> None:
    (row,) = realtime_collect._normalise_rows(
        SH_ONLY,
        [
            {
                "dm": "600000",
                "t": None,
                "ts": TS,
                "p": None,
                "price": "12.34",
                "pc": None,
                "pct_change": "1.20",
                "cje": None,
                "amount": "123400.00",
                "volume": "100",
            }
        ],
        NOW,
    )

    assert row["ts"] == NOW.astimezone(dt.UTC)
    assert (row["price"], row["pct_change"], row["amount"], row["volume"]) == (
        "12.34",
        "1.20",
        "123400.00",
        "100",
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("t", "2030-06-11T10:00:00"),
        ("t", "2030-06-11 10:00:00 "),
        ("t", "2030-02-30 10:00:00"),
        ("ts", "2030-06-11 10:00:00"),
        ("ts", "2030-06-11T10:00:00"),
    ],
)
def test_matched_row_with_invalid_timestamp_stops_partial_batch(key: str, value: str) -> None:
    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match=r"^realtime_timestamp_invalid$"
    ):
        realtime_collect._normalise_rows(REQUESTED, [{"dm": "600000", "ts": TS, key: value}], NOW)


def test_collect_realtime_quotes_writes_suffix_codes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clock = SimpleNamespace(trade_date=NOW.date(), session=SimpleNamespace(value="morning"))
    write_conn = Mock()
    engine = Mock()
    engine.begin.return_value = nullcontext(write_conn)
    fetch = Mock(return_value=(200, [{"dm": "600000.SH", "ts": TS}, {"dm": "000001.sz", "ts": TS}]))
    write_rows = Mock(return_value=2)
    monkeypatch.setenv("MAIRUI_MODE", "live")
    monkeypatch.setattr(realtime_collect, "HALT", tmp_path / "HALT")
    monkeypatch.setattr(realtime_collect, "_open_clock", Mock(return_value=clock))
    monkeypatch.setattr(realtime_collect, "active_licence_id", Mock(return_value=uuid.UUID(int=2)))
    monkeypatch.setattr(realtime_collect, "_owned_codes", Mock(return_value=REQUESTED))
    monkeypatch.setattr(realtime_collect, "_fetch_with_egress", fetch)
    monkeypatch.setattr(realtime_collect, "_write_rows", write_rows)

    result = realtime_collect.collect_realtime_quotes(
        Mock(),
        Mock(realtime_quotes_source="mairui"),
        owner=uuid.UUID(int=1),
        now=NOW,
        engine=engine,
        stop=tmp_path / "STOP",
    )

    assert result == 2
    fetch.assert_called_once()
    assert fetch.call_args.kwargs["query"] == "?stock_codes=600000,000001"
    write_rows.assert_called_once()
    assert write_rows.call_args.args[0] is write_conn
    assert [row["code"] for row in write_rows.call_args.args[1]] == REQUESTED
