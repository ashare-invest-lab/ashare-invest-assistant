"""A frozen, synthetic daily archive. No live market files or vendor calls."""

import struct
from datetime import date

import pytest
import register_tdx_day as load
import tdx_day_reference as ref


def test_one_day_origin_amount_and_price_only_rejection(tmp_path, monkeypatch):
    monkeypatch.setattr(ref.minute_catalog, "PREFIXES", {"SH": {"999"}, "SZ": {"999"}})
    raw = tmp_path / "raw"
    out = tmp_path / "out"
    out.mkdir()
    day = date(2026, 8, 7)
    for market in ("sh", "sz", "bj"):
        (raw / market / "lday").mkdir(parents=True)
    bar = struct.pack("<IIIIIfII", 20260807, 500, 520, 490, 510, 500.0, 100, 0)
    (raw / "sh/lday/sh999991.day").write_bytes(bar)
    (raw / "sz/lday/sz999992.day").write_bytes(bar)
    digest = ref.build(raw, out, day, day)["sha256"]
    ref.build(raw, out, day, day, digest)
    prices = load.source(out, digest, day)
    assert len(prices) == 2
    assert all(
        x.volume == 100
        and x.amount == 500
        and x.pre_close is None
        and x.is_suspended is None
        for x in prices.values()
    )
    with pytest.raises(ref.Refused, match="trading_day_not_in_snapshot"):
        load.source(out, digest, date(2026, 8, 10))
    # Even with the correct hash, a price-only browser document cannot supply units.
    raw_price = b'{"schema":"tdx-price-v1","dates":[],"symbols":{}}'
    price_hash = ref.sha(raw_price)
    (out / ref.AREA / (price_hash + ".sqlite")).write_bytes(raw_price)
    with pytest.raises(load.sqlite3.DatabaseError):
        load.source(out, price_hash, day)


def test_multiday_source_preserves_each_dates_prices_and_members(tmp_path, monkeypatch):
    monkeypatch.setattr(ref.minute_catalog, "PREFIXES", {"SH": {"999"}, "SZ": {"999"}})
    raw, out = tmp_path / "raw", tmp_path / "out"
    out.mkdir()
    for exchange in ("sh", "sz"):
        (raw / exchange / "lday").mkdir(parents=True)
    friday, monday = date(2026, 8, 7), date(2026, 8, 10)
    first = struct.pack("<IIIIIfII", 20260807, 500, 500, 500, 500, 500.0, 100, 0)
    second = struct.pack("<IIIIIfII", 20260810, 600, 600, 600, 600, 1200.0, 200, 0)
    (raw / "sh/lday/sh999991.day").write_bytes(first + second)
    (raw / "sh/lday/sh999992.day").write_bytes(second)
    digest = ref.build(raw, out, friday, monday)["sha256"]
    ref.build(raw, out, friday, monday, digest)
    before, after = (load.source(out, digest, d) for d in (friday, monday))
    assert set(before) == {"999991.SH"}
    assert set(after) == {"999991.SH", "999992.SH"}
    assert before["999991.SH"].close == 5 and before["999991.SH"].volume == 100
    assert all(b.close == 6 and b.volume == 200 and b.amount == 1200 for b in after.values())
    with pytest.raises(ref.Refused, match="trading_day_not_in_snapshot"):
        load.source(out, digest, date(2026, 8, 8))
