"""Package an approved CSI 300 .day file for the browser's local history reader.

Only the exchange calendar and the digest-pinned Shanghai index file are used.
Prices are stored in hundredths of a point. Registration marks package creation.
"""

from __future__ import annotations

import argparse
import gzip
import re
from datetime import UTC, date, datetime
from pathlib import Path

import tdx_day_reference as ref

CODE = "000300.SH"
SOURCE = Path("sh/lday/sh000300.day")
AREA = Path("tdx-index/checked-v1")


def build(
    vipdoc: Path, data_root: Path, source_sha: str, start: date, through: date
) -> dict:
    if not ref.plain(vipdoc).is_dir() or not ref.plain(data_root).is_dir():
        raise ref.Refused("invalid_root")
    out = ref.plain(data_root / AREA)
    if out.is_relative_to(vipdoc) or vipdoc.is_relative_to(out):
        raise ref.Refused("overlap_roots")
    sessions, calendar_sha = ref.calendar(start, through)
    if len(sessions) > 125:
        raise ref.Refused("too_many_days")

    source_path = ref.plain(vipdoc / SOURCE)
    if source_path.stat().st_size > 1 << 20:
        raise ref.Refused("source_size")
    raw = ref.read(source_path)
    if not re.fullmatch(r"[a-f0-9]{64}", source_sha) or ref.sha(raw) != source_sha:
        raise ref.Refused("source_mismatch")
    parsed = ref.tdx_local.parse_day_bytes(CODE, raw)
    if parsed.rejected or parsed.file_rejected:
        raise ref.Refused("invalid_daily_bar")
    dates = [bar.trade_date for bar in parsed.bars]
    if dates != sorted(set(dates)):
        raise ref.Refused("date_order")

    days = list(sessions.values())
    positions = {day: i for i, day in enumerate(days)}
    bars = []
    for bar in parsed.bars:
        if start <= bar.trade_date <= through:
            day = bar.trade_date.isoformat()
            if day not in positions:
                raise ref.Refused("off_calendar_bar")
            prices = (bar.open, bar.high, bar.low, bar.close)
            bars.append(
                [
                    positions[day],
                    *(int(price * ref.tdx_local.DAY_PRICE_DIVISOR) for price in prices),
                ]
            )
    if not bars:
        raise ref.Refused("empty_series")

    registered_at = (
        datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    )
    document = {
        "schema": "tdx-index-price-v1",
        "source": "tdx_local",
        "usage": "historical_reference_only",
        "unit": "points",
        "code": CODE,
        "source_sha256": source_sha,
        "calendar_sha256": calendar_sha,
        "registered_at": registered_at,
        "dates": days,
        "bars": bars,
    }
    pack = gzip.compress(ref.json_text(document).encode("ascii"), mtime=0)
    digest = ref.sha(pack)
    path = out / f"{digest}.json.gz"
    ref.publish(path, pack)
    return {
        "path": str(path),
        "sha256": digest,
        "sessions": len(days),
        "bars": len(bars),
        "through": days[-1],
        "latest": days[bars[-1][0]],
        "registered_at": registered_at,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vipdoc", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    try:
        result = build(
            args.vipdoc, args.data_root, args.source_sha, args.start, args.through
        )
    except ref.Refused as exc:
        print(ref.json_text({"refused": str(exc)}))
        return 2
    except (OSError, ValueError):
        print('{"refused":"file_or_calendar_error"}')
        return 2
    print(ref.json_text(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
