"""Export only raw OHLC from a pinned checked-v1 snapshot for offline browsing."""

from __future__ import annotations

import argparse
import gzip
import io
import json
import re
import sqlite3
import struct
from collections import Counter
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path

import tdx_day_reference as ref

MAX_DB = 200 << 20
MAX_JSON = 48 << 20
MAX_PACK = 24 << 20
DIGEST = re.compile(r"[0-9a-f]{64}")
LAYOUT = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
STATIC = dict(
    schema="tdx-day/checked-v1",
    source="tdx_local",
    usage="historical_reference_only",
    adjustment="raw",
    unit_evidence="format_and_consistency_only",
    finality="unknown",
    historical_availability="unknown",
    licence="not_bound",
)


def require(condition, reason):
    if not condition:
        raise ref.Refused(reason)


def encode(obj):
    return json.dumps(obj, separators=(",", ":"), allow_nan=False).encode("ascii")


def checked(conn, digest):
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript(ref.SCHEMA)
        require(conn.execute(LAYOUT).fetchall() == expected.execute(LAYOUT).fetchall(), "layout")
    require(conn.execute("PRAGMA quick_check").fetchall() == [("ok",)], "integrity")
    require(0 < conn.execute("SELECT count(*) FROM sources").fetchone()[0] <= 7000, "symbols")
    require(0 < conn.execute("SELECT count(*) FROM sessions").fetchone()[0] <= 125, "dates")
    meta = dict(conn.execute("SELECT key,value FROM meta"))
    quality = json.loads(meta.pop("quality"))
    require(
        set(quality) == {"start", "through", "sessions", "markets", "day_counts", "issues", "scan"}
        and isinstance(quality["scan"], dict)
        and all(type(n) is int and n >= 0 for n in quality["scan"].values()),
        "report",
    )
    days, calendar_hash = ref.calendar(
        date.fromisoformat(quality["start"]), date.fromisoformat(quality["through"])
    )
    expected_meta = dict(
        STATIC,
        calendar_sha256=calendar_hash,
        generator_sha256=ref.sha(Path(ref.__file__).read_bytes()),
        decoder_sha256=ref.sha(Path(ref.tdx_local.__file__).read_bytes()),
        prefix_sha256=ref.sha(Path(ref.minute_catalog.__file__).read_bytes()),
    )
    require(meta == expected_meta, "evidence")
    dates = [d for (d,) in conn.execute("SELECT trade_date FROM sessions ORDER BY trade_date")]
    require(dates == list(days.values()) and len(dates) == quality["sessions"], "calendar")
    index = {day: i for i, day in enumerate(dates)}
    totals, issues = {}, Counter()
    markets = {m: Counter() for m in ("SH", "SZ")}
    counts = {day: {"SH": 0, "SZ": 0} for day in dates}
    for code, source, n, errors in conn.execute("SELECT code,sha256,rows,issues FROM sources"):
        require(
            re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code)
            and code[:3] in ref.minute_catalog.PREFIXES[code[-2:]],
            "instrument",
        )
        require(DIGEST.fullmatch(source) and int(source, 16) > 0, "origin")
        require(type(n) is int and 0 <= n <= len(dates), "row_count")
        errors = json.loads(errors)
        require(
            isinstance(errors, dict) and all(type(v) is int and v >= 0 for v in errors.values()),
            "issues",
        )
        require(
            not n or not {"truncated_file", "suspect_file", "conflicting_file"} & errors.keys(),
            "rejected_source",
        )
        issues.update(errors)
        markets[code[-2:]].update(
            files=1, with_rows=int(n > 0), rows=n, files_with_all_dates=int(n == len(dates))
        )
        totals[code] = n
    require(markets == quality["markets"] and dict(issues) == quality["issues"], "quality")
    symbols = {}
    for code, d, o, h, lo, c, v, amount, bits in conn.execute(
        "SELECT code,trade_date,open_cents,high_cents,low_cents,close_cents,"
        "volume_shares,amount_yuan,amount_f32_le FROM bars ORDER BY code,trade_date"
    ):
        require(totals.get(code, 0) > 0 and d in index, "unbacked_row")
        require(
            all(type(x) is int and 0 < x <= 0xFFFFFFFF for x in (o, h, lo, c, v))
            and lo <= min(o, c) <= max(o, c) <= h,
            "values",
        )
        require(
            re.fullmatch(r"[0-9a-f]{8}", bits) and re.fullmatch(r"[0-9]{1,16}\.[0-9]{4}", amount),
            "amount",
        )
        raw = struct.unpack("<f", bytes.fromhex(bits))[0]
        require(
            format(Decimal(repr(raw)), ".4f") == amount
            and 99 * lo * v <= int(amount.replace(".", "")) <= 101 * h * v,
            "units",
        )
        series = symbols.setdefault(code, [])
        require(not series or series[-1][0] < index[d], "duplicate")
        series.append([index[d], o, h, lo, c])
        totals[code] -= 1
        counts[d][code[-2:]] += 1
    require(symbols and not any(totals.values()) and counts == quality["day_counts"], "coverage")
    return dict(
        schema="tdx-price-v1",
        source="tdx_local",
        usage="historical_reference_only",
        adjustment="raw",
        snapshot_sha256=digest,
        dates=dates,
        symbols=symbols,
    )


def export(root: Path, digest: str):
    require(DIGEST.fullmatch(digest), "digest")
    base = ref.plain(root / ref.AREA)
    path = ref.plain(base / (digest + ".sqlite"))
    require(path.is_file() and path.stat().st_size <= MAX_DB, "snapshot_size")
    with path.open("rb") as f:
        data = f.read(MAX_DB + 1)
    require(len(data) <= MAX_DB and ref.sha(data) == digest, "snapshot_mismatch")
    # Hash and deserialize the same bytes, without attaching any database.
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.deserialize(data)
        conn.execute("PRAGMA query_only=ON")
        document = checked(conn, digest)
    payload = encode(document)
    require(len(payload) <= MAX_JSON, "json_size")
    compressed = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=compressed, mtime=0, compresslevel=9) as stream:
        stream.write(payload)
    pack = compressed.getvalue()
    require(len(pack) <= MAX_PACK, "pack_size")
    key = ref.sha(pack)
    written = ref.publish(base / (key + ".json.gz"), pack)
    return dict(
        snapshot_sha256=digest,
        sha256=key,
        bytes=len(pack),
        json_bytes=len(payload),
        symbols=len(document["symbols"]),
        dates=len(document["dates"]),
        written=written,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    opts = parser.parse_args()
    try:
        result = export(opts.data_root, opts.sha256)
    except (ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, OSError, ArithmeticError):
        print('{"refused":"invalid_snapshot_or_output"}')
        return 2
    print(ref.json_text(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
