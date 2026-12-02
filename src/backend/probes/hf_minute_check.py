"""离线核对 HF 2022plus。以 data 为 --root，只写 hf-1min/checked-v1。

运行 python -m probes.hf_minute_check，需要 numpy、pyarrow。工作目录由可信本人
独占。SHA 与原始清单核对，不能证明上游权利、可见时间、日历或历史终值。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, fields
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from app.ingest.minute_catalog import HF_END, PREFIXES, CatalogEntry

SOURCE = "neigezhu/china-a-share-1min-ohlcv"
REV = "ba589a11534825044fe5a6b84838f50ba8d8d188"
OUTPUT = "hf-1min/checked-v1"
INPUT = "hf-1min/2022plus"
NUMBERS = ("open", "high", "low", "close", "volume", "turnover")
EPOCH = date(1970, 1, 1).toordinal()
END = HF_END.toordinal() - EPOCH
MIB = 1024**2


class Refusal(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Refusal(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def packed(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


def safe(path):
    require(path.resolve() == path.absolute() and not path.is_symlink(), "unsafe_path")
    return path


def atomic(path, data):
    safe(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def timestamp(value):
    at = datetime.fromisoformat(value)
    require(at.utcoffset() is not None, "timestamp")
    delta = at.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def inventory(root):
    folder = root / INPUT
    a = safe(folder / "manifest.json").read_bytes()
    b = safe(folder / "manifest_files.csv").read_bytes()
    summary = json.loads(a)
    require(
        (summary["source_repo"], summary["revision"]) == (SOURCE, REV)
        and not summary["failed_files"],
        "source",
    )
    rows = list(csv.DictReader(io.StringIO(b.decode("utf-8-sig"))))
    identities = set()
    for row in rows:
        ex, sym = row["exchange"], row["symbol"]
        require(
            ex in ("SH", "SZ", "BJ")
            and re.fullmatch("[0-9]{6}", sym)
            and row["is_bj"].lower() == str(ex == "BJ").lower()
            and re.fullmatch("[0-9a-f]{64}", row["sha256"])
            and 0 < int(row["rows"]) <= 1_000_000
            and 0 < int(row["bytes"]) <= 64 * MIB,
            "manifest_row",
        )
        identities.add((ex, sym))
    actual = {
        (ex, p.stem) for ex in ("SH", "SZ", "BJ") for p in safe(folder / ex).glob("*.parquet")
    }
    require(
        rows
        and identities == actual
        and len(rows) == len(identities) == summary["stocks"]
        and sum(int(r["rows"]) for r in rows) == summary["total_rows"]
        and sum(int(r["bytes"]) for r in rows) == summary["total_bytes"]
        and min(timestamp(r["first_ts"]) for r in rows) == timestamp(summary["first_ts"])
        and max(timestamp(r["last_ts"]) for r in rows) == timestamp(summary["last_ts"]),
        "manifest_totals",
    )
    return rows, sha(packed([sha(a), sha(b), sha(Path(__file__).read_bytes())]))


def relative(row, digest):
    name = row["exchange"] + "/" + row["symbol"]
    if digest == row["sha256"]:
        return f"{INPUT}/{name}.parquet"
    require(re.fullmatch("[0-9a-f]{64}", digest), "digest")
    return f"{OUTPUT}/{name}.{digest}.parquet"


def inspect(raw, row):
    ex, sym = row["exchange"], row["symbol"]
    src = pq.ParquetFile(pa.BufferReader(raw))
    schema = dict(zip(src.schema_arrow.names, src.schema_arrow.types, strict=True))
    expected = dict.fromkeys(NUMBERS, pa.float64())
    expected.update(
        symbol=pa.string(),
        exchange=pa.string(),
        is_bj=pa.bool_(),
        timestamp=pa.timestamp("us", tz="Asia/Shanghai"),
    )
    target = expected["timestamp"]
    nano = schema.get("timestamp") == pa.timestamp("ns", tz="Asia/Shanghai")
    if nano:
        expected["timestamp"] = schema["timestamp"]
    if schema.get("volume") == pa.int64():
        expected["volume"] = pa.int64()
    require(
        schema == expected
        and len(src.schema_arrow) == len(expected)
        and src.metadata.num_rows == int(row["rows"]),
        "schema",
    )
    table = src.read(use_threads=False)
    for key, label in (("symbol", sym), ("exchange", ex), ("is_bj", ex == "BJ")):
        col = table[key]
        require(col.null_count == 0 and pc.all(pc.equal(col, label)).as_py(), "identity")
    stamps = table["timestamp"]
    require(not stamps.null_count, "null_time")
    if nano:
        try:
            stamps = stamps.cast(target, safe=True)
        except pa.ArrowInvalid:
            raise Refusal("time_precision") from None
        k = table.schema.get_field_index("timestamp")
        table = table.set_column(k, table.schema.field(k).with_type(target), stamps)
    t = stamps.cast(pa.int64()).to_numpy()
    require(t.min() == timestamp(row["first_ts"]) and t.max() == timestamp(row["last_ts"]), "span")
    require(
        timestamp("2022-01-01T00:00:00+08:00") <= t.min()
        and t.max() < timestamp("2026-08-08T00:00:00+08:00"),
        "span",
    )
    counts = Counter()
    if nano:
        counts["ns_input_files"] = 1
    dirty = bool(np.any(t[1:] < t[:-1]))
    if dirty:
        order = np.argsort(t, kind="stable")
        table, t = table.take(pa.array(order)), t[order]
        counts["unsorted_files"] = 1
    day, minute = np.divmod(t // 60_000_000 + 480, 1440)
    starts = np.r_[0, np.flatnonzero(day[1:] != day[:-1]) + 1]
    sizes = np.diff(np.r_[starts, len(day)])
    require(
        (len(starts), sizes.min(), sizes.max())
        == tuple(int(row[k]) for k in ("days", "bars_per_day_min", "bars_per_day_max")),
        "day_counts",
    )
    labels = ((571 <= minute) & (minute <= 690)) | ((781 <= minute) & (minute <= 900))
    bad = (t % 60_000_000 != 0) | ~labels | ((day + 3) % 7 >= 5)
    counts["invalid_time"] = int(bad.sum())
    o, h, l, c, v, a = (table[k].to_numpy() for k in NUMBERS)
    wrong = (l <= 0) | (l > o) | (l > c) | (h < o) | (h < c)
    with np.errstate(over="ignore", invalid="ignore"):
        for x in (o, h, l, c):
            wrong |= ~np.isfinite(x) | (np.abs(x - np.round(x, 2)) > 0.00001)
        flow = (
            ~np.isfinite(v)
            | ~np.isfinite(a)
            | (v < 0)
            | (v >= 2**53)
            | (a < 0)
            | (v != np.rint(v))
            | ((v == 0) != (a == 0))
        )
        # 保守地按每根检查额/量容差 1%。不修正原值或猜测另一单位。
        flow |= (a < v * l * 0.99) | (a > v * h * 1.01)
    counts["invalid_price"], counts["invalid_flow"] = int(wrong.sum()), int(flow.sum())
    bad |= wrong | flow
    dup = np.r_[False, t[1:] == t[:-1]]
    ix = np.flatnonzero(dup)
    if len(ix):
        same = np.ones(len(ix), dtype=bool)
        for x in (o, h, l, c, v, a):
            same &= x[ix] == x[ix - 1]
        counts["conflicting_duplicates"] = int((~same).sum())
        counts["days_with_duplicates"] = int(np.logical_or.reduceat(dup, starts).sum())
        bad[ix[~same]] = True
    dropped = np.logical_or.reduceat(bad, starts)
    quarantine = np.repeat(dropped, sizes)
    counts["quarantined_days"] = int(dropped.sum())
    counts["quarantined_rows"] = int(quarantine.sum())
    counts["deduplicated_rows"] = int((dup & ~quarantine).sum())
    keep = ~(dup | quarantine)
    per_day = np.add.reduceat(keep.astype(np.int32), starts)
    used = per_day[(per_day != 0) & (day[starts] <= END)]
    counts.update(
        full_days=int((used == 240).sum()),
        partial_days=int((used < 240).sum()),
        missing_minutes=int((240 - used).sum()),
        observed_minutes=int(used.sum()),
        after_segment=int(per_day[day[starts] > END].sum()),
    )
    if ex == "BJ" or not len(used) or sym[:3] not in PREFIXES[ex]:
        counts["audit_only"] = 1
        return counts, None, None
    days = day[starts][per_day > 0]
    digest, output = row["sha256"], None
    if nano or dirty or not keep.all():
        sink = pa.BufferOutputStream()
        pq.write_table(table.filter(pa.array(keep)), sink, compression="zstd")
        output = sink.getvalue().to_pybytes()
        digest = sha(output)
    counts["rewritten" if output else "reused_original"] = 1
    entry = CatalogEntry(
        "hf_1min",
        f"{sym}.{ex}",
        "1m",
        date.fromordinal(EPOCH + int(days[0])),
        date.fromordinal(EPOCH + int(days[-1])),
        relative(row, digest),
        digest,
        int(keep.sum()),
        "hf_1m",
        "hf-checked-v1:" + row["sha256"],
    )
    return counts, asdict(entry), output


def checkpoint(root, batch, row):
    return safe(root / OUTPUT / "progress" / batch / (row["exchange"] + row["symbol"] + ".json"))


def check(root, batch, row):
    original = row["sha256"]
    try:
        path = safe(root / relative(row, original))
        require(path.is_file() and path.stat().st_size == int(row["bytes"]), "size")
        raw = path.read_bytes()
        require(sha(raw) == original, "sha256")
        cache = checkpoint(root, batch, row)
        if cache.exists():
            signature, data = json.loads(cache.read_bytes())
            counts, entry = data
            require(signature == sha(packed([batch, row, data])), "checkpoint")
            if entry:
                require(entry["rel_path"] == relative(row, entry["sha256"]), "checkpoint")
                if entry["sha256"] != original:
                    derived = safe(root / entry["rel_path"])
                    require(
                        derived.is_file() and sha(derived.read_bytes()) == entry["sha256"],
                        "derived_sha256",
                    )
            return Counter(counts, resumed=1), entry, None
        return inspect(raw, row)
    except Refusal as error:
        reason = str(error)
    except (ValueError, OSError, OverflowError, pa.ArrowException):
        reason = "unreadable"
    return (
        Counter({"rejected_files": 1, "rejected_rows": int(row["rows"]), "reject_" + reason: 1}),
        None,
        None,
    )


def run(root, jobs=2, max_mib=1024):
    root = safe(Path(root).absolute())
    require(1 <= jobs <= 8 and max_mib >= 0, "arguments")
    rows, batch = inventory(root)
    folder = safe(root / OUTPUT)
    used = sum(
        safe(p).stat().st_size for ex in ("SH", "SZ") for p in safe(folder / ex).glob("*.parquet")
    )
    stats = {ex: Counter() for ex in ("SH", "SZ", "BJ")}
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=[f.name for f in fields(CatalogEntry)])
    writer.writeheader()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for i in range(0, len(rows), jobs):
            group = rows[i : i + jobs]
            results = pool.map(lambda r: check(root, batch, r), group)
            for row, (counts, entry, output) in zip(group, results, strict=True):
                market = stats[row["exchange"]]
                market.update(files=1, rows=int(row["rows"]))
                if output:
                    path = safe(root / entry["rel_path"])
                    if path.exists():
                        require(sha(path.read_bytes()) == entry["sha256"], "derived_sha256")
                    elif used + len(output) > max_mib * MIB:
                        counts["over_budget_files"] += 1
                        counts["over_budget_bytes"] += len(output)
                        counts["rewritten"] -= 1
                        market.update(counts)
                        continue
                    else:
                        atomic(path, output)
                        used += len(output)
                if not counts["rejected_files"] and not counts["resumed"]:
                    data = [dict(counts), entry]
                    signature = sha(packed([batch, row, data]))
                    atomic(checkpoint(root, batch, row), packed([signature, data]))
                market.update(counts)
                if entry:
                    writer.writerow(entry)
                    market.update(catalog_files=1, catalog_minutes=counts["observed_minutes"])
            if (i + len(group)) // 100 > i // 100:
                print(
                    json.dumps(
                        {
                            "checked": i + len(group),
                            "total": len(rows),
                            "derived_bytes": used,
                            "stats": stats,
                        }
                    ),
                    flush=True,
                )
    require(inventory(root)[1] == batch, "changed_manifest")
    catalog = stream.getvalue().encode()
    atomic(folder / "catalog.csv", catalog)
    atomic(
        folder / "summary.json",
        packed(
            {"stats": stats, "catalog_sha256": sha(catalog), "batch": batch, "derived_bytes": used}
        ),
    )
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--max-mib", type=int, default=1024)
    args = parser.parse_args()
    try:
        stats = run(args.root, args.jobs, args.max_mib)
    except Refusal as error:
        print(json.dumps({"refused_" + str(error): 1}))
        return 2
    except Exception:
        # 文件路径、第三方错误详情和证券标识不得出现在控制台。
        print('{"refused":1}')
        return 2
    print(json.dumps(stats))
    return int(any(c["over_budget_files"] or c["rejected_files"] for c in stats.values()))


if __name__ == "__main__":
    raise SystemExit(main())
