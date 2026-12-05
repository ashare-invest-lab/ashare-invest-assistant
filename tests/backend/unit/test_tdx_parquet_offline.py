"""Synthetic .lc1 bytes to Parquet; no real TDX files, database or network."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import socket
import struct
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from app.cli import tdx_parquet as converter
from app.cli.__main__ import COMMANDS
from app.ingest.tdx_local import BEIJING, encode_lc_date

DAY = dt.date(2026, 8, 7)
NOW = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.UTC)
SYMBOL = "689991"
CODE = f"{SYMBOL}.SH"
LAYOUT = struct.Struct("<HHfffffII")


@pytest.fixture(autouse=True)
def deny_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def deny(*_args: object, **_kwargs: object) -> None:
        pytest.fail("offline Parquet conversion must never open a socket")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)


def record(
    day: dt.date = DAY,
    minute: int = 571,
    **changes: Any,
) -> bytes:
    values: dict[str, Any] = {
        "date": encode_lc_date(day),
        "minute": minute,
        "open": 10.0,
        "high": 11.0,
        "low": 9.0,
        "close": 10.5,
        "amount": 1000.12345,
        "volume": 100,
        "reserved": 0,
    }
    values.update(changes)
    return LAYOUT.pack(*values.values())


def make_root(tmp_path: Path) -> Path:
    root = tmp_path / "vipdoc"
    for exchange in ("sh", "sz"):
        (root / exchange / "minline").mkdir(parents=True)
    return root


def write_lc(root: Path, exchange: str, symbol: str, content: bytes) -> Path:
    path = root / exchange / "minline" / f"{exchange}{symbol}.lc1"
    path.write_bytes(content)
    return path


def run(
    root: Path,
    tmp_path: Path,
    *,
    apply: bool = True,
    name: str = "output",
    registered_at: dt.datetime = NOW,
    start: dt.date | None = None,
    until: dt.date | None = None,
) -> converter.ConvertReport:
    return converter.convert(
        root,
        tmp_path / name,
        tmp_path / f"{name}.csv",
        apply=apply,
        registered_at=registered_at,
        start=start,
        until=until,
    )


def test_apply_writes_contract_schema_values_and_complete_catalog(
    tmp_path: Path,
) -> None:
    root = make_root(tmp_path)
    second_day = DAY + dt.timedelta(days=1)
    source = record() + record(second_day, 572, amount=2000.23456, volume=200)
    write_lc(root, "sh", SYMBOL, source)

    report = run(root, tmp_path)

    assert (report.mode, report.status) == ("apply", "ok")
    assert report.counts["files_written"] == 1
    assert report.counts["rows_written"] == 2
    output = tmp_path / "output" / f"tdx-local/1m/SH/{SYMBOL}.parquet"
    content = output.read_bytes()
    table = pq.read_table(output)
    assert table.schema == converter.SCHEMA
    assert table.schema.metadata == {b"source": b"tdx_local"}
    assert table.schema.field("timestamp").type == pa.timestamp(
        "us", tz="Asia/Shanghai"
    )
    assert table.column_names == [
        "symbol",
        "exchange",
        "timestamp",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "turnover",
        "is_bj",
    ]
    rows = table.to_pylist()
    assert [row["symbol"] for row in rows] == [SYMBOL, SYMBOL]
    assert {row["exchange"] for row in rows} == {"SH"}
    assert rows[0]["timestamp"] == dt.datetime(2026, 8, 7, 9, 31, tzinfo=BEIJING)
    assert rows[1]["timestamp"] == dt.datetime(2026, 8, 8, 9, 32, tzinfo=BEIJING)
    assert rows[0]["open"] == 10.0
    assert rows[0]["high"] == 11.0
    assert rows[0]["low"] == 9.0
    assert rows[0]["close"] == 10.5
    assert rows[0]["volume"] == 100.0
    assert rows[0]["turnover"] == LAYOUT.unpack(source[:32])[6]
    assert rows[1]["turnover"] == LAYOUT.unpack(source[32:])[6]
    assert [row["is_bj"] for row in rows] == [False, False]
    file_metadata = pq.ParquetFile(output).metadata.metadata
    assert file_metadata[b"source"] == b"tdx_local"
    assert b"mairui" not in content

    expected = converter.CatalogRow(
        source="tdx_local",
        code=CODE,
        kind="1m",
        date_from="2026-08-07",
        date_to="2026-08-08",
        rel_path=f"tdx-local/1m/SH/{SYMBOL}.parquet",
        sha256=hashlib.sha256(content).hexdigest(),
        row_count=2,
        splice_segment="vipdoc_1m",
        generator="app.cli.tdx_parquet:v1",
        registered_at="2026-12-01T12:00:00.000000+00:00",
    )
    assert report.catalog == [expected]
    with (tmp_path / "output.csv").open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == list(converter.CATALOG_COLUMNS)
        assert list(reader) == [
            {key: str(value) for key, value in asdict(expected).items()}
        ]


def test_main_defaults_to_dry_run_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_root(tmp_path)
    write_lc(root, "sh", SYMBOL, record())
    out = tmp_path / "not-created"
    catalog = tmp_path / "not-created.csv"

    exit_code = converter.main(
        ["--root", str(root), "--out", str(out), "--catalog", str(catalog)]
    )

    assert exit_code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["source"] == "tdx_local"
    assert summary["mode"] == "dry-run"
    assert summary["counts"]["files_planned"] == 1
    assert not out.exists()
    assert not catalog.exists()
    assert "intraday-bars-convert-tdx" in COMMANDS


def test_unit_suspect_file_is_rejected_while_other_file_is_written(
    tmp_path: Path,
) -> None:
    root = make_root(tmp_path)
    write_lc(root, "sh", SYMBOL, record(amount=100000.0))
    write_lc(root, "sz", "302991", record())

    report = run(root, tmp_path)

    assert report.status == "partial"
    assert report.counts["file_rejected:unit_suspect"] == 1
    assert report.counts["files_written"] == 1
    assert [row.code for row in report.catalog] == ["302991.SZ"]
    assert not (tmp_path / "output" / f"tdx-local/1m/SH/{SYMBOL}.parquet").exists()
    assert (tmp_path / "output" / "tdx-local/1m/SZ/302991.parquet").is_file()


def test_nan_and_inf_reject_only_their_records(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    write_lc(
        root,
        "sh",
        SYMBOL,
        record()
        + record(minute=572, amount=float("nan"))
        + record(minute=573, high=float("inf")),
    )

    report = run(root, tmp_path)

    assert report.status == "ok"
    assert report.counts["record_rejected:non_finite"] == 2
    assert report.counts["rows_written"] == 1
    table = pq.read_table(tmp_path / "output" / report.catalog[0].rel_path)
    assert table.num_rows == 1
    assert table.column("timestamp")[0].as_py().minute == 31


def test_invalid_minute_and_duplicate_timestamp_reject_their_files(
    tmp_path: Path,
) -> None:
    for name, content, reason in (
        ("invalid", record() + record(minute=0), "invalid_minute"),
        ("duplicate", record() + record(), "duplicate_timestamp"),
    ):
        case = tmp_path / name
        root = make_root(case)
        write_lc(root, "sh", SYMBOL, content)
        report = run(root, case)
        assert report.status == "partial"
        assert report.counts[f"file_rejected:{reason}"] == 1
        assert report.catalog == []
        assert not (case / "output").exists() or not list(
            (case / "output").rglob("*.parquet")
        )


def test_bj_is_not_read_and_non_whitelisted_prefix_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_root(tmp_path)
    write_lc(root, "sh", "999991", b"not a selected file")
    write_lc(root, "sz", "302991", record())
    bj = root / "bj" / "minline" / "bj689991.lc1"
    bj.parent.mkdir(parents=True)
    bj.write_bytes(record())
    original = Path.read_bytes

    def checked_read(path: Path) -> bytes:
        assert "bj" not in path.parts
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", checked_read)
    report = run(root, tmp_path)

    assert report.status == "ok"
    assert report.counts["skipped:prefix"] == 1
    assert report.counts["files_written"] == 1
    assert [row.code for row in report.catalog] == ["302991.SZ"]


def test_repeated_apply_is_byte_deterministic_and_sources_stay_local(
    tmp_path: Path,
) -> None:
    root = make_root(tmp_path)
    write_lc(root, "sh", SYMBOL, record() + record(minute=572))

    first = run(root, tmp_path, name="first")
    second = run(root, tmp_path, name="second")

    first_bytes = (tmp_path / "first" / first.catalog[0].rel_path).read_bytes()
    second_bytes = (tmp_path / "second" / second.catalog[0].rel_path).read_bytes()
    assert first_bytes == second_bytes
    assert first.catalog == second.catalog
    assert (tmp_path / "first.csv").read_bytes() == (
        tmp_path / "second.csv"
    ).read_bytes()
    assert first.catalog[0].sha256 == hashlib.sha256(first_bytes).hexdigest()
    assert b"mairui" not in (tmp_path / "first.csv").read_bytes()
    assert pq.read_schema(tmp_path / "first" / first.catalog[0].rel_path).metadata == {
        b"source": b"tdx_local"
    }


def test_rerun_same_input_skips_identical_parquet_and_catalog(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    write_lc(root, "sh", SYMBOL, record())
    first = run(root, tmp_path)
    parquet = tmp_path / "output" / first.catalog[0].rel_path
    catalog = tmp_path / "output.csv"
    before = (parquet.read_bytes(), catalog.read_bytes())
    mtimes = (parquet.stat().st_mtime_ns, catalog.stat().st_mtime_ns)

    second = run(root, tmp_path)

    assert second.status == "ok"
    assert second.counts["conflict"] == 0
    assert second.counts["files_unchanged"] == 1
    assert second.counts["catalog_unchanged"] == 1
    assert second.counts["files_written"] == 0
    assert (parquet.read_bytes(), catalog.read_bytes()) == before
    assert (parquet.stat().st_mtime_ns, catalog.stat().st_mtime_ns) == mtimes


def test_changed_source_reports_conflict_and_preserves_delivered_files(
    tmp_path: Path,
) -> None:
    root = make_root(tmp_path)
    source = root / "sh" / "minline" / f"sh{SYMBOL}.lc1"
    write_lc(root, "sh", SYMBOL, record())
    first = run(root, tmp_path)
    parquet = tmp_path / "output" / first.catalog[0].rel_path
    catalog = tmp_path / "output.csv"
    before = (parquet.read_bytes(), catalog.read_bytes())

    source.write_bytes(record() + record(minute=572))
    second = run(root, tmp_path)

    assert second.status == "partial"
    assert second.counts["conflict"] == 1
    assert second.counts["conflict:parquet"] == 1
    assert second.counts["conflict:catalog"] == 0
    assert second.counts["catalog_unchanged"] == 1
    assert second.counts["files_written"] == 0
    assert second.catalog == []
    assert (parquet.read_bytes(), catalog.read_bytes()) == before
    assert pq.read_table(parquet).num_rows == 1


def test_same_input_with_different_registered_at_keeps_catalog_unchanged(
    tmp_path: Path,
) -> None:
    root = make_root(tmp_path)
    write_lc(root, "sh", SYMBOL, record())
    first = run(root, tmp_path)
    parquet = tmp_path / "output" / first.catalog[0].rel_path
    catalog = tmp_path / "output.csv"
    before = (parquet.read_bytes(), catalog.read_bytes())

    second = run(root, tmp_path, registered_at=NOW + dt.timedelta(hours=1))

    assert second.status == "ok"
    assert second.counts["conflict"] == 0
    assert second.counts["files_unchanged"] == 1
    assert second.counts["catalog_unchanged"] == 1
    assert (parquet.read_bytes(), catalog.read_bytes()) == before


def test_new_file_with_different_registered_at_appends_without_rewriting_old_rows(
    tmp_path: Path,
) -> None:
    root = make_root(tmp_path)
    write_lc(root, "sh", SYMBOL, record())
    first = run(root, tmp_path)
    catalog = tmp_path / "output.csv"
    old_bytes = catalog.read_bytes()
    old_parquet = tmp_path / "output" / first.catalog[0].rel_path
    old_parquet_bytes = old_parquet.read_bytes()
    write_lc(root, "sz", "302991", record())

    second = run(root, tmp_path, registered_at=NOW + dt.timedelta(hours=1))

    assert second.status == "ok"
    assert second.counts["conflict"] == 0
    assert second.counts["files_written"] == 1
    assert second.counts["files_unchanged"] == 1
    assert second.counts["catalog_written"] == 1
    assert old_parquet.read_bytes() == old_parquet_bytes
    new_bytes = catalog.read_bytes()
    assert new_bytes.startswith(old_bytes)
    assert new_bytes.count(b"\n") == old_bytes.count(b"\n") + 1
    with catalog.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2
    assert rows[0]["registered_at"] == "2026-12-01T12:00:00.000000+00:00"
    assert rows[1]["registered_at"] == "2026-12-01T13:00:00.000000+00:00"


def test_changed_source_with_different_registered_at_keeps_catalog_unchanged(
    tmp_path: Path,
) -> None:
    root = make_root(tmp_path)
    source = root / "sh" / "minline" / f"sh{SYMBOL}.lc1"
    write_lc(root, "sh", SYMBOL, record())
    first = run(root, tmp_path)
    parquet = tmp_path / "output" / first.catalog[0].rel_path
    catalog = tmp_path / "output.csv"
    before = (parquet.read_bytes(), catalog.read_bytes())

    source.write_bytes(record() + record(minute=572))
    second = run(root, tmp_path, registered_at=NOW + dt.timedelta(hours=1))

    assert second.status == "partial"
    assert second.counts["conflict"] == 1
    assert second.counts["conflict:parquet"] == 1
    assert second.counts["conflict:catalog"] == 0
    assert second.counts["catalog_unchanged"] == 1
    assert (parquet.read_bytes(), catalog.read_bytes()) == before


def test_closed_date_window_excludes_outer_days_and_sets_actual_catalog_dates(
    tmp_path: Path,
) -> None:
    root = make_root(tmp_path)
    inside = [DAY, DAY + dt.timedelta(days=1)]
    source = record(DAY - dt.timedelta(days=1))
    source += b"".join(record(day, minute) for day in inside for minute in (571, 572))
    source += record(DAY + dt.timedelta(days=2))
    write_lc(root, "sh", SYMBOL, source)

    report = run(root, tmp_path, start=inside[0], until=inside[1])

    assert report.status == "ok"
    assert report.counts["rows_written"] == 4
    assert report.catalog[0].date_from == inside[0].isoformat()
    assert report.catalog[0].date_to == inside[1].isoformat()
    table = pq.read_table(tmp_path / "output" / report.catalog[0].rel_path)
    dates = [row["timestamp"].date() for row in table.to_pylist()]
    assert dates.count(inside[0]) == 2
    assert dates.count(inside[1]) == 2
    assert set(dates) == set(inside)
