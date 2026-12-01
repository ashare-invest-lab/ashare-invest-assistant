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
    dm_values: tuple[str, str], mapped_codes: tuple[str | None, str | None]
) -> None:
    rows = [
        {"dm": dm, "code": code, "ts": TS} for dm, code in zip(dm_values, mapped_codes, strict=True)
    ]
    normalised = realtime_collect._normalise_rows(REQUESTED, iter(rows), NOW)

    assert [row["code"] for row in normalised] == REQUESTED
    assert [row["ts"] for row in normalised] == [NOW.astimezone(dt.UTC)] * 2
    assert [row["payload"] for row in normalised] == rows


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
            {"duplicate": 1, "coverage": 0, "matched": 1, "form_suffix": 1, "form_prefix": 1},
            id="duplicate",
        ),
        pytest.param(
            REQUESTED,
            [{"dm": "600000"}],
            {"coverage": 1, "matched": 1, "form_digits": 1},
            id="partial-coverage",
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
            [{"dm": "600000.SZ", "code": "600000"}],
            {"unmatched": 1, "form_suffix": 1},
            id="ambiguous-mapped-code",
        ),
        pytest.param(
            AMBIGUOUS,
            [{"dm": "600000.SZ"}],
            {"coverage": 1, "matched": 1, "form_suffix": 1},
            id="exchange-resolves-ambiguity",
        ),
        pytest.param(
            REQUESTED,
            [{"dm": "600000.SH"}, {"dm": "sh600000"}, {}, {"dm": "bad"}, {"dm": "600001"}],
            {
                "matched": 1,
                "dm_missing": 1,
                "dm_format": 1,
                "unmatched": 1,
                "duplicate": 1,
                "coverage": 1,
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
    rows = [{**row, "ts": TS, "price": "SECRET-PAYLOAD"} for row in fields]
    timestamp = Mock(wraps=realtime_collect._quote_timestamp)
    monkeypatch.setattr(realtime_collect, "_quote_timestamp", timestamp)

    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match=r"^realtime_code_invalid$"
    ):
        realtime_collect._normalise_rows(requested, iter(rows), NOW)

    timestamp.assert_not_called()
    counts = {
        "requested": len(requested),
        "rows": len(rows),
        "matched": 0,
        "dm_missing": 0,
        "dm_format": 0,
        "unmatched": 0,
        "duplicate": 0,
        "coverage": len(requested),
        "form_digits": 0,
        "form_suffix": 0,
        "form_prefix": 0,
        "form_other": 0,
        **expected,
    }
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING
    assert caplog.messages == [
        "实时行情代码校验失败 " + " ".join(f"{key}={value}" for key, value in counts.items())
    ]
    for code in requested:
        assert code.split(".", 1)[0] not in caplog.text
    for row in rows:
        for value in row.values():
            assert str(value) not in caplog.text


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
    assert fetch.call_args.kwargs["query"] == "?stock_codes=600000.SH,000001.SZ"
    write_rows.assert_called_once()
    assert write_rows.call_args.args[0] is write_conn
    assert [row["code"] for row in write_rows.call_args.args[1]] == REQUESTED
