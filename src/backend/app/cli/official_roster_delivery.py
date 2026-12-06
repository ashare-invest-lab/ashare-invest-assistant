"""Opt-in post-close delivery from the existing master-bootstrap service."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from collections.abc import Callable

from sqlalchemy.exc import SQLAlchemyError

from app.common.errors import AppError
from app.config import Settings, get_settings
from app.master import roster_publish, sources
from app.master.public_sources import BEIJING, snapshot_time
from app.workers.jobs import _roster_slots


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def run_scheduled(
    settings: Settings, *, now: roster_publish.Clock, get: Callable[[], sources.PublicGet],
) -> tuple[dt.date | None, dict[str, str]]:
    stamp = now()
    if stamp.utcoffset() is None:
        raise ValueError("time_zone_required")
    slots = _roster_slots(settings, stamp.astimezone(BEIJING))
    if not slots:
        return None, {}
    day = dt.date.fromisoformat(slots[0][2]["trade_date"])
    if stamp < snapshot_time(day):
        return None, {}
    if settings.master_snapshot_path is None or not settings.master_snapshot_path.is_dir():
        raise RuntimeError("master_snapshot_mount_unavailable")
    return day, roster_publish.publish(settings.master_snapshot_path, day, now=now, get=get)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli.official_roster_delivery")
    parser.add_argument("--confirm-network-fetch", action="store_true")
    args = parser.parse_args(argv)
    if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS") or not args.confirm_network_fetch:
        print("official_roster_delivery: network fetch not authorized")
        return 4
    try:
        day, results = run_scheduled(get_settings(), now=_now, get=sources.official_getter)
    except (AppError, OSError, RuntimeError, SQLAlchemyError, ValueError) as exc:
        print(f"official_roster_delivery: schedule or volume unavailable ({type(exc).__name__})")
        return 1
    print(json.dumps({"trade_date": day.isoformat() if day else None, "sources": results}))
    return int(any(status not in {"published", "existing"} for status in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
