"""Checked directory registration uses fictional bars only."""

import csv
import hashlib
from dataclasses import asdict, replace
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.cli.tb143_register_minutes import HF_CATALOG, additions, main, verified_batch
from app.ingest.minute_catalog import CatalogEntry
from app.marketdata.offline_minutes import MinuteReadError

TDX = "tdx-min/checked-v1/batches/2026-08-07_2026-08-10/minute_file_catalog.csv"


def sample(root, *, source="hf_1min", symbol="689998", days=(6,), prices=None, volume=None):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    zone = ZoneInfo("Asia/Shanghai")
    n = len(days)
    dates = [datetime(2026, 8, d, 9, 31, tzinfo=zone) for d in days]
    table = pa.table({
        "timestamp": pa.array(dates, type=pa.timestamp("us", tz="Asia/Shanghai")),
        "symbol": [symbol] * n, "exchange": ["SH"] * n, "is_bj": [False] * n,
        "open": [2.] * n, "high": [3.] * n, "low": [1.] * n,
        "close": prices or [2.] * n, "volume": volume or [0] * n, "turnover": [0.] * n,
    })
    buffer = pa.BufferOutputStream()
    pq.write_table(table, buffer)
    raw = buffer.getvalue().to_pybytes()
    digest = hashlib.sha256(raw).hexdigest()
    hf = source == "hf_1min"
    directory = "hf-1min" if hf else "tdx-min"
    path = f"{directory}/checked-v1/SH/{symbol}.{digest}.parquet"
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(raw)
    generator = ("hf-checked-v1:" if hf else "tdx-checked-v1:") + "a" * 64
    return CatalogEntry(source, symbol + ".SH", "1m", dates[0].date(), dates[-1].date(),
                        path, digest, n, "hf_1m" if hf else "vipdoc_1m", generator)


def manifest(root, path, entries):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=asdict(entries[0]))
        writer.writeheader()
        writer.writerows(asdict(e) for e in entries)
    return hashlib.sha256(target.read_bytes()).hexdigest()


def test_preview_digest_and_dangling_file(tmp_path, monkeypatch, capsys):
    e = sample(tmp_path)
    digest = manifest(tmp_path, HF_CATALOG, [e])
    args = ["--source", e.source, "--data-root", str(tmp_path),
            "--catalog", HF_CATALOG, "--catalog-sha256", digest]
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert main(args) == 0
    assert "PREVIEW candidates=1 database_checked=0" in capsys.readouterr().out
    assert main([*args[:-1], "0" * 64]) == 1
    batch = verified_batch(tmp_path, HF_CATALOG, digest, e.source)
    path = tmp_path / e.rel_path
    path.write_bytes(b"changed")
    with pytest.raises(MinuteReadError, match="file_changed"):
        batch.check_files()
    assert main(args) == 1
    path.unlink()
    assert main(args) == 1
    assert str(tmp_path) not in capsys.readouterr().err


@pytest.mark.parametrize("change", [
    {"prices": [2., 4.]}, {"volume": [2., 0.5]}, {"days": (6, 6)},
])
def test_checks_all_bars_including_outside_hf_splice(tmp_path, change):
    e = sample(tmp_path, **({"days": (6, 7)} | change))
    digest = manifest(tmp_path, HF_CATALOG, [e])
    with pytest.raises(MinuteReadError, match="bar_invalid|timestamp_invalid"):
        verified_batch(tmp_path, HF_CATALOG, digest, e.source)


def test_path_source_coverage_and_metadata(tmp_path):
    hf = sample(tmp_path, days=(6, 7))
    tdx = sample(tmp_path, source="tdx_local", days=(7,))
    assert additions([hf], [tdx, tdx]) == [tdx]
    with pytest.raises(MinuteReadError, match="key_conflict"):
        additions([hf], [replace(hf, row_count=17)])
    for entry, error in (
        (replace(hf, rel_path="../outside.parquet"), "catalog_invalid"),
        (replace(hf, date_to=date(2026, 8, 10)), "catalog_mismatch"),
        (replace(hf, kind="5m"), "identity_invalid"),
        (tdx, "catalog_source"),
    ):
        digest = manifest(tmp_path, HF_CATALOG, [entry])
        with pytest.raises(MinuteReadError, match=error):
            verified_batch(tmp_path, HF_CATALOG, digest, hf.source)


def test_replay_checks_other_registered_ranges_without_parquet():
    start = date(2026, 8, 6)
    old = CatalogEntry("hf_1min", "689998.SH", "1m", start, start,
                       "first", "a" * 64, 1, "hf_1m", "fixture")
    other = replace(old, rel_path="second")
    assert additions([old], [old]) == []
    with pytest.raises(MinuteReadError, match="segment_conflict"):
        additions([old, other], [old])


def test_parquet_symlink_rejected(tmp_path):
    entry = sample(tmp_path)
    digest = manifest(tmp_path, HF_CATALOG, [entry])
    path = tmp_path / entry.rel_path
    other = tmp_path / "elsewhere.parquet"
    path.rename(other)
    try:
        path.symlink_to(other)
    except OSError:
        pytest.skip("creating a local symlink requires host support")
    with pytest.raises(MinuteReadError, match="file_unsafe"):
        verified_batch(tmp_path, HF_CATALOG, digest, entry.source)


def test_catalog_admission_before_parquet(tmp_path, monkeypatch, capsys):
    """The lightweight CI image must validate real manifests even without Arrow."""
    import sys

    monkeypatch.setitem(sys.modules, "pyarrow", None)
    day = date(2026, 8, 7)
    raw = b"synthetic reader capability probe"
    sha = hashlib.sha256(raw).hexdigest()
    path = f"tdx-min/checked-v1/SH/689998.{sha}.parquet"
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_bytes(raw)
    item = CatalogEntry("tdx_local", "689998.SH", "1m", day, day, path, sha, 1,
                        "vipdoc_1m", "tdx-checked-v1:" + "a" * 64)
    for rows, catalog, source, reason in (
        ([item], TDX, "tdx_local", "reader_unavailable"),
        ([item], HF_CATALOG, "hf_1min", "catalog_source"),
        ([], TDX, "tdx_local", "catalog_source"),
        ([replace(item, kind="5m")], TDX, "tdx_local", "identity_invalid"),
        ([replace(item, date_to=date(2026, 8, 11))], TDX, "tdx_local", "catalog_dates"),
        ([replace(item, date_from=date(2026, 8, 6), date_to=date(2026, 8, 6))],
         TDX.replace("08-07", "08-06"), "tdx_local", "empty_segment"),
        ([replace(item, rel_path="../foreign.parquet")], TDX, "tdx_local", "catalog_invalid"),
    ):
        if rows:
            digest = manifest(tmp_path, catalog, rows)
        else:
            header = ",".join(asdict(item)) + "\n"
            (tmp_path / catalog).write_bytes(header.encode())
            digest = hashlib.sha256(header.encode()).hexdigest()
        args = ["--data-root", str(tmp_path), "--source", source, "--catalog", catalog,
                "--catalog-sha256", digest]
        assert main(args) == 1
        assert capsys.readouterr().err.strip() == f"REFUSED {reason}"

    for source, catalog in [("tdx_local", "../catalog.csv"), ("hf_1min", TDX)]:
        with pytest.raises(MinuteReadError, match="^catalog_path$"):
            verified_batch(tmp_path, catalog, sha, source)
    with pytest.raises(MinuteReadError, match="^file_unsafe$"):
        verified_batch(Path("relative"), HF_CATALOG, sha, "hf_1min")
