"""离线把通达信 .lc1 转为 Parquet 和目录 CSV；默认 dry-run，不访问数据库或网络。"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from app.ingest.minute_catalog import PREFIXES, validate_rel_path
from app.ingest.tdx_local import (
    TdxBar,
    TdxRefused,
    file_sha256,
    kind_dirs,
    parse_lc_bytes,
    unit_suspect,
)

SOURCE = "tdx_local"
GENERATOR = "app.cli.tdx_parquet:v1"
CATALOG_COLUMNS = (
    "source",
    "code",
    "kind",
    "date_from",
    "date_to",
    "rel_path",
    "sha256",
    "row_count",
    "splice_segment",
    "generator",
    "registered_at",
)
SCHEMA = pa.schema(
    [
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("exchange", pa.string(), nullable=False),
        pa.field("timestamp", pa.timestamp("us", tz="Asia/Shanghai"), nullable=False),
        pa.field("open", pa.float64(), nullable=False),
        pa.field("high", pa.float64(), nullable=False),
        pa.field("low", pa.float64(), nullable=False),
        pa.field("close", pa.float64(), nullable=False),
        pa.field("volume", pa.float64(), nullable=False),
        pa.field("turnover", pa.float64(), nullable=False),
        pa.field("is_bj", pa.bool_(), nullable=False),
    ],
    metadata={"source": SOURCE},
)
_NAME = re.compile(r"^(sh|sz)([0-9]{6})\.lc1$", re.IGNORECASE)


class OutputConflictError(Exception):
    pass


@dataclass(frozen=True)
class CatalogRow:
    source: str
    code: str
    kind: str
    date_from: str
    date_to: str
    rel_path: str
    sha256: str
    row_count: int
    splice_segment: str
    generator: str
    registered_at: str


@dataclass
class ConvertReport:
    mode: str
    status: str
    counts: Counter[str]
    catalog: list[CatalogRow]


@dataclass
class PreviousCatalog:
    text: str
    rows: dict[tuple[str, str, str, str], CatalogRow]


def _catalog_key(row: CatalogRow) -> tuple[str, str, str, str]:
    return row.source, row.code, row.kind, row.rel_path


def _read_previous_catalog(path: Path) -> PreviousCatalog | None:
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if reader.fieldnames != list(CATALOG_COLUMNS):
        raise ValueError("catalog_columns_invalid")
    rows: dict[tuple[str, str, str, str], CatalogRow] = {}
    for raw in reader:
        row = CatalogRow(
            source=raw["source"],
            code=raw["code"],
            kind=raw["kind"],
            date_from=raw["date_from"],
            date_to=raw["date_to"],
            rel_path=raw["rel_path"],
            sha256=raw["sha256"],
            row_count=int(raw["row_count"]),
            splice_segment=raw["splice_segment"],
            generator=raw["generator"],
            registered_at=raw["registered_at"],
        )
        key = _catalog_key(row)
        if key in rows:
            raise ValueError("catalog_duplicate_key")
        rows[key] = row
    return PreviousCatalog(text=text, rows=rows)


def _merged_catalog(
    previous: PreviousCatalog | None, rows: Sequence[CatalogRow]
) -> tuple[bytes, int]:
    if previous is None:
        return _catalog_csv(rows), len(rows)
    added: list[CatalogRow] = []
    for row in rows:
        old = previous.rows.get(_catalog_key(row))
        if old is not None:
            if old.sha256 != row.sha256:
                raise OutputConflictError
            continue
        added.append(row)
    if not added:
        return previous.text.encode("utf-8"), 0
    if previous.text and not previous.text.endswith("\n"):
        raise ValueError("catalog_missing_final_newline")
    suffix = b"".join(_catalog_csv([row]).split(b"\n", 1)[1] for row in added)
    return previous.text.encode("utf-8") + suffix, len(added)


def _parquet_bytes(code: str, exchange: str, bars: Sequence[TdxBar]) -> bytes:
    symbol = code.split(".", 1)[0]
    timestamps = [bar.ts for bar in bars]
    if any(ts is None for ts in timestamps):
        raise ValueError("minute_timestamp_missing")
    columns = [
        pa.array([symbol] * len(bars), type=pa.string()),
        pa.array([exchange] * len(bars), type=pa.string()),
        pa.array(timestamps, type=SCHEMA.field("timestamp").type),
        *[
            pa.array([float(getattr(bar, name)) for bar in bars], type=pa.float64())
            for name in ("open", "high", "low", "close", "volume")
        ],
        pa.array([float(bar.amount) for bar in bars], type=pa.float64()),
        pa.array([False] * len(bars), type=pa.bool_()),
    ]
    table = pa.Table.from_arrays(columns, schema=SCHEMA)
    sink = pa.BufferOutputStream()
    pq.write_table(
        table,
        sink,
        compression="snappy",
        version="2.6",
        use_dictionary=False,
        write_statistics=True,
    )
    return bytes(sink.getvalue().to_pybytes())


def _catalog_csv(rows: Sequence[CatalogRow]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CATALOG_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(asdict(row) for row in rows)
    return output.getvalue().encode("utf-8")


def _atomic_write(path: Path, content: bytes, *, allow_update: bool = False) -> bool:
    if path.exists():
        if file_sha256(path) == hashlib.sha256(content).hexdigest():
            return False
        if not allow_update:
            raise OutputConflictError
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    created = False
    try:
        with temporary.open("xb") as stream:
            created = True
            stream.write(content)
        os.replace(temporary, path)
    finally:
        if created:
            temporary.unlink(missing_ok=True)
    return True


def _outside_root(root: Path, *paths: Path) -> None:
    resolved = root.resolve()
    for path in paths:
        target = path.resolve()
        if target == resolved or target.is_relative_to(resolved):
            raise ValueError("output_inside_input_root")


def convert(
    root: Path,
    out: Path,
    catalog: Path,
    *,
    apply: bool,
    registered_at: dt.datetime,
    start: dt.date | None = None,
    until: dt.date | None = None,
) -> ConvertReport:
    if registered_at.utcoffset() is None:
        raise ValueError("registered_at_must_be_timezone_aware")
    if start is not None and until is not None and start > until:
        raise ValueError("date_window_inverted")
    _outside_root(root, out, catalog)
    previous = _read_previous_catalog(catalog) if apply else None
    registered = registered_at.astimezone(dt.UTC).isoformat(timespec="microseconds")
    counts: Counter[str] = Counter()
    rows: list[CatalogRow] = []
    for exchange, directory in kind_dirs(root, "lc1").items():
        for source_path in sorted(directory.iterdir(), key=lambda path: path.name):
            if not source_path.is_file() or source_path.suffix.lower() != ".lc1":
                counts["skipped:not_target_file"] += 1
                continue
            match = _NAME.fullmatch(source_path.name)
            if match is None or match.group(1).lower() != exchange:
                counts["skipped:name_invalid"] += 1
                continue
            symbol = match.group(2)
            if symbol[:3] not in PREFIXES[exchange.upper()]:
                counts["skipped:prefix"] += 1
                continue
            counts["files_seen"] += 1
            code = f"{symbol}.{exchange.upper()}"
            parsed = parse_lc_bytes(code, source_path.read_bytes(), "lc1", quantize_amount=False)
            counts.update(
                {f"record_rejected:{key}": value for key, value in parsed.rejected.items()}
            )
            if parsed.file_rejected:
                for reason in parsed.rejected:
                    counts[f"file_rejected:{reason}"] += 1
                continue
            if unit_suspect(parsed.bars):
                counts["file_rejected:unit_suspect"] += 1
                continue
            if not parsed.bars:
                counts["skipped:empty"] += 1
                continue
            bars = [
                bar
                for bar in parsed.bars
                if (start is None or bar.trade_date >= start)
                and (until is None or bar.trade_date <= until)
            ]
            if not bars:
                counts["skipped:out_of_window"] += 1
                continue
            content = _parquet_bytes(code, exchange.upper(), bars)
            rel_path = validate_rel_path(f"tdx-local/1m/{exchange.upper()}/{symbol}.parquet")
            row = CatalogRow(
                source=SOURCE,
                code=code,
                kind="1m",
                date_from=bars[0].trade_date.isoformat(),
                date_to=bars[-1].trade_date.isoformat(),
                rel_path=rel_path,
                sha256=hashlib.sha256(content).hexdigest(),
                row_count=len(bars),
                splice_segment="vipdoc_1m",
                generator=GENERATOR,
                registered_at=registered,
            )
            old = previous.rows.get(_catalog_key(row)) if previous is not None else None
            if old is not None and old.sha256 == row.sha256:
                row = replace(row, registered_at=old.registered_at)
            counts["files_planned"] += 1
            counts["rows_planned"] += row.row_count
            if apply:
                try:
                    written = _atomic_write(out / rel_path, content)
                except OutputConflictError:
                    counts["conflict"] += 1
                    counts["conflict:parquet"] += 1
                    continue
                if written:
                    counts["files_written"] += 1
                    counts["rows_written"] += row.row_count
                else:
                    counts["files_unchanged"] += 1
            rows.append(row)
    if apply:
        try:
            catalog_content, added = _merged_catalog(previous, rows)
        except OutputConflictError:
            counts["conflict"] += 1
            counts["conflict:catalog"] += 1
        else:
            catalog_written = _atomic_write(catalog, catalog_content, allow_update=True)
            counts["catalog_written" if catalog_written else "catalog_unchanged"] += 1
            counts["catalog_added"] = added
    status = (
        "partial"
        if any(key.startswith("file_rejected:") for key in counts) or counts["conflict"]
        else "ok"
    )
    return ConvertReport("apply" if apply else "dry-run", status, counts, rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="通达信 vipdoc 根目录，只读")
    parser.add_argument("--out", type=Path, required=True, help="Parquet 输出根目录")
    parser.add_argument("--catalog", type=Path, required=True, help="目录 CSV 输出路径")
    parser.add_argument("--from", dest="start", type=dt.date.fromisoformat, help="首个交易日（含）")
    parser.add_argument("--until", type=dt.date.fromisoformat, help="最后交易日（含）")
    parser.add_argument("--apply", action="store_true", help="实际写文件；默认只规划和校验")
    args = parser.parse_args(argv)
    try:
        report = convert(
            args.root,
            args.out,
            args.catalog,
            apply=args.apply,
            registered_at=dt.datetime.now(dt.UTC),
            start=args.start,
            until=args.until,
        )
    except (TdxRefused, ValueError, OSError, pa.ArrowException) as exc:
        print(f"refused={exc}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "source": SOURCE,
                "mode": report.mode,
                "status": report.status,
                "counts": dict(sorted(report.counts.items())),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 1 if report.status == "partial" else 0


if __name__ == "__main__":
    raise SystemExit(main())
