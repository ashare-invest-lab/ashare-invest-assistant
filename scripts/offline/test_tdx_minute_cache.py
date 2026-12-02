"""Synthetic reference tests. Run with PYTHONPATH=src/backend."""

import csv
import struct
from collections import Counter
from datetime import date, time
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import tdx_minute_cache as tool

A, B, C = (date(2026, 8, n) for n in (7, 10, 11))
FULL = list(range(571, 691)) + list(range(781, 901))


def lc(day, minutes, price=4.125, volume=100, amount=412.503):
    packed = (day.year - 2004) * 2048 + day.month * 100 + day.day
    return b"".join(
        struct.pack("<HHfffffII", packed, m, price, price, price, price, amount, volume, 0)
        for m in minutes
    )


@pytest.fixture
def roots(tmp_path, monkeypatch):
    monkeypatch.setattr(tool, "PREFIXES", {"SH": {"999"}, "SZ": {"999"}})
    source, extra, out = [tmp_path / i for i in ("main", "extra", "output")]
    out.mkdir()
    for root in (source, extra):
        for ex in ("sh", "sz", "bj"):
            (root / ex / "minline").mkdir(parents=True)
    return source, extra, out


def put(root, data, name="sh999991.lc1", ex="sh"):
    p = root / ex / "minline" / name
    p.write_bytes(data)
    return p


def test_two_packages_dry_apply_increment_and_real_values(roots):
    source, extra, out = roots
    anomaly = [780 if m == 690 else m for m in FULL]
    p = put(source, lc(date(2026, 8, 6), [571]) + lc(A, anomaly) + lc(B, [571, 780, 781]))
    original = p.read_bytes()
    put(extra, lc(A, FULL))
    args = [source, extra], out, A, B
    preview = tool.build(*args)
    assert preview["accepted"] == 1
    counters = preview["counts"]
    assert counters["rows"] == 242 and counters["partial_days"] == 1
    assert counters["absent_minutes_in_observed_days"] == 238
    assert counters["same_days"] == counters["repaired_1300"] == counters["dropped_1300"] == 1
    assert counters["outside_range_rows"] == 1 and not list(out.iterdir())
    planned = preview["plan_sha256"]
    assert tool.build(*args, planned)["written"] == 1
    assert tool.build(*args, planned)["written"] == 0
    assert p.read_bytes() == original
    catalog = next(out.rglob("minute_file_catalog.csv"))
    assert tool.sha(catalog.read_bytes()) == preview["catalog_sha256"]
    (entry,) = csv.DictReader(catalog.read_text().splitlines())
    file = out / entry["rel_path"]
    assert tool.sha(file.read_bytes()) == entry["sha256"]
    table = pq.read_table(file)
    assert table["timestamp"].type == pa.timestamp("us", "Asia/Shanghai")
    assert table["volume"].type == pa.float64()
    assert table.num_rows == int(entry["row_count"]) == 242
    rows = table.to_pylist()
    assert rows[119]["timestamp"].time() == time(11, 30)
    assert rows[0]["open"] == 4.13 and rows[0]["volume"] == 100
    assert not rows[0]["is_bj"] and rows[0]["exchange"] == "SH"
    assert rows[0]["turnover"] == struct.unpack("<f", struct.pack("<f", 412.503))[0]
    p.write_bytes(original + lc(C, [571]))
    with pytest.raises(tool.Refused, match="plan_mismatch"):
        tool.build(*args, planned)
    with pytest.raises(tool.Refused, match="existing_segment_conflict"):
        tool.build([source], out, A, C)
    plan = tool.build([source], out, C, C)
    assert tool.build([source], out, C, C, plan["plan_sha256"])["written"] == 1
    assert tool.sha(file.read_bytes()) == entry["sha256"]


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (lc(A, [571, 571]), "duplicate_label"),
        (lc(A, [690, 780]), "coexisting_1300"),
        (lc(A, [570]), "off_session"),
        (lc(A, [901]), "off_session"),
        (lc(A, FULL[4::5]), "ambiguous_five_minute_grid"),
        (lc(date(2026, 8, 8), [571]), "closed_day"),
        (b"x", "truncated"),
        (lc(A, [571], volume=1), "unit_suspect"),
        (b"\0\0" + lc(A, [571])[2:], "bad_date"),
    ],
)
def test_file_integrity(raw, reason):
    with pytest.raises(tool.Refused, match=reason):
        tool.decode(raw, {A, B}, Counter())


def test_nonfinite_invalid_prices_and_genuine_zero(roots):
    source, _, out = roots
    put(
        source,
        lc(A, [571], amount=float("nan"))
        + lc(A, [572], price=0)
        + lc(A, [574], volume=0, amount=0),
    )
    c = tool.build([source], out, A, B)["counts"]
    assert c["rejected_rows"] == 2 and c["rows"] == 1
    assert c["unobserved_days"] == 1 and c["partial_days"] == 1


def test_mixed_and_uncertain_days_never_spliced(roots):
    src, extra, out = roots
    put(src, lc(A, [571]))
    put(extra, lc(A, [572]))
    put(src, b"invalid", "sz999992.lc1")  # wrong market directory
    put(src, b"invalid", "sh999993.lc5")
    put(src, b"invalid", "bj999994.lc1", "bj")
    put(src, lc(A, [571]), "sz999995.lc1", "sz")
    preview = tool.build([src, extra], out, A, B)
    assert preview["accepted"] == preview["rejected"] == 1
    c = preview["counts"]
    assert c["reject_day_conflict"] == c["bj_names_only"] == c["skip_invalid_name"] == 1
    assert c["SZ"] == 1 and "SH" not in c


def test_refuse_changed_targets_and_source_as_output(roots):
    src, _, out = roots
    put(src, lc(A, [571]))
    with pytest.raises(tool.Refused, match="overlap_source_output"):
        tool.build([src], src, A, B)
    assert tool.build([src], out, A, B)["plan_sha256"] is None
    plan = tool.build([src], out, A, A)["plan_sha256"]
    tool.build([src], out, A, A, plan)
    file = next(out.rglob("*.parquet"))
    file.write_bytes(b"broken")
    with pytest.raises(tool.Refused, match="existing_content_changed"):
        tool.build([src], out, A, A, plan)
    assert file.read_bytes() == b"broken"
    with pytest.raises(tool.Refused, match="unsafe_path"):
        tool.plain(Path(".."))
