"""Capture or read one approved F21 raw response using the ingest service identity."""

from __future__ import annotations

import argparse
import datetime as dt
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine

from app.cli.daily_bars_bj import _write_capture
from app.config import Settings
from app.db.engine import engine_for
from app.ingest import egress, fund_flow_raw, runtime
from app.ingest.core import IngestCore
from app.workers import ingest


def main(
    argv: list[str],
    *,
    engine: Engine | None = None,
    settings: Settings | None = None,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
) -> int:
    parser = argparse.ArgumentParser(prog="fund-flow-raw", allow_abbrev=False)
    parser.add_argument("action", choices=("capture", "read"))
    parser.add_argument("--code", required=True)
    parser.add_argument(
        "--output", type=Path, help="write original bytes to a new private file (read only)"
    )
    args = parser.parse_args(argv)
    try:
        if args.output and args.action != "read":
            raise fund_flow_raw.FundFlowError("output_requires_read")
        cfg = settings if settings is not None else Settings(_env_file=None)
        if engine is None:
            if (
                ingest.legacy_licence_present()
                or ingest.master_key_present()
                or cfg.database_url is None
            ):
                raise fund_flow_raw.FundFlowError("ingest_environment_unavailable")
            if args.action == "capture":
                egress.install_guard()
                ingest._probe_halt_directory()
            engine = engine_for(cfg.database_url.get_secret_value(), profile="ingest")
        receipt: fund_flow_raw.Receipt | None
        if args.action == "capture":
            core = runtime.get_ingest_core() or IngestCore(
                cfg=cfg.business.ingest.licences, engine=engine
            )
            receipt = fund_flow_raw.fetch_fund_flow(engine, core, args.code, clock)
        else:
            grant = fund_flow_raw.scope()
            with engine.connect() as conn:
                receipt = fund_flow_raw.read_receipt(conn, grant, args.code, clock())
            if receipt is None:
                raise fund_flow_raw.FundFlowError("fund_flow_raw_missing")
            if args.output:
                _write_capture(args.output, receipt.raw)
        req = receipt.request
        print(
            f"source={req['source']} dataset={req['dataset']} code={req['code']} "
            f"start={req['start']} end={req['end']} "
            f"requested_at={receipt.requested_at.isoformat()} "
            f"raw_id={receipt.id} received_at={receipt.received_at.isoformat()} "
            f"sha256={receipt.sha256}"
        )
        return 0
    except fund_flow_raw.FundFlowError as exc:
        print(f"refused={exc}")
    except egress.EgressDenied as exc:
        print(f"refused={exc.code}")
    except Exception:  # noqa: BLE001 - keep vault, DB, and upstream text off operator output
        print("refused=fund_flow_capture_or_read_failed")
    return 1
