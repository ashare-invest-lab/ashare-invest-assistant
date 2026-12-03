"""登记一份已核摘要的沪深 1m 历史参考目录；默认仅在客户端验文件。"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import astuple, dataclass
from datetime import date
from pathlib import Path

from app.ingest.minute_catalog import CatalogEntry, check_overlap
from app.marketdata.offline_minutes import (
    MinuteReadError,
    file_stamp,
    verified_catalog,
    verify_reference_file,
)

HF_CATALOG = "hf-1min/checked-v1/catalog.csv"
TDX_CATALOG = re.compile(
    r"tdx-min/checked-v1/batches/(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})/minute_file_catalog\.csv"
)
_SELECT = """
SELECT source, code, kind, date_from, date_to, rel_path, sha256, row_count,
       splice_segment, generator
FROM market.minute_file_catalog WHERE code = ANY(%s) AND kind = '1m'
"""
_INSERT = """
INSERT INTO market.minute_file_catalog
(source, code, kind, date_from, date_to, rel_path, sha256, row_count, splice_segment, generator)
VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
"""


@dataclass(frozen=True)
class VerifiedBatch:
    entries: tuple[CatalogEntry, ...]
    stamps: dict[Path, tuple[int, ...]]

    def check_files(self) -> None:
        if any(file_stamp(path) != stamp for path, stamp in self.stamps.items()):
            raise MinuteReadError("file_changed")


def additions(
    existing: Iterable[CatalogEntry], batch: Iterable[CatalogEntry],
) -> list[CatalogEntry]:
    """同主键须十列一致；同证券同粒度沿原项目 splice 有效区间判相交。"""
    # Inputs to this CLI are all 1m. Index by code to avoid a full-market quadratic scan.
    by_code: dict[str, dict[tuple[str, str, str], CatalogEntry]] = defaultdict(dict)
    for entry in existing:
        by_code[entry.code][entry.source, entry.kind, entry.rel_path] = entry
    result = []
    for entry in batch:
        known = by_code[entry.code]
        key = entry.source, entry.kind, entry.rel_path
        if key in known and known[key] != entry:
            raise MinuteReadError("key_conflict")
        try:
            check_overlap(known.values(), entry)
        except ValueError:
            raise MinuteReadError("segment_conflict") from None
        if key not in known:
            known[key] = entry
            result.append(entry)
    return result


def verified_batch(root: Path, catalog: str, sha256: str, source: str) -> VerifiedBatch:
    bounds = None
    if source == "tdx_local":
        match = TDX_CATALOG.fullmatch(catalog)
        if match is None:
            raise MinuteReadError("catalog_path")
        bounds = tuple(date.fromisoformat(s) for s in match.groups())
    elif source != "hf_1min" or catalog != HF_CATALOG:
        raise MinuteReadError("catalog_path")
    if not root.is_absolute() or root.as_posix().startswith("//"):
        raise MinuteReadError("file_unsafe")
    stamps = {root / catalog: file_stamp(root / catalog)}
    entries = verified_catalog(root, catalog, sha256)
    if not entries or any(e.source != source for e in entries):
        raise MinuteReadError("catalog_source")
    for entry in additions((), entries):
        if bounds and not bounds[0] <= entry.date_from <= entry.date_to <= bounds[1]:
            raise MinuteReadError("catalog_dates")
        # Validate the catalog-supplied path before accessing even its file metadata.
        stamps[root / entry.rel_path] = verify_reference_file(root, entry)
    batch = VerifiedBatch(entries, stamps)
    batch.check_files()
    return batch


def register(batch: VerifiedBatch, url: str) -> int:
    import psycopg

    from app.cli.tb143_day_load import to_psycopg_dsn

    with psycopg.connect(to_psycopg_dsn(url)) as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        cur.execute("SET LOCAL lock_timeout = '15s'")
        # This mode only needs INSERT. It conflicts with the legacy loader's
        # SHARE ROW EXCLUSIVE lock. Cooperating new registrations share a transaction mutex.
        cur.execute("LOCK TABLE market.minute_file_catalog IN ROW EXCLUSIVE MODE")
        cur.execute("SELECT pg_advisory_xact_lock(143, 36)")
        codes = sorted({entry.code for entry in batch.entries})
        cur.execute(_SELECT, (codes,))
        pending = additions((CatalogEntry(*row) for row in cur), batch.entries)
        batch.check_files()
        if pending:
            cur.executemany(_INSERT, [astuple(entry) for entry in pending])
    return len(pending)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--source", required=True, choices=("hf_1min", "tdx_local"))
    parser.add_argument("--catalog", required=True, help="根内 checked-v1 清单相对路径")
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--apply", action="store_true", help="重新验文件并通过 DATABASE_URL 登记")
    args = parser.parse_args(argv)
    try:
        batch = verified_batch(args.data_root, args.catalog, args.catalog_sha256, args.source)
        size = len(batch.entries)
        if not args.apply:
            print(f"PREVIEW candidates={size} database_checked=0")
            return 0
        inserted = register(batch, os.environ.get("DATABASE_URL", ""))
    except MinuteReadError as exc:
        print(f"REFUSED {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 -- no raw paths, SQL parameters or DSNs in output
        print(f"REFUSED {type(exc).__name__}", file=sys.stderr)
        return 1
    print(f"COMMITTED candidates={size} inserted={inserted} skipped={size-inserted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
