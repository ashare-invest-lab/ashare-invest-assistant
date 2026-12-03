"""Local, explicitly owner-scoped reference bars. No quotes, database or HTTP.

Only trusted local configuration supplies LocalMinutes. Never construct it from
a request or accept root/catalog paths from a client. The owner must be the
authenticated user, not an account identifier supplied in the query.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import math
import os
import re
import stat
import uuid
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from app.ingest.minute_catalog import HF_END, PREFIXES, CatalogEntry, effective_range

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_LABELS = (*range(571, 691), *range(781, 901))
_ALLOWED = frozenset(_LABELS)
_PRICES = ("open", "high", "low", "close")
_SHA = re.compile(r"[0-9a-f]{64}")
_MAX_BYTES = 128 * 1024 * 1024
_EPOCH = dt.date(1970, 1, 1)


class MinuteReadError(ValueError):
    """Public reason code only. File paths and original rows stay local."""


@dataclass(frozen=True)
class LocalMinutes:
    owner_id: uuid.UUID
    root: Path = field(repr=False)
    entries: tuple[CatalogEntry, ...] = field(repr=False)


@dataclass(frozen=True)
class Minute:
    timestamp: dt.datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    turnover: float


@dataclass(frozen=True)
class MinuteDay:
    """Coverage of minute labels only. No trading calendar or final close is implied."""

    code: str
    trade_date: dt.date
    state: Literal["full", "partial", "missing"]
    expected_source: str
    source: str | None
    bars: tuple[Minute, ...]
    missing: tuple[str, ...]


def catalog_entries(raw: bytes) -> tuple[CatalogEntry, ...]:
    """Parse trusted checked-v1 CSV bytes. Parsing alone does not grant access."""
    if len(raw) > 16 * 1024 * 1024:
        raise MinuteReadError("catalog_invalid")
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
        if sorted(reader.fieldnames or []) != sorted(f.name for f in fields(CatalogEntry)):
            raise ValueError
        entries = []
        for row in reader:
            if None in row or not all(row.values()):
                raise ValueError
            entries.append(CatalogEntry(
                source=row["source"], code=row["code"], kind=row["kind"],
                date_from=dt.date.fromisoformat(row["date_from"]),
                date_to=dt.date.fromisoformat(row["date_to"]), rel_path=row["rel_path"],
                sha256=row["sha256"], row_count=int(row["row_count"]),
                splice_segment=row["splice_segment"], generator=row["generator"],
            ))
    except (ValueError, csv.Error):
        raise MinuteReadError("catalog_invalid") from None
    return tuple(entries)


def _validate(entry: CatalogEntry) -> None:
    symbol, exchange = entry.code.split(".")
    hf = entry.source == "hf_1min"
    segment = "hf_1m" if hf else "vipdoc_1m"
    directory = "hf-1min" if hf else "tdx-min"
    generator, _, digest = entry.generator.partition(":")
    expected = f"{directory}/checked-v1/{exchange}/{symbol}.{entry.sha256}.parquet"
    raw_hf = hf and entry.rel_path == f"hf-1min/2022plus/{exchange}/{symbol}.parquet"
    if (entry.source not in ("hf_1min", "tdx_local")
            or entry.splice_segment != segment
            or generator != ("hf-checked-v1" if hf else "tdx-checked-v1")
            or not _SHA.fullmatch(digest) or not _SHA.fullmatch(entry.sha256)
            or not (entry.rel_path == expected or (raw_hf and digest == entry.sha256))
            or not dt.date(2022, 1, 1) <= entry.date_from <= entry.date_to
            or type(entry.row_count) is not int or not 0 < entry.row_count <= 2_000_000):
        raise MinuteReadError("catalog_invalid")


def _verified_bytes(root: Path, relative: str, digest: str, limit: int = _MAX_BYTES) -> bytes:
    path = root / relative
    try:
        if (not root.is_absolute() or root.as_posix().startswith("//")
                or not _SHA.fullmatch(digest) or not path.is_relative_to(root)
                or path.resolve(strict=True) != path):
            raise MinuteReadError("file_unsafe")
        found = path.stat()
        if not stat.S_ISREG(found.st_mode) or not 0 < found.st_size <= limit:
            raise MinuteReadError("file_unsafe")
        with path.open("rb") as stream:
            if not os.path.samestat(found, os.fstat(stream.fileno())):
                raise MinuteReadError("file_changed")
            data = stream.read(found.st_size + 1)
    except (OSError, RuntimeError):
        raise MinuteReadError("file_unavailable") from None
    if len(data) != found.st_size or hashlib.sha256(data).hexdigest() != digest:
        raise MinuteReadError("file_changed")
    return data


def _minute(stamp: dt.datetime, values: list[float]) -> Minute:
    o, h, low, c, v, amount = values
    if (not all(math.isfinite(n) for n in values)
            or not 0 < low <= min(o, c) <= max(o, c) <= h
            or amount < 0 or not 0 <= v <= 2**53 or v != int(v)):
        raise MinuteReadError("bar_invalid")
    return Minute(stamp, o, h, low, c, int(v), amount)


def verified_catalog(root: Path, relative: str, sha256: str) -> tuple[CatalogEntry, ...]:
    """Read the exact checked CSV bytes pinned by the operator."""
    return catalog_entries(_verified_bytes(root, relative, sha256, limit=16 * 1024 * 1024))


def file_stamp(path: Path) -> tuple[int, ...]:
    if path.resolve(strict=True) != path:
        raise MinuteReadError("file_unsafe")
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def verify_reference_file(root: Path, entry: CatalogEntry) -> tuple[int, ...]:
    """Registration verifies every row, including rows outside the splice."""
    if (entry.kind != "1m" or not re.fullmatch(r"[0-9]{6}\.(SH|SZ)", entry.code)
            or entry.code[:3] not in PREFIXES[entry.code[-2:]]):
        raise MinuteReadError("identity_invalid")
    _validate(entry)
    if effective_range(entry) is None:
        raise MinuteReadError("empty_segment")
    stamp = file_stamp(root / entry.rel_path)
    _decode(_verified_bytes(root, entry.rel_path, entry.sha256), entry, None)
    return stamp


def _decode(data: bytes, entry: CatalogEntry, day: dt.date | None) -> dict[int, Minute]:
    try:
        import pyarrow as pa  # type: ignore[import-not-found]
        from pyarrow import compute as pc
        from pyarrow import parquet as pq
    except ImportError:
        raise MinuteReadError("reader_unavailable") from None

    # Decode the same bytes that were hashed, never reopen the pathname.
    bars: dict[int, Minute] = {}
    with pq.ParquetFile(pa.BufferReader(data)) as file:
        schema = file.schema_arrow
        types = {
            "symbol": (pa.string(), pa.large_string()),
            "exchange": (pa.string(), pa.large_string()),
            "timestamp": (pa.timestamp("us", tz="Asia/Shanghai"),), "is_bj": (pa.bool_(),),
            "volume": (pa.int64(), pa.float64()),
            **{col: (pa.float64(),) for col in (*_PRICES, "turnover")},
        }
        if (file.metadata.num_rows != entry.row_count or sorted(schema.names) != sorted(types)
                or any(schema.field(k).type not in allowed for k, allowed in types.items())):
            raise MinuteReadError("schema_invalid")
        symbol, exchange = entry.code.split(".")
        target = (day - _EPOCH).days if day is not None else None
        previous = count = 0
        first = last = -1
        for batch in file.iter_batches(batch_size=16384, use_threads=False):
            if any(col.null_count for col in batch.columns):
                raise MinuteReadError("bar_invalid")
            for col, value in (("symbol", symbol), ("exchange", exchange), ("is_bj", False)):
                if not pc.all(pc.equal(batch.column(col), value)).as_py():
                    raise MinuteReadError("identity_invalid")
            if day is None:
                # Vector equivalent of _minute for a whole file, without materializing bars.
                o, h, low, c, v, amount = (
                    batch.column(k) for k in (*_PRICES, "volume", "turnover")
                )
                checks = [pc.is_finite(col) for col in (o, h, low, c, v, amount)]
                checks.extend((
                    pc.greater(low, 0), pc.less_equal(low, o), pc.less_equal(low, c),
                    pc.less_equal(o, h), pc.less_equal(c, h), pc.greater_equal(amount, 0),
                    pc.greater_equal(v, 0), pc.less_equal(v, 2**53),
                ))
                if pa.types.is_floating(v.type):
                    checks.append(pc.equal(v, pc.floor(v)))
                if not all(pc.all(check).as_py() for check in checks):
                    raise MinuteReadError("bar_invalid")
            for i, us in enumerate(batch.column("timestamp").cast(pa.int64()).to_pylist()):
                # All admitted dates are after 2021, when Shanghai is UTC+08 year-round.
                last, label = divmod(us // 60_000_000 + 480, 1440)
                if us <= previous or us % 60_000_000 or label not in _ALLOWED:
                    raise MinuteReadError("timestamp_invalid")
                previous = us
                if count == 0:
                    first = last
                count += 1
                if last == target and day is not None:
                    stamp = dt.datetime.combine(day, dt.time(*divmod(label, 60)), _SHANGHAI)
                    bars[label] = _minute(stamp, [
                        batch.column(k)[i].as_py() for k in (*_PRICES, "volume", "turnover")
                    ])
        if (count != entry.row_count or first != (entry.date_from - _EPOCH).days
                or last != (entry.date_to - _EPOCH).days):
            raise MinuteReadError("catalog_mismatch")
    return bars


def read_day(
    user_id: uuid.UUID, code: str, trade_date: dt.date, *, access: LocalMinutes | None = None,
) -> MinuteDay:
    """One source per stock-day. Absent or short days never imply a suspension."""
    if (access is None or not isinstance(user_id, uuid.UUID) or access.owner_id != user_id):
        raise MinuteReadError("access_denied")
    return _local_day(access.root, access.entries, code, trade_date)


def _local_day(
    root: Path, entries: tuple[CatalogEntry, ...], code: str, trade_date: dt.date,
) -> MinuteDay:
    """Internal to the owner gate and standalone on-machine viewer. Never expose as a route."""
    if (type(trade_date) is not dt.date or not isinstance(code, str)
            or not re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code)
            or code[:3] not in PREFIXES[code[-2:]]):
        raise MinuteReadError("query_invalid")
    expected = "hf_1min" if trade_date <= HF_END else "tdx_local"
    selected = None
    for entry in entries:
        if entry.code != code or entry.kind != "1m" or entry.source != expected:
            continue
        _validate(entry)
        span = effective_range(entry)
        if span and span[0] <= trade_date <= span[1]:
            if selected is not None:
                raise MinuteReadError("catalog_overlap")
            selected = entry
    bars = {}
    if selected is not None:
        raw = _verified_bytes(root, selected.rel_path, selected.sha256)
        try:
            bars = _decode(raw, selected, trade_date)
        except MinuteReadError:
            raise
        except (ValueError, OSError, OverflowError, TypeError, RuntimeError):
            raise MinuteReadError("file_invalid") from None
    missing = tuple(f"{n // 60:02}:{n % 60:02}" for n in _LABELS if n not in bars)
    return MinuteDay(
        code, trade_date, "missing" if not bars else "partial" if missing else "full",
        expected, expected if bars else None, tuple(bars.values()), missing,
    )
