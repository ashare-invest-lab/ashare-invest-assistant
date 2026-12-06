"""No real files, accounts or data connections."""

import json
import sqlite3
import struct
import subprocess
import sys
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import tdx_day_reference as tool

A, B, C = (date(2026, 8, n) for n in (7, 10, 11))


def row(day, o=1001, h=1111, low=1000, c=1010, amount=1001.31256, vol=100):
    return struct.pack("<IIIIIfII", tool.number(day), o, h, low, c, amount, vol, 0)


@pytest.fixture
def roots(tmp_path, monkeypatch):
    monkeypatch.setattr(tool.minute_catalog, "PREFIXES", {"SH": {"999"}, "SZ": {"999"}})
    src = tmp_path / "vipdoc"
    for m in ("sh", "sz", "bj"):
        (src / m / "lday").mkdir(parents=True)
    out = tmp_path / "out"
    out.mkdir()
    return src, out


def test_immutable_repeated_sqlite_and_missing_days(roots):
    root, out = roots
    p = root / "sh/lday/sh999991.day"
    data = row(B) + row(A) * 2 + row(date(2026, 8, 6)) + row(date(2026, 8, 8))
    p.write_bytes(data)
    (root / "sz/lday/sz999992.day").write_bytes(row(A))
    (root / "sh/lday/sz999993.day").write_bytes(b"bad")
    (root / "bj/lday/bj999994.day").write_bytes(b"bad")
    args = root, out, A, C
    preview = tool.build(*args)
    assert not list(out.iterdir())
    assert preview["sessions"] == 3 and preview["day_counts"][str(C)] == {"SH": 0, "SZ": 0}
    assert preview["issues"] == {"closed_or_invalid_date": 1, "duplicate_identical": 1}
    assert preview["scan"] == {"skip_name_or_prefix": 1, "bj_names_unverified": 1}
    digest = preview["sha256"]
    assert tool.build(*args, digest)["written"]
    assert not tool.build(*args, digest)["written"]
    dest = out / tool.AREA / (digest + ".sqlite")
    assert tool.sha(dest.read_bytes()) == digest and p.read_bytes() == data
    with closing(sqlite3.connect(dest.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        data_row = conn.execute(
            "SELECT * FROM bars WHERE code=? ORDER BY trade_date", ("999991.SH",)
        ).fetchone()
        assert data_row[:7] == ("999991.SH", str(A), 1001, 1111, 1000, 1010, 100)
        raw = struct.pack("<f", 1001.31256)
        assert data_row[7] == format(Decimal(repr(struct.unpack("<f", raw)[0])), ".4f")
        assert data_row[8] == raw.hex()
        assert conn.execute(
            "SELECT sha256 FROM sources WHERE code=?", ("999991.SH",)
        ).fetchone() == (tool.sha(data),)
        meta = dict(conn.execute("SELECT * FROM meta"))
        assert meta["finality"] == "unknown" and meta["licence"] == "not_bound"
        assert json.loads(meta["quality"])["markets"]["SH"]["files_with_all_dates"] == 0
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM bars")
    p.write_bytes(data + row(C))
    with pytest.raises(tool.Refused, match="snapshot_mismatch"):
        tool.build(*args, digest)
    assert tool.sha(dest.read_bytes()) == digest


@pytest.mark.parametrize(
    ("data", "issue"),
    [
        (row(A) + b"x", "truncated_file"),
        (row(A) + row(A, c=1002), "conflicting_file"),
        (row(A, low=1110), "high_low_conflict"),
        (row(A, low=0), "zero_price"),
        (row(A, amount=float("inf")), "non_finite"),
        (row(A, amount=-1), "suspect_file"),
        (row(A, vol=1), "suspect_file"),
        (row(A, vol=0), "suspect_row"),
        (row(A, vol=0, amount=0), "no_positive_print"),
    ],
)
def test_reject_invalid_data(roots, data, issue):
    src, out = roots
    (src / "sh/lday/sh999991.day").write_bytes(data)
    view = tool.build(src, out, A, B)
    assert view["sha256"] is None and view["issues"][issue] == 1
    assert not list(out.iterdir())


def test_bad_row_below_file_ratio_still_refused():
    sessions, _ = tool.calendar(A, date(2026, 9, 10))
    dates = [date.fromisoformat(s) for s in sessions.values()]
    raw = row(dates[0], vol=1) + b"".join(row(d) for d in dates[1:])
    bars, issues = tool.decode("999991.SH", raw, sessions, min(sessions), max(sessions))
    assert issues["suspect_row"] == 1 and len(bars) == len(dates) - 1
    assert all(b[1] != str(dates[0]) for b in bars)


def test_changed_input_refuses_all_and_no_writes(roots, monkeypatch):
    src, out = roots
    f = src / "sh/lday/sh999991.day"
    f.write_bytes(row(A))
    original = tool.decode

    def modified(*args):
        f.write_bytes(row(B))
        return original(*args)

    monkeypatch.setattr(tool, "decode", modified)
    with pytest.raises(tool.Refused, match="file_changed"):
        tool.build(src, out, A, B)
    assert not list(out.iterdir())


def test_calendar_and_path_guards(roots):
    src, out = roots
    with pytest.raises(tool.Refused, match="overlap_roots"):
        tool.build(src, src, A, B)
    with pytest.raises(tool.Refused, match="calendar_range"):
        tool.build(src, out, A, date(2030, 1, 1))
    with pytest.raises(tool.Refused, match="unsafe_path"):
        tool.build(src / ".." / "vipdoc", out, A, B)


def test_independent_cli_processes_match_preview(roots):
    src, out = roots
    (src / "sz/lday/sz999993.day").write_bytes(row(A))
    # Only the fictional prefix is added. Use the actual CLI in each process.
    entry = (
        "import sys; sys.path.insert(0,sys.argv.pop(1));"
        "import tdx_day_reference as t;"
        "t.minute_catalog.PREFIXES['SZ'].add('999');raise SystemExit(t.main())"
    )
    cli = [
        sys.executable,
        "-c",
        entry,
        str(Path(tool.__file__).parent),
        "--vipdoc",
        str(src),
        "--data-root",
        str(out),
        "--start",
        str(A),
        "--through",
        str(B),
    ]
    digest = json.loads(subprocess.check_output(cli))["sha256"]
    result = json.loads(subprocess.check_output([*cli, "--apply", digest]))
    assert result["sha256"] == digest and result["written"]


def test_price_export_exact_payload_hash_and_repeat(roots):
    import gzip
    import tdx_reference_export as xp

    src, out = roots
    (src / "sh/lday/sh999991.day").write_bytes(row(C) + row(A))
    digest = tool.build(src, out, A, C)["sha256"]
    tool.build(src, out, A, C, digest)
    report = xp.export(out, digest)
    pack = (out / tool.AREA / (report["sha256"] + ".json.gz")).read_bytes()
    assert tool.sha(pack) == report["sha256"] and report["written"]
    assert not xp.export(out, digest)["written"]
    assert json.loads(gzip.decompress(pack)) == dict(
        schema="tdx-price-v1",
        source="tdx_local",
        usage="historical_reference_only",
        adjustment="raw",
        snapshot_sha256=digest,
        dates=[str(A), str(B), str(C)],
        symbols={"999991.SH": [[0, 1001, 1111, 1000, 1010], [2, 1001, 1111, 1000, 1010]]},
    )
    wrong = "0" * 64
    (out / tool.AREA / (wrong + ".sqlite")).write_bytes(tool.snapshot(src, A, C)[0])
    with pytest.raises(tool.Refused, match="snapshot_mismatch"):
        xp.export(out, wrong)


@pytest.mark.parametrize(
    "alter",
    [
        "CREATE VIEW alien AS SELECT 1",
        "UPDATE sources SET sha256=''",
        "DELETE FROM meta WHERE key='finality'",
        "UPDATE bars SET open_cents=1.1",
        "UPDATE bars SET close_cents=1",
        "UPDATE bars SET volume_shares=1",
        "UPDATE sources SET code='999991.BJ'",
        "UPDATE bars SET trade_date='2000-01-01'",
        "WITH RECURSIVE x(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM x WHERE i<125) "
        "INSERT INTO sessions SELECT i FROM x",
        "WITH RECURSIVE x(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM x WHERE i<7000) "
        "INSERT INTO sources SELECT i,'',0,'{}' FROM x",
    ],
)
def test_refuse_noncontract_price_export_even_with_matching_hash(roots, alter):
    import tdx_reference_export as xp

    src, out = roots
    (src / "sh/lday/sh999991.day").write_bytes(row(A))
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.deserialize(tool.snapshot(src, A, B)[0])
        conn.execute(alter)
        conn.commit()
        data = conn.serialize()
    digest = tool.sha(data)
    tool.publish(out / tool.AREA / (digest + ".sqlite"), data)
    with pytest.raises(tool.Refused):
        xp.export(out, digest)
    assert not list(out.rglob("*.gz"))
