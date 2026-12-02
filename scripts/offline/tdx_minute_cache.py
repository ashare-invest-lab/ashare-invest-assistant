"""Build immutable historical reference files. No DB, network, or source writes.

Set PYTHONPATH=src/backend. Requires local NumPy, PyArrow and Asia/Shanghai
timezone data. Use --help. Review a dry run before passing its plan SHA256
as --apply. Append only disjoint --start/--through segments.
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
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import asdict, fields
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.ingest.minute_catalog import PREFIXES, SINGLE_DAY, CatalogEntry

ZONE = ZoneInfo("Asia/Shanghai")
CALENDAR = Path(__file__).resolve().parents[2] / "config/trading_calendar.json"
PRICES = ("open", "high", "low", "close")
# app.ingest.tdx_local.LC_LAYOUT. Keep float32 turnover exact, unlike the
# rounded PG amount. Batch operations avoid 4 Decimal objects per observation.
LC = np.dtype(
    [
        ("day", "<u2"),
        ("minute", "<u2"),
        *((p, "<f4") for p in PRICES),
        ("turnover", "<f4"),
        ("volume", "<u4"),
        ("reserved", "<u4"),
    ]
)
STANDARD = np.r_[571:691, 781:901]
COLUMNS = [f.name for f in fields(CatalogEntry)]
AREA = Path("tdx-min/checked-v1")


class Refused(ValueError):
    pass


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plain(path: Path) -> Path:
    if not path.is_absolute() or ".." in path.parts or path.resolve() != path:
        raise Refused("unsafe_path")
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise Refused("unsafe_path")
    return path


def read(path: Path) -> bytes:
    p = plain(path)
    if not p.is_file():
        raise Refused("file_missing")
    data = p.read_bytes()
    plain(p)
    return data


def put(path: Path, data: bytes) -> None:
    """Publish complete bytes exactly once. Never truncate a file or follow links."""
    plain(path.parent).mkdir(parents=True, exist_ok=True)
    if plain(path).exists():
        if read(path) != data:
            raise Refused("existing_content_changed")
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        tmp.write(data)
    try:
        os.link(plain(name), plain(path))
    finally:
        plain(name).unlink()


def json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, default=str).encode()


def csv_bytes(keys: list[str], rows: list[dict]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=keys, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode()


def sessions(start: date, through: date) -> tuple[set[date], str]:
    raw = CALENDAR.read_bytes()
    cal = json.loads(raw)
    days = {date.fromisoformat(d) for d in cal["open_days"]}
    if not (
        SINGLE_DAY <= start <= through
        and start in days
        and through in days
        and cal["coverage_start"] <= str(start) <= str(through) <= cal["coverage_end"]
    ):
        raise Refused("calendar_range")
    return {d for d in days if start <= d <= through}, sha(raw)


def discover(roots: list[Path], output: Path, counts: Counter):
    files = defaultdict(list)
    for i, root in enumerate(roots):
        plain(root)
        if output.is_relative_to(root) or root.is_relative_to(output):
            raise Refused("overlap_source_output")
        for ex in ("SH", "SZ", "BJ"):
            folder = plain(root / ex.lower() / "minline")
            if not folder.is_dir():
                if ex == "BJ":
                    continue
                raise Refused("market_directory_missing")
            for p in sorted(folder.iterdir()):
                if p.suffix.lower() != ".lc1":
                    continue
                if ex == "BJ":
                    counts["bj_names_only"] += 1
                    continue
                match = re.fullmatch(ex + r"([0-9]{6})\.lc1", p.name, re.IGNORECASE)
                if not match:
                    counts["skip_invalid_name"] += 1
                    continue
                symbol = match[1]
                if symbol[:3] not in PREFIXES[ex]:
                    counts["skip_other_prefix"] += 1
                    continue
                files[(ex, symbol)].append((i, p, sha(read(p))))
    return files


def decode(raw: bytes, days: set[date], counts: Counter) -> dict[date, np.ndarray]:
    if len(raw) % LC.itemsize:
        raise Refused("truncated")
    data = np.frombuffer(raw, dtype=LC)
    if not len(data):
        counts["empty_files"] += 1
        return {}
    # Sort once to isolate complete stock-days. Never splice partial versions.
    labels = data["day"].astype("int64") * 65536 + data["minute"]
    order = np.argsort(labels)
    if np.any(np.diff(labels[order]) == 0):
        raise Refused("duplicate_label")
    data = data[order]
    minute = data["minute"]
    valid = ((571 <= minute) & (minute <= 690)) | ((780 <= minute) & (minute <= 900))
    if not np.all(valid):
        raise Refused("off_session")
    money = np.column_stack([data[k] for k in (*PRICES, "volume", "turnover")]).astype("float64")
    ok = np.isfinite(money).all(axis=1) & (money >= 0).all(axis=1) & (money < 1e16).all(axis=1)
    money[~ok] = 0
    # Positive float32 * 100 is exact in float64. Half up to cents.
    money[:, :4] = np.floor(money[:, :4] * 100 + 0.5) / 100
    o, h, low, c, volume, amount = money.T
    ok &= (low > 0) & (low <= np.minimum(o, c)) & (np.maximum(o, c) <= h)
    ok &= (volume != 0) | (amount == 0)
    unique, starts = np.unique(data["day"], return_index=True)
    result = {}
    checked = bad = 0
    first, last = min(days), max(days)
    for packed, a, b in zip(unique, starts, [*starts[1:], len(data)], strict=True):
        year, md = divmod(int(packed), 2048)
        try:
            day = date(2004 + year, *divmod(md, 100))
        except ValueError:
            raise Refused("bad_date") from None
        ticks = minute[a:b]
        if 690 in ticks and 780 in ticks:
            raise Refused("coexisting_1300")
        if day < first or day > last:
            counts["outside_range_rows"] += int(b - a)
            continue
        if day not in days:
            raise Refused("closed_day")
        if len(ticks) == 48 and np.array_equal(ticks, STANDARD[4::5]):
            # A renamed full five-minute file is indistinguishable from
            # sparse one-minute data here. Neither is sufficient evidence.
            raise Refused("ambiguous_five_minute_grid")
        mask = ok[a:b].copy()
        counts["rejected_rows"] += int((~mask).sum())
        if 780 in ticks:
            if len(ticks) == 240 and mask.all():
                ticks = np.where(ticks == 780, 690, ticks)
                if not np.array_equal(ticks, STANDARD):
                    raise Refused("bad_repair")
                counts["repaired_1300"] += 1
            else:
                mask &= ticks != 780
                counts["dropped_1300"] += 1
        rows = np.column_stack((ticks[mask], money[a:b][mask]))
        v, t = rows[:, 5], rows[:, 6]
        active = v > 0
        checked += int(active.sum())
        bad += int((active & ((t < rows[:, 3] * v * 0.99) | (t > rows[:, 2] * v * 1.01))).sum())
        result[day] = rows
    if bad * 20 > checked:
        raise Refused("unit_suspect")
    counts["unit_outliers"] += bad
    return result


def convert(ex, symbol, sources, days, generator, counts):
    merged = {}
    for _, path, digest in sources:
        raw = read(path)
        if sha(raw) != digest:
            raise RuntimeError("source_changed")
        for d, rows in decode(raw, days, counts).items():
            if d in merged:
                if not np.array_equal(rows, merged[d]):
                    raise Refused("day_conflict")
                counts["same_days"] += 1
            else:
                merged[d] = rows
    dates = sorted(d for d in merged if len(merged[d]))
    if not dates:
        raise Refused("no_usable_days")
    counts["unobserved_days"] += len(days) - len(dates)
    groups = []
    for d in dates:
        rows = merged[d]
        counts["complete_days" if len(rows) == 240 else "partial_days"] += 1
        counts["absent_minutes_in_observed_days"] += 240 - len(rows)
        rows[:, 0] = int(datetime.combine(d, time(), ZONE).timestamp()) + rows[:, 0] * 60
        groups.append(rows)
    data = np.concatenate(groups)
    n = len(data)
    ts = pa.array(data[:, 0].astype("int64") * 1_000_000, type=pa.timestamp("us", "Asia/Shanghai"))
    table = pa.table(
        {
            "symbol": pa.repeat(symbol, n),
            "exchange": pa.repeat(ex, n),
            "timestamp": ts,
            **{k: pa.array(data[:, i]) for i, k in enumerate((*PRICES, "volume", "turnover"), 1)},
            "is_bj": pa.repeat(False, n),
        }
    )
    buf = pa.BufferOutputStream()
    pq.write_table(table, buf, row_group_size=2400, compression="zstd")
    blob = buf.getvalue().to_pybytes()
    digest = sha(blob)
    rel = (AREA / ex / f"{symbol}.{digest}.parquet").as_posix()
    return CatalogEntry(
        "tdx_local",
        f"{symbol}.{ex}",
        "1m",
        dates[0],
        dates[-1],
        rel,
        digest,
        n,
        "vipdoc_1m",
        generator,
    ), blob


@contextmanager
def exclusive(output, writing):
    if not writing:
        yield
        return
    plain(output).mkdir(parents=True, exist_ok=True)
    lock = plain(output / ".writing")
    lock.mkdir()
    try:
        yield
    finally:
        lock.rmdir()


def check_segments(folder: Path, start: date, through: date, plan: str) -> Path:
    target = folder / f"{start}_{through}"
    if folder.exists():
        for batch in folder.iterdir():
            a, b = map(date.fromisoformat, batch.name.split("_"))
            if max(a, start) <= min(b, through):
                if batch != target or read(batch / "plan.sha256").decode() != plan:
                    raise Refused("existing_segment_conflict")
    return target


def build(
    roots: list[Path], root: Path, start: date, through: date, apply: str | None = None
) -> dict:
    if not plain(root).is_dir() or not roots or len(set(roots)) != len(roots):
        raise Refused("invalid_roots")
    output = plain(root / AREA)
    counts = Counter()
    days, calendar_sha = sessions(start, through)
    generator = "tdx-checked-v1:" + sha(Path(__file__).read_bytes())
    files = discover(roots, output, counts)
    if not files:
        raise Refused("no_candidates")
    source_bytes = csv_bytes(
        ["root_index", "relative", "sha256"],
        [
            {"root_index": i, "relative": f.relative_to(roots[i]).as_posix(), "sha256": digest}
            for key in sorted(files)
            for i, f, digest in files[key]
        ],
    )
    plan = sha(
        json_bytes(
            [
                generator,
                start,
                through,
                calendar_sha,
                roots,
                output,
                counts,
                np.__version__,
                pa.__version__,
                sha(source_bytes),
            ]
        )
    )
    if apply is not None and plan != apply:
        raise Refused("plan_mismatch")
    entries, issues = [], []
    written = 0
    with exclusive(output, apply is not None):
        target = check_segments(plain(output / "batches"), start, through, plan)
        for (ex, symbol), sources in sorted(files.items()):
            local = Counter()
            try:
                entry, blob = convert(ex, symbol, sources, days, generator, local)
            except Refused as exc:
                # Quarantine the entire symbol on structural errors/ambiguity.
                counts["reject_" + str(exc)] += 1
                issues.append({"code": f"{symbol}.{ex}", "issue": str(exc)})
                continue
            if apply:
                dest = plain(root / entry.rel_path)
                written += int(not dest.exists())
                put(dest, blob)
            counts.update(local)
            counts["rows"] += entry.row_count
            counts[ex] += 1
            entries.append(asdict(entry))
        meta = csv_bytes(COLUMNS, entries)
        result = dict(
            plan_sha256=plan,
            start=start,
            through=through,
            generator=generator,
            calendar_sha256=calendar_sha,
            source_sha256=sha(source_bytes),
            catalog_sha256=sha(meta),
            counts=dict(counts),
            candidates=len(files),
            accepted=len(entries),
            rejected=len(issues),
            sessions=len(days),
            date_from=min((e["date_from"] for e in entries), default=None),
            date_to=max((e["date_to"] for e in entries), default=None),
        )
        # Do not reserve an empty edge of a batch against later imports.
        if result["date_from"] != start or result["date_to"] != through:
            result["plan_sha256"] = None
            if apply:
                raise Refused("use_observed_date_range")
        if apply and entries:
            put(target / "plan.sha256", plan.encode())
            put(target / "sources.csv", source_bytes)
            put(target / "rejected.csv", csv_bytes(["code", "issue"], issues))
            put(target / "summary.json", json_bytes(result))
            # Publish catalog last. Readers must require the pinned catalog SHA.
            put(target / "minute_file_catalog.csv", meta)
        return dict(result, mode="write" if apply else "dry-run", written=written)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--vipdoc",
        required=True,
        type=Path,
        action="append",
        help="Absolute vipdoc directory. Repeat for additional packages.",
    )
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=SINGLE_DAY)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--apply", metavar="PLAN_SHA256")
    opt = parser.parse_args()
    try:
        result = build(opt.vipdoc, opt.data_root, opt.start, opt.through, opt.apply)
    except Refused as exc:
        print(json.dumps({"refused": str(exc)}))
        return 2
    except (OSError, ValueError, RuntimeError, KeyError, pa.ArrowException):
        print('{"refused":"file_or_conversion_error"}')
        return 2
    print(json_bytes(result).decode())
    return 0 if result["accepted"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
