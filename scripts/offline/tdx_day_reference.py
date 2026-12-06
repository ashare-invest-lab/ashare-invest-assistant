"""Read only approved public .day files. Never contacts a provider or PostgreSQL.

Run with PYTHONPATH=src/backend and the backend Python environment. The default
is an in-memory preview. --apply requires the exact previewed SQLite hash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import struct
import tempfile
from collections import Counter
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

from app.ingest import minute_catalog, tdx_local

AREA = Path("tdx-day/checked-v1")
CALENDAR = Path(__file__).resolve().parents[2] / "config/trading_calendar.json"
SCHEMA = """
PRAGMA page_size=4096;
PRAGMA foreign_keys=ON;
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE sessions(trade_date TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE sources(
    code TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    rows INTEGER NOT NULL,
    issues TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE bars(
    code TEXT NOT NULL REFERENCES sources,
    trade_date TEXT NOT NULL REFERENCES sessions,
    open_cents INTEGER NOT NULL,
    high_cents INTEGER NOT NULL,
    low_cents INTEGER NOT NULL,
    close_cents INTEGER NOT NULL,
    volume_shares INTEGER NOT NULL,
    amount_yuan TEXT NOT NULL,
    amount_f32_le TEXT NOT NULL,
    PRIMARY KEY(code,trade_date)
) WITHOUT ROWID;
"""


class Refused(ValueError):
    pass


def json_text(data) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plain(path: Path) -> Path:
    if not path.is_absolute() or ".." in path.parts or path.resolve() != path:
        raise Refused("unsafe_path")
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise Refused("unsafe_path")
    return path


def read(path: Path) -> bytes:
    if not plain(path).is_file():
        raise Refused("file_unavailable")
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        raw = stream.read()
        after = os.fstat(stream.fileno())
    if (
        before.st_size != len(raw)
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
        or not os.path.samestat(before, plain(path).stat())
    ):
        raise Refused("file_changed")
    return raw


def discover(root: Path, counts: Counter) -> dict[str, Path]:
    files = {}
    for ex in ("SH", "SZ", "BJ"):
        folder = plain(root / ex.lower() / "lday")
        if not folder.is_dir():
            if ex == "BJ":
                counts["bj_folder_unavailable"] += 1
                continue
            raise Refused("missing_lday")
        for p in sorted(folder.iterdir()):
            if p.suffix.lower() != ".day":
                continue
            if ex == "BJ":
                counts["bj_names_unverified"] += 1
                continue
            name = re.fullmatch(ex + r"([0-9]{6})\.day", p.name, re.I)
            if not name or name[1][:3] not in minute_catalog.PREFIXES[ex]:
                counts["skip_name_or_prefix"] += 1
                continue
            code = name[1] + "." + ex
            if code in files:
                raise Refused("duplicate_file_identity")
            files[code] = plain(p)
    return files


def number(day: date) -> int:
    return day.year * 10000 + day.month * 100 + day.day


def calendar(start: date, through: date):
    raw = CALENDAR.read_bytes()
    cal = json.loads(raw)
    if not (
        cal["coverage_start"] <= str(start) <= str(through) <= cal["coverage_end"]
        and through <= datetime.now(tdx_local.BEIJING).date()
    ):
        raise Refused("calendar_range")
    dates = [date.fromisoformat(d) for d in cal["open_days"]]
    if dates != sorted(set(dates)):
        raise Refused("invalid_calendar")
    sessions = {number(d): d.isoformat() for d in dates if start <= d <= through}
    if not sessions:
        raise Refused("no_open_days")
    return sessions, sha(raw)


def decode(code: str, raw: bytes, sessions: dict, start: int, through: int):
    issues = Counter()
    size = tdx_local.RECORD_SIZE
    if len(raw) % size:
        return [], Counter(truncated_file=1)
    eligible = {}
    for offset in range(0, len(raw), size):
        packed = struct.unpack_from("<I", raw, offset)[0]
        if not start <= packed <= through:
            continue
        if packed not in sessions:
            issues["closed_or_invalid_date"] += 1
            continue
        record = raw[offset : offset + size]
        if packed in eligible:
            if record != eligible[packed]:
                issues["conflicting_file"] += 1
                return [], issues
            issues["duplicate_identical"] += 1
        eligible[packed] = record
    parsed = tdx_local.parse_day_bytes(code, b"".join(eligible[d] for d in sorted(eligible)))
    issues.update(parsed.rejected)
    if tdx_local.unit_suspect(parsed.bars):
        issues["suspect_file"] += 1
        return [], issues
    rows = []
    for bar in parsed.bars:
        # A price with no corroborating print is not proof of suspension.
        if bar.amount == 0 and bar.volume == 0:
            issues["no_positive_print"] += 1
            continue
        if bar.amount <= 0 or bar.volume <= 0 or tdx_local.unit_suspect([bar]):
            issues["suspect_row"] += 1
            continue
        amount_bits = eligible[number(bar.trade_date)][20:24]
        rows.append(
            (
                bar.code,
                bar.trade_date.isoformat(),
                *(int(price * 100) for price in (bar.open, bar.high, bar.low, bar.close)),
                int(bar.volume),
                format(bar.amount, ".4f"),
                amount_bits.hex(),
            )
        )
    return rows, issues


def snapshot(root: Path, start: date, through: date) -> tuple[bytes, dict]:
    days, cal_hash = calendar(start, through)
    scan = Counter()
    files = discover(root, scan)
    if not files:
        raise Refused("no_eligible_files")
    hashes = {}
    issues = Counter()
    counts = {ex: Counter() for ex in ("SH", "SZ")}
    coverage = {day: {"SH": 0, "SZ": 0} for day in days.values()}
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(SCHEMA)
        conn.executemany("INSERT INTO sessions VALUES (?)", [(d,) for d in days.values()])
        for code, path in sorted(files.items()):
            raw = read(path)
            hashes[code] = sha(raw)
            rows, local = decode(code, raw, days, number(start), number(through))
            issues.update(local)
            market = code[-2:]
            counts[market].update(
                files=1,
                with_rows=int(bool(rows)),
                rows=len(rows),
                files_with_all_dates=int(len(rows) == len(days)),
            )
            for row in rows:
                coverage[row[1]][market] += 1
            conn.execute(
                "INSERT INTO sources VALUES (?,?,?,?)",
                (code, hashes[code], len(rows), json_text(local)),
            )
            conn.executemany("INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?)", rows)
        report = dict(
            start=str(start),
            through=str(through),
            sessions=len(days),
            markets=counts,
            day_counts=coverage,
            issues=issues,
            scan=scan,
        )
        info = {
            "schema": "tdx-day/checked-v1",
            "source": "tdx_local",
            "usage": "historical_reference_only",
            "adjustment": "raw",
            "unit_evidence": "format_and_consistency_only",
            "finality": "unknown",
            "historical_availability": "unknown",
            "licence": "not_bound",
            "calendar_sha256": cal_hash,
            "generator_sha256": sha(Path(__file__).read_bytes()),
            "decoder_sha256": sha(Path(tdx_local.__file__).read_bytes()),
            "prefix_sha256": sha(Path(minute_catalog.__file__).read_bytes()),
            "quality": json_text(report),
        }
        conn.executemany("INSERT INTO meta VALUES (?,?)", sorted(info.items()))
        conn.commit()
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise Refused("integrity_check")
        data = conn.serialize()
    again = Counter()
    if files != discover(root, again) or scan != again:
        raise Refused("inventory_changed")
    for code, path in files.items():
        if hashes[code] != sha(read(path)):
            raise Refused("file_changed")
    return data, report


def publish(path: Path, data: bytes) -> bool:
    plain(path.parent).mkdir(parents=True, exist_ok=True)
    if plain(path).exists():
        if read(path) != data or path.stat().st_mode & stat.S_IWUSR:
            raise Refused("existing_snapshot_changed")
        return False
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        os.link(plain(temp), plain(path))
    finally:
        plain(temp).unlink()
    plain(path).chmod(0o444)
    if read(path) != data or path.stat().st_mode & stat.S_IWUSR:
        raise Refused("snapshot_verification_failed")
    return True


def build(
    vipdoc: Path, data_root: Path, start: date, through: date, apply: str | None = None
) -> dict:
    if not plain(vipdoc).is_dir() or not plain(data_root).is_dir():
        raise Refused("invalid_root")
    out = plain(data_root / AREA)
    if out.is_relative_to(vipdoc) or vipdoc.is_relative_to(out):
        raise Refused("overlap_roots")
    raw, report = snapshot(vipdoc, start, through)
    digest = sha(raw) if any(s["rows"] for s in report["markets"].values()) else None
    written = False
    if apply is not None:
        if not digest or digest != apply:
            raise Refused("snapshot_mismatch")
        written = publish(out / f"{digest}.sqlite", raw)
    return dict(
        report,
        mode="apply" if apply else "preview",
        written=written,
        sqlite_bytes=len(raw),
        sha256=digest,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vipdoc", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--apply", metavar="PREVIEW_SHA256")
    opt = parser.parse_args()
    try:
        result = build(opt.vipdoc, opt.data_root, opt.start, opt.through, opt.apply)
    except Refused as exc:
        print(json_text({"refused": str(exc)}))
        return 2
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        print('{"refused":"file_or_snapshot_error"}')
        return 2
    print(json_text(result))
    return 0 if result["sha256"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
