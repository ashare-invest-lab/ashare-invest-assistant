"""Operate the same sector collection pass as the existing ingest worker."""

from __future__ import annotations

import argparse
import datetime as dt
import sys

from sqlalchemy.exc import SQLAlchemyError

from app.config import ConfigError, get_settings
from app.db.engine import engine_for
from app.ingest import egress, sector_close
from app.ingest.core import IngestCore
from app.ingest.daily_lists import DailyHaltError
from app.marketdata import sector_fund_flows


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="盘后行业与概念资金收件", allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--run-one", action="store_true", help="按现有授权执行一次维护，最多一请求")
    mode.add_argument("--replay-day", type=dt.date.fromisoformat, help="仅重新投影该日已有回执")
    args = parser.parse_args(argv)
    if not args.run_one and args.replay_day is None:
        update_time = sector_fund_flows.VENDOR_UPDATE_TIME
        print(f"预演：上海开市日 {update_time:%H:%M} 起，行业和概念各最多一次。")
        return 0
    try:
        settings = get_settings()
        if settings.database_url is None:
            raise DailyHaltError("missing_database")
        engine = engine_for(settings.database_url.get_secret_value(), profile="ingest")
        if args.replay_day is not None:
            states = sector_close.replay_received(engine, args.replay_day, _now())
            for kind, state in states.items():
                print(f"{kind} {state}")
            return 0 if all(state in {"done", "recorded"} for state in states.values()) else 1
        else:
            egress.install_guard()
            core = IngestCore(settings.business.ingest.licences, engine=engine)
            state = sector_close.tick(engine, core, clock=_now)
            print(state)
            if state not in {"recorded", "no_work"}:
                return 1
    except (ConfigError, DailyHaltError, SQLAlchemyError, egress.EgressDenied, ValueError):
        print("板块资金操作未完成，请核对收件、暂停状态和授权。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
