"""Capture one authorised security's income statement using the ingest service identity."""

from __future__ import annotations

import argparse
import datetime as dt
from collections.abc import Callable
from typing import cast

from sqlalchemy import Engine

from app.config import Settings
from app.db.engine import engine_for
from app.ingest import egress, income_statement_raw, runtime
from app.ingest.core import IngestCore
from app.marketdata.financial_report_receipts import DatasetKind
from app.workers import ingest


def _clock() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _line(captured: income_statement_raw.Captured) -> str:
    """One captured security, in the words the single-code command has always used."""
    return (
        f"source=mairui dataset={income_statement_raw.DATASET} code={captured.code} "
        f"batch_id={'-' if captured.batch_id is None else captured.batch_id} "
        f"receipt_id={'-' if captured.receipt_id is None else captured.receipt_id} "
        f"requested_at={captured.requested_at.isoformat()} "
        f"received_at={captured.received_at.isoformat()} "
        f"inserted={captured.inserted} revised={captured.revised} "
        f"unchanged={captured.unchanged} sha256={captured.sha256}"
    )


def _batch(
    engine: Engine, core: IngestCore, listed: str, moment: Callable[[], dt.datetime],
    *, dataset_kind: DatasetKind,
) -> int:
    """capture --codes C1,C2,...: one line per requested security, refusals named."""
    codes = [code.strip() for code in listed.split(",") if code.strip()]
    stopped: income_statement_raw.IncomeStatementError | None = None
    try:
        outcomes = income_statement_raw.capture_income_statements(
            engine, core, codes, moment, dataset_kind=dataset_kind,
        )
    except income_statement_raw.BatchStoppedError as exc:
        # What the batch captured before the stop is still reported, then the refusal.
        outcomes, stopped = exc.outcomes, exc
    refused = 0
    for outcome in outcomes:
        if outcome.captured is None:
            refused += 1
            shown = "".join(f" {name}={value}" for name, value in outcome.shown)
            print(
                f"source=mairui dataset={income_statement_raw.DATASET} code={outcome.code} "
                f"refused={outcome.refused}{shown}"
            )
        else:
            print(_line(outcome.captured))
    if stopped is not None:
        raise stopped
    return 1 if refused else 0


def main(
    argv: list[str],
    *,
    engine: Engine | None = None,
    settings: Settings | None = None,
    clock: Callable[[], dt.datetime] | None = None,
) -> int:
    """``capture --code CODE`` or ``capture --codes C1,C2,...``.

    The arguments name securities; they can grant nothing.
    """
    parser = argparse.ArgumentParser(prog="income-statement-raw", allow_abbrev=False)
    parser.add_argument("action", choices=("capture",))
    parser.add_argument("--dataset", choices=("income", "balance", "cashflow", "capital"),
                        default="income")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--code")
    target.add_argument("--codes")
    args, unknown = parser.parse_known_args(argv)
    moment = clock or _clock
    dataset_kind = cast(DatasetKind, args.dataset)
    try:
        if unknown:
            raise income_statement_raw.IncomeStatementError(
                "income_statement_argument_not_accepted"
            )
        cfg = settings if settings is not None else Settings(_env_file=None)
        if engine is None:
            if (
                ingest.legacy_licence_present()
                or ingest.master_key_present()
                or cfg.database_url is None
            ):
                raise income_statement_raw.IncomeStatementError("ingest_environment_unavailable")
            egress.install_guard()
            ingest._probe_halt_directory()
            engine = engine_for(cfg.database_url.get_secret_value(), profile="ingest")
        core = runtime.get_ingest_core() or IngestCore(
            cfg=cfg.business.ingest.licences, engine=engine
        )
        if args.codes is not None:
            return _batch(engine, core, args.codes, moment, dataset_kind=dataset_kind)
        if args.code is None:
            # Unreachable: the group above requires one of the two.
            raise income_statement_raw.IncomeStatementError(
                "income_statement_argument_not_accepted"
            )
        captured = income_statement_raw.capture_income_statement(
            engine, core, args.code, moment, dataset_kind=dataset_kind,
        )
        print(_line(captured))
        return 0
    except income_statement_raw.IncomeStatementError as exc:
        shown = "".join(f" {name}={value}" for name, value in exc.shown.items())
        print(f"refused={exc.reason}{shown}")
    except egress.EgressDenied as exc:
        print(f"refused={exc.code}")
    except Exception:  # noqa: BLE001 - keep vault, DB, and upstream text off operator output
        print("refused=income_statement_capture_failed")
    return 1
