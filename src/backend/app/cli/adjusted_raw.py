"""Capture one authorised HFQ page or JNFH package through the ingest service."""

from __future__ import annotations

import argparse
import datetime as dt
from collections.abc import Callable

from sqlalchemy import Engine

from app.config import Settings
from app.db.engine import engine_for
from app.ingest import adjusted_raw, egress, runtime
from app.ingest.core import IngestCore
from app.workers import ingest


def _clock() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def main(
    argv: list[str], *, engine: Engine | None = None, settings: Settings | None = None,
    clock: Callable[[], dt.datetime] | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="adjusted-raw", allow_abbrev=False)
    parser.add_argument("kind", choices=("hfq", "jnfh"))
    parser.add_argument("--code", required=True)
    parser.add_argument("--start", type=dt.date.fromisoformat)
    parser.add_argument("--end", type=dt.date.fromisoformat)
    args, unknown = parser.parse_known_args(argv)
    try:
        cfg = settings if settings is not None else Settings(_env_file=None)
        if unknown or cfg.daily_bars_source != "mairui":
            raise adjusted_raw.RefusedError("arguments_or_source_unavailable")
        if engine is None:
            if (
                ingest.legacy_licence_present() or ingest.master_key_present()
                or cfg.database_url is None
            ):
                raise adjusted_raw.RefusedError("ingest_environment_unavailable")
            egress.install_guard()
            ingest._probe_halt_directory()
            engine = engine_for(cfg.database_url.get_secret_value(), profile="ingest")
        core = runtime.get_ingest_core() or IngestCore(
            cfg=cfg.business.ingest.licences, engine=engine
        )
        receipt, count, sha = adjusted_raw.capture(
            engine, core, args.code, args.kind, args.start, args.end,
            clock or _clock,
        )
        print(f"dataset={args.kind} raw_receipt={receipt} verified={count} sha256={sha}")
        return 0
    except adjusted_raw.RefusedError as exc:
        print(f"refused={exc}")
    except egress.EgressDenied as exc:
        print(f"refused={exc.code}")
    except Exception:  # noqa: BLE001 - do not print upstream, DB or vault diagnostics
        print("refused=adjusted_capture_failed")
    return 1
