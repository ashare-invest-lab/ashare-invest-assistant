"""Opt-in, offline v2. Supply an approved v1 pack and UTF-8 trade_date,code CSV.

Use PYTHONPATH=src/backend and absolute paths. Keep the original materials.
Preview first, then --apply the previewed SHA-256. No licence or finality asserted.
"""

import argparse
import csv
import gzip
import io
import json
import re
import zlib
from collections import Counter
from datetime import date
from pathlib import Path

import tdx_reference_export as v1
from tdx_reference_export import ref, require

BJ = re.compile(r"920[0-9]{3}\.BJ")


def read(path, limit, expected=None):
    require(ref.plain(path).is_file(), "missing_file")
    info = path.stat()
    require(info.st_nlink == 1 and info.st_size <= limit, "unsafe_file")
    raw = ref.read(path)
    require(len(raw) <= limit and (expected is None or ref.sha(raw) == expected), "digest")
    return raw


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate_key")
    return obj


def base_book(pack):
    with gzip.GzipFile(fileobj=io.BytesIO(pack)) as stream:
        raw = stream.read(v1.MAX_JSON + 1)
    require(len(raw) <= v1.MAX_JSON, "size")
    book = json.loads(raw, object_pairs_hook=unique)
    require(
        set(book) == {"schema", "usage", "source", "adjustment", "snapshot_sha256", "dates", "symbols"}
        and book["schema"] == "tdx-price-v1"
        and all(book[k] == v1.STATIC[k] for k in ("usage", "source", "adjustment"))
        and v1.DIGEST.fullmatch(book["snapshot_sha256"])
        and int(book["snapshot_sha256"], 16),
        "base_schema",
    )
    dates, symbols = book["dates"], book["symbols"]
    require(isinstance(dates, list) and 0 < len(dates) <= 125, "base_dates")
    days, calendar = ref.calendar(date.fromisoformat(dates[0]), date.fromisoformat(dates[-1]))
    require(dates == list(days.values()), "base_calendar")
    require(isinstance(symbols, dict) and 0 < len(symbols) <= 7000, "base_symbols")
    for code, rows in symbols.items():
        require(re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code), "base_code")
        require(isinstance(rows, list) and 0 < len(rows) <= len(dates), "base_rows")
        prev = -1
        for row in rows:
            require(isinstance(row, list) and len(row) == 5 and all(type(x) is int for x in row), "row")
            i, o, h, lo, c = row
            require(prev < i < len(dates) and 0 < lo <= min(o, c) <= max(o, c) <= h <= 0xFFFFFFFF, "price")
            prev = i
    return book, days, calendar


def approvals(raw, days):
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    require(next(reader, None) == ["trade_date", "code"], "columns")
    numbers = {d: n for n, d in days.items()}
    by_code = {}
    for d, code in reader:
        require(BJ.fullmatch(code) and d in numbers, "approval")
        approved = by_code.setdefault(code, {})
        require(numbers[d] not in approved, "duplicate_approval")
        approved[numbers[d]] = d
    require(by_code, "empty_list")
    return by_code


def build(base_pack, base_sha, vipdoc, whitelist, whitelist_sha, output, apply=None):
    require(v1.DIGEST.fullmatch(base_sha) and v1.DIGEST.fullmatch(whitelist_sha), "missing_digest")
    require(ref.plain(vipdoc).is_dir() and not ref.plain(output).is_relative_to(vipdoc), "paths")
    folder = ref.plain(vipdoc / "bj" / "lday")
    require(folder.is_dir(), "missing_bj_folder")
    book, days, calendar = base_book(read(base_pack, v1.MAX_PACK, base_sha))
    pool = approvals(read(whitelist, 4 << 20, whitelist_sha), days)
    index = {d: i for i, d in enumerate(book["dates"])}
    files, issues = {}, Counter()
    entries = accepted = 0
    for code, allowed in sorted(pool.items()):
        raw = read(folder / ("bj" + code[:6] + ".day"), 1 << 20)
        files[code] = dict(sha256=ref.sha(raw), days=sorted(index[d] for d in allowed.values()))
        rows, errors = ref.decode(code, raw, allowed, min(allowed), max(allowed))
        if "closed_or_invalid_date" in errors:
            errors["outside_approved_days"] = errors.pop("closed_or_invalid_date")
        issues.update(errors)
        # Volume and amount are consistency checks only. Do not publish them.
        if rows:
            book["symbols"][code] = [[index[r[1]], *r[2:6]] for r in rows]
            entries += len(rows)
            accepted += 1
    require(entries and len(book["symbols"]) <= 7000, "coverage")
    book.update(schema="tdx-price-v2", bj=dict(
        base_sha256=base_sha, whitelist_sha256=whitelist_sha, calendar_sha256=calendar,
        generator_sha256=ref.sha(Path(__file__).read_bytes()),
        reference_sha256=ref.sha(Path(ref.__file__).read_bytes()),
        decoder_sha256=ref.sha(Path(ref.tdx_local.__file__).read_bytes()),
        files=files,
    ))
    payload = v1.encode(book)
    require(len(payload) <= v1.MAX_JSON, "json_size")
    stream = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as f:
        f.write(payload)
    pack = stream.getvalue()
    require(len(pack) <= v1.MAX_PACK, "pack_size")
    digest = ref.sha(pack)
    written = False
    if apply is not None:
        require(apply == digest, "preview_changed")
        written = ref.publish(output / (digest + ".json.gz"), pack)
    approved = sum(map(len, pool.values()))
    return dict(sha256=digest, bytes=len(pack), written=written, dates=len(index),
                bj_files=len(files), bj_with_prices=accepted, bj_approved=approved,
                bj_prices=entries, bj_missing=approved - entries, issues=dict(issues))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base-pack", "vipdoc", "whitelist", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("base-sha", "whitelist-sha"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--apply", help="exact SHA-256 from preview")
    opts = parser.parse_args()
    try:
        result = build(**vars(opts))
    except ref.Refused as exc:
        print(ref.json_text({"refused": str(exc)}))
        return 2
    except (ValueError, TypeError, KeyError, RuntimeError, OSError, EOFError, csv.Error, zlib.error):
        print('{"refused":"invalid_input_or_output"}')
        return 2
    print(ref.json_text(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
