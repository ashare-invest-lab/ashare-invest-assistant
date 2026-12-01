"""使用虚构行情验证实时代码匹配和脱敏计数。"""

# ruff: noqa: S101

from __future__ import annotations

import datetime as dt
import logging
import re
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
TWO_CHUNKS = [f"{600000 + i}.SH" for i in range(21)]
RAW_VOLUMES = {"volume": "100", "v": "50", "tv": "5", "pv": "8"}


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
    batch_id: uuid.UUID | str | None = None,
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
    if batch_id is not None:
        heading += f" batch_id={batch_id}"
    counters = " ".join(f"{key}={value}" for key, value in counts.items())
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING
    assert caplog.messages == [f"{heading} {counters}"]
    message = caplog.messages[0].replace(f" batch_id={batch_id}", "", 1)
    assert re.search(r"\b[0-9]{6}\b", message) is None
    for code in requested:
        assert code.split(".", 1)[0] not in message
    for row in rows:
        for value in row.values():
            assert str(value) not in message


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
                **RAW_VOLUMES,
            }
        ],
        NOW,
    )

    assert row["ts"] == NOW.astimezone(dt.UTC)
    assert (row["price"], row["pct_change"], row["amount"]) == ("12.34", "1.20", "123400.00")
    assert row["volume"] is None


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


@pytest.fixture
def mocked_collection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Mock, Mock, Mock]:
    clock = SimpleNamespace(trade_date=NOW.date(), session=SimpleNamespace(value="morning"))
    engine = Mock()
    engine.begin.return_value = nullcontext(Mock())
    fetch = Mock()
    write_rows = Mock(side_effect=lambda _conn, rows, _batch_id: len(rows))
    monkeypatch.setenv("MAIRUI_MODE", "live")
    monkeypatch.setattr(realtime_collect, "HALT", tmp_path / "HALT")
    monkeypatch.setattr(realtime_collect, "_open_clock", Mock(return_value=clock))
    monkeypatch.setattr(realtime_collect, "active_licence_id", Mock(return_value=uuid.UUID(int=2)))
    monkeypatch.setattr(realtime_collect, "_owned_codes", Mock(return_value=TWO_CHUNKS))
    monkeypatch.setattr(realtime_collect, "_fetch_with_egress", fetch)
    monkeypatch.setattr(realtime_collect, "_write_rows", write_rows)
    return engine, fetch, write_rows


def _collect(engine: Mock, tmp_path: Path) -> int:
    return realtime_collect.collect_realtime_quotes(
        Mock(),
        SimpleNamespace(realtime_quotes_source="mairui", redis_url=None),
        owner=uuid.UUID(int=1),
        now=NOW,
        engine=engine,
        stop=tmp_path / "STOP",
    )


def test_collect_realtime_quotes_writes_suffix_codes(
    mocked_collection: tuple[Mock, Mock, Mock], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine, fetch, write_rows = mocked_collection
    first = [{"dm": code, "ts": TS, **RAW_VOLUMES} for code in TWO_CHUNKS[:20]]
    last = [{"dm": TWO_CHUNKS[-1].lower(), "ts": TS, **RAW_VOLUMES}]
    fetch.side_effect = [(200, first), (200, last)]

    assert _collect(engine, tmp_path) == len(TWO_CHUNKS)

    assert [call.kwargs["query"] for call in fetch.call_args_list] == [
        "?stock_codes=" + ",".join(code.split(".", 1)[0] for code in TWO_CHUNKS[:20]),
        "?stock_codes=600020",
    ]
    write_rows.assert_called_once()
    conn, rows, _ = write_rows.call_args.args
    assert conn is engine.begin.return_value.enter_result
    assert [row["code"] for row in rows] == TWO_CHUNKS
    assert all(row["volume"] is None for row in rows)
    assert caplog.messages == []


def test_collect_keeps_matches_when_last_chunk_is_empty(
    mocked_collection: tuple[Mock, Mock, Mock], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine, fetch, write_rows = mocked_collection
    returned = [{"dm": code.split(".", 1)[0], "ts": TS} for code in TWO_CHUNKS[:20]]
    fetch.side_effect = [(200, returned), (200, [])]

    assert _collect(engine, tmp_path) == 20

    assert fetch.call_count == 2
    engine.begin.assert_called_once()
    write_rows.assert_called_once()
    _, rows, batch_id = write_rows.call_args.args
    assert [row["code"] for row in rows] == TWO_CHUNKS[:20]
    assert isinstance(batch_id, uuid.UUID)
    assert batch_id.version == 4
    _assert_code_log(
        caplog, TWO_CHUNKS, returned, matched=20, expected={"form_digits": 20}, batch_id=batch_id
    )


def test_collect_stops_after_both_chunks_have_no_matches(
    mocked_collection: tuple[Mock, Mock, Mock], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine, fetch, write_rows = mocked_collection
    first: list[dict[str, object]] = [{}]
    last: list[dict[str, object]] = [{"dm": "bad"}, {"dm": "600000"}]
    fetch.side_effect = [(200, first), (200, last)]

    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match=r"^realtime_code_invalid$"
    ):
        _collect(engine, tmp_path)

    assert fetch.call_count == 2
    engine.begin.assert_not_called()
    write_rows.assert_not_called()
    _assert_code_log(
        caplog,
        TWO_CHUNKS,
        first + last,
        matched=0,
        expected={
            "dm_missing": 1,
            "dm_format": 1,
            "unmatched": 1,
            "form_digits": 1,
            "form_other": 2,
        },
        batch_id="-",
    )


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (200, {"error": "synthetic upstream error"}, "realtime_upstream_error"),
        (200, {"data": "synthetic non-list"}, "realtime_json_invalid"),
        (500, [], "realtime_http_500"),
    ],
)
def test_collect_stops_if_last_chunk_response_fails_validation(
    mocked_collection: tuple[Mock, Mock, Mock],
    tmp_path: Path,
    status: int,
    body: object,
    reason: str,
) -> None:
    engine, fetch, write_rows = mocked_collection
    first = [{"dm": code.split(".", 1)[0], "ts": TS} for code in TWO_CHUNKS[:20]]
    fetch.side_effect = [(200, first), (status, body)]

    with pytest.raises(realtime_collect.RealtimeCollectionStoppedError, match=rf"^{reason}$"):
        _collect(engine, tmp_path)

    assert fetch.call_count == 2
    engine.begin.assert_not_called()
    write_rows.assert_not_called()
