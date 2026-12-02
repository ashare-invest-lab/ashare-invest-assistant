"""Local, approval-bound five-minute prices. Does not restore rejected minute files."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import struct
import sys
import tempfile
import zlib
from collections import defaultdict
from pathlib import Path
from typing import NamedTuple

import numpy as np

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "backend"))
from app.marketdata import offline_minutes as reader  # noqa: E402

CALENDAR = Path(__file__).resolve().parents[2] / "config/trading_calendar.json"
BEGIN, END = "2026-08-07", "2026-12-02"
BATCH = Path("tdx-min/checked-v1/batches") / (BEGIN + "_" + END)
MAX = 32 << 20
MAGIC = b"TDX5-price-v1\n"
OK = {"price_match_no_local_outliers", "price_match_flow_outlier"}
GRID = np.array(reader._LABELS)
LC = np.dtype(
    [("d", "<u2"), ("t", "<u2"), ("p", "<f4", 4), ("a", "<f4"), ("v", "<u4"), ("r", "<u4")]
)
DAY = np.dtype([("d", "<u4"), ("p", "<u4", 4), ("a", "<f4"), ("v", "<u4"), ("r", "<u4")])
CELL = np.dtype([("code", "S9"), ("date", "<u4"), ("p", "<u4", (48, 4))])


class Price(NamedTuple):
    timestamp: dt.datetime
    open: float
    high: float
    low: float
    close: float


class Reference(NamedTuple):
    code: str
    trade_date: dt.date
    bars: tuple[Price, ...]
    state: str = "price_reference_5m"
    source: str = "tdx_5m_reference"
    missing: tuple = ()


def require(ok):
    if not ok:
        raise reader.MinuteReadError("reference_invalid")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def safe(path):
    require(path.is_absolute() and not path.as_posix().startswith("//") and path.resolve() == path)
    return path


def read(path):
    safe(path)
    require(path.is_file() and path.stat().st_size <= MAX)
    with path.open("rb") as f:
        data = f.read(MAX + 1)
    require(len(data) <= MAX)
    return data


def stock(c):
    require(re.fullmatch(r"[0-9]{6}\.(SH|SZ)", c) and c[:3] in reader.PREFIXES[c[-2:]])


def sessions(raw):
    dates = [d for d in json.loads(raw)["open_days"] if BEGIN <= d <= END]
    require(dates == sorted(set(dates)) and dates[0] == BEGIN and dates[-1] == END)
    return {int(s.replace("-", "")): dt.date.fromisoformat(s) for s in dates}


def valid_price(x):
    o, h, low, c = x.reshape(-1, 4).T
    require(((low > 0) & (low <= o) & (low <= c) & (h >= o) & (h >= c)).all())


def records(buf, spec):
    x = np.frombuffer(buf, dtype=spec)
    require(len(x) > 0 and np.all(x["d"][1:] >= x["d"][:-1]))
    starts = np.r_[0, np.flatnonzero(x["d"][1:] != x["d"][:-1]) + 1]
    return {int(x[a]["d"]): x[a:b] for a, b in zip(starts, [*starts[1:], len(x)], strict=True)}


def cents(x, step):
    ticks = x["t"]
    if step == 1 and 690 not in ticks:
        ticks = np.where(ticks == 780, 690, ticks)
    require(np.array_equal(ticks, GRID[step - 1 :: step]))
    raw = x["p"]
    p = np.floor(raw.astype("float64") * 100 + 0.5)
    require(
        np.isfinite(p).all()
        and p.max() <= 0xFFFFFFFF
        and np.array_equal((p / 100).astype("float32"), raw)
    )
    valid_price(p)
    v, a = x["v"], x["a"]
    require(np.isfinite(a).all() and (a >= 0).all() and np.array_equal(v > 0, a > 0) and v.any())
    return p.astype("<u4")


def combine(x, n):
    g = x.reshape(-1, n, 4)
    return np.column_stack((g[:, 0, 0], g[:, :, 1].max(1), g[:, :, 2].min(1), g[:, -1, 3]))


def prices(one, five, day):
    require(len(day) == 1)
    a, b = cents(one, 1), cents(five, 5)
    require(np.array_equal(combine(a, 5), b) and np.array_equal(combine(b, 48), day["p"]))
    r = day[0]
    vol, amt = int(r["v"]), float(r["a"])
    require(
        vol > 0
        and 0 < amt < 1e16
        and int(r["p"][2]) * vol * 0.0099 <= amt <= int(r["p"][1]) * vol * 0.0101
    )
    return b  # Raw 5m OHLC only. No derived 1m prices or flow fields.


def rows(b):
    return list(csv.DictReader(io.StringIO(b.decode("utf-8-sig"))))


def unique(items):
    d = {}
    for key, value in items:
        require(key not in d)
        d[key] = value
    return d


def inputs(data, review):
    batch = data / BATCH
    return [
        read(f)
        for f in (
            review / "full-states.csv",
            review / "full-receipts.csv",
            batch / "rejected.csv",
            batch / "minute_file_catalog.csv",
            CALENDAR,
        )
    ]


def proof_of(raw):
    return sha(b"".join(hashlib.sha256(b).digest() for b in raw))


def build(vipdoc, data, review, proof):
    chunks = inputs(data, review)
    require(proof_of(chunks) == proof)
    states, receipts, rejected, catalog, calendar = chunks
    denied = unique((r["code"], r["issue"]) for r in rows(rejected))
    pins = unique((r["code"], r) for r in rows(receipts) if r["kind"] == "denied")
    registered = {r["code"] for r in rows(catalog)}
    dates = sessions(calendar)
    todo = defaultdict(list)
    for (code, day), status in unique(
        ((r["code"], r["day"]), r["status"]) for r in rows(states)
    ).items():
        require(status in OK | {"unverified", "price_conflict"})
        if status not in OK:
            continue
        stock(code)
        d = int(day.replace("-", ""))
        require(
            str(dates[d]) == day
            and code not in registered
            and code in pins
            and denied[code] == "unit_suspect"
        )
        todo[code].append(d)
    require(0 < len(todo) <= 448)
    body = bytearray()
    for c, days in sorted(todo.items()):
        ex = c[-2:].lower()

        def original(kind, sub, spec, ex=ex, c=c):
            rel = f"{ex}/{sub}/{ex}{c[:6]}.{kind}"
            return records(
                reader._verified_bytes(vipdoc, rel, pins[c][kind + "_sha256"], MAX), spec
            )

        one, five = original("lc1", "minline", LC), original("lc5", "fzline", LC)
        daily = original("day", "lday", DAY)
        for d in sorted(days):
            at = dates[d]
            packed = (at.year - 2004) * 2048 + at.month * 100 + at.day
            checked = prices(one[packed], five[packed], daily[d])
            body.extend(struct.pack("<9sI", c.encode("ascii"), d) + checked.tobytes())
    require(len(body) <= MAX)
    # Fixed header binds approval, 1m catalog, calendar and builder. Each date has 48 OHLC.
    header = bytes.fromhex(proof + sha(catalog) + sha(calendar) + sha(Path(__file__).read_bytes()))
    payload = MAGIC + header + zlib.compress(body, 6)
    return payload, dict(
        symbols=len(todo), days=len(body) // CELL.itemsize, sha256=sha(payload), size=len(payload)
    )


def load(file, digest, catalog_sha, entries):
    try:
        raw = reader._verified_bytes(file.parent, file.name, digest.lower(), MAX)
        cal = read(CALENDAR)
        n = len(MAGIC)
        require(
            raw.startswith(MAGIC)
            and raw[n + 32 : n + 64].hex() == catalog_sha.lower()
            and raw[n + 64 : n + 96].hex() == sha(cal)
            and raw[n + 96 : n + 128].hex() == sha(Path(__file__).read_bytes())
        )
        z = zlib.decompressobj()
        body = z.decompress(raw[n + 128 :], MAX + 1)
        require(z.eof and not z.unused_data and 0 < len(body) <= MAX)
        cells = np.frombuffer(body, dtype=CELL)
        valid_price(cells["p"])
        denied = {e.code for e in entries if e.source == "tdx_local"}
        dates = sessions(cal)
        out = {}
        for x in cells:
            c = x["code"].decode("ascii")
            d = dates[int(x["date"])]
            stock(c)
            require(c not in denied and (c, d) not in out)
            out[c, d] = x["p"]
        return out
    except (OSError, KeyError, ValueError, IndexError, TypeError, zlib.error):
        raise reader.MinuteReadError("reference_invalid") from None


def lookup(index, code, day):
    values = index.get((code, day))
    if values is None:
        return None
    start = dt.datetime.combine(day, dt.time(), reader._SHANGHAI)
    return Reference(
        code,
        day,
        tuple(
            Price(start + dt.timedelta(minutes=n), *(int(v) / 100 for v in row))
            for n, row in zip(reader._LABELS[4::5], values, strict=True)
        ),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--vipdoc", type=Path, required=True)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--review", type=Path, required=True)
    p.add_argument("--proof", required=True, help="批准的五份清单联合摘要")
    p.add_argument("--apply", help="已预览快照的 SHA256，省略则不写文件")
    args = p.parse_args()
    try:
        blob, summary = build(args.vipdoc, args.root, args.review, args.proof.lower())
        if args.apply is not None:
            require(args.apply.lower() == summary["sha256"])
            dest = safe(args.review / (summary["sha256"] + ".tdx5"))
            require(not dest.is_relative_to(args.vipdoc))
            if not dest.exists():
                tmp = tempfile.NamedTemporaryFile(dir=dest.parent, delete=False)
                try:
                    with tmp:
                        tmp.write(blob)
                        tmp.flush()
                        os.fsync(tmp.fileno())
                    os.link(safe(Path(tmp.name)), dest)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
                dest.chmod(0o444)
            require(read(dest) == blob)
        print(json.dumps(summary))
    except (OSError, ValueError, KeyError, IndexError, TypeError, RuntimeError):
        print('{"refused":1}')
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
