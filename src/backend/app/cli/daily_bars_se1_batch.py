"""One bounded, synchronous recovery of the original 11-30 daily-bar scope."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import stat
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from functools import partial
from pathlib import Path

from sqlalchemy import Connection, Engine, select

from app.cli import daily_bars_se1 as se1
from app.cli.daily_bars_se1 import Receipt, Se1RefusedError, StopPaths
from app.common.errors import AppError
from app.config import Settings
from app.db.tables.market import daily_bars as bars_table
from app.ingest import daily_bars, daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars_consumer import _halted
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_bars_outbox import valid_grant
from app.marketdata.daily_finality import is_final_daily_bar

TAG = "se1b-1130"
MAX_CALLS = 5
LEGACY_FILES = (se1.SENT, se1.RESPONSE, se1.RESPONSE_META)


def _check_listed_halts(conn: Connection) -> None:
    """Non-routine halts apply here per G-ARCH-1130-HALT-SCOPE §一; refuse when present."""
    if daily_bars.HALT.exists():
        raise Se1RefusedError("listed_halt_present")
    if _halted(conn, is_routine=False):
        raise Se1RefusedError("listed_db_halt_present")


def _exists(path: Path) -> bool:
    # Treat a dangling symlink as an existing ledger entry and surface unreadable paths.
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _read_document(path: Path) -> object:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError

    def unique_fields(fields: list[tuple[str, object]]) -> dict[str, object]:
        document = dict(fields)
        if len(document) != len(fields):
            raise ValueError
        return document

    return json.loads(path.read_bytes(), object_pairs_hook=unique_fields)


def _check_legacy(root: Path, day: dt.date, codes: list[str]) -> None:
    if not _exists(root / se1.SENT):
        return
    try:
        meta = _read_document(root / se1.RESPONSE_META)
        if not isinstance(meta, dict):
            raise ValueError
        code, trade_date = meta["code"], meta["trade_date"]
        daily_bars.history_path(code)
        prior_day = dt.date.fromisoformat(trade_date)
        if prior_day.isoformat() != trade_date:
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError, RecursionError, daily_lists.DailyHaltError):
        raise Se1RefusedError("prior_ledger_unknown") from None
    if prior_day == day and code in codes:
        raise Se1RefusedError("already_attempted")


def _check_frozen(path: Path, approval: dict[str, object], approved_scope: str) -> None:
    if not _exists(path):
        return
    try:
        saved = _read_document(path)
    except (OSError, ValueError, RecursionError):
        raise Se1RefusedError("scope_changed") from None
    if isinstance(saved, dict):
        cap = saved.get("max_calls")
        if (
            type(cap) is int and 1 <= cap <= MAX_CALLS
            and saved == {**approval, "max_calls": cap}
            and approved_scope == approval["digest"]
        ):
            raise Se1RefusedError("already_attempted")
    raise Se1RefusedError("scope_changed")


def _check_attempts(ledger: Path, codes: list[str], max_calls: int) -> None:
    try:
        markers = {entry.name for entry in ledger.iterdir() if entry.suffix == ".sent"}
    except FileNotFoundError:
        markers = set()
    if markers.intersection(f"{code}.sent" for code in codes):
        raise Se1RefusedError("already_attempted")
    if not 1 <= max_calls <= MAX_CALLS or len(codes) > max_calls or (
        len(markers) + len(codes) > MAX_CALLS
    ):
        raise Se1RefusedError("cap_exceeded")


def _reserve(path: Path, content: bytes) -> None:
    try:
        se1._write_once(path, content)
    except FileExistsError:
        raise Se1RefusedError("already_attempted") from None
    except OSError:
        raise Se1RefusedError("stage=reserve reason=attempt_ledger_write_failed") from None


def _reserve_target(marker: Path, receipt: Receipt, sent: list[Receipt]) -> None:
    _reserve(marker, b"attempt reserved\n")
    sent.append(receipt)


def _check_target_files(stops: StopPaths, receipt: Receipt, marker: Path) -> None:
    stops.check()
    if receipt.path.parent.resolve() != receipt.path.parent:
        raise Se1RefusedError("receipt_directory_unsafe")
    if any(_exists(path) for path in (
        marker, receipt.path, receipt.path.with_name(se1.RESPONSE_META),
    )):
        raise Se1RefusedError("already_attempted")


def _apply_final_receipt(
    receipt: Receipt, engine: Engine, stops: StopPaths, licence_id: uuid.UUID,
) -> int:
    if receipt.digest is not None and receipt.received_at is not None and not is_final_daily_bar(
        receipt.day, receipt.received_at,
    ):
        raise Se1RefusedError("stage=finality reason=response_before_final")
    return se1._apply_receipt(receipt, engine, stops, licence_id)


def _run_batch(
    *,
    day: dt.date,
    approved_scope: str | None,
    max_calls: int,
    root: Path,
    receipt_dir: Path | None,
    engine: Engine,
    settings: Settings,
    clock: daily_bars.Clock,
    stops: StopPaths,
    sent: list[Receipt],
) -> None:
    # SE1 uses the same lease. Hold it from the legacy ledger check through the last settlement.
    with (egress.single_egress(engine) if receipt_dir is not None else nullcontext()) as lease:
        if receipt_dir is not None and lease is None:
            raise Se1RefusedError("single_egress_not_held")
        now = daily_bars._stamp(clock)
        approved_on = now.astimezone(BEIJING).date().isoformat()
        with engine.connect() as conn:
            targets = recovery.targets(conn, day, now)
        digest = recovery.digest(day, TAG, targets)
        owner, target = next(iter(targets.items())) if len(targets) == 1 else ("", None)
        codes = sorted(target["codes"]) if target is not None else []
        licence_id = target["licence_id"] if target is not None else None
        approval: dict[str, object] = {
            "tag": TAG, "trade_date": day.isoformat(), "owner": owner, "licence_id": licence_id,
            "codes": codes, "digest": digest, "approved_on": approved_on, "max_calls": max_calls,
        }

        ledger = root / "se1b" / day.isoformat()
        frozen = ledger / "frozen.json"
        _check_frozen(frozen, approval, digest if approved_scope is None else approved_scope)
        if approved_scope is not None and approved_scope != digest:
            raise Se1RefusedError("scope_changed")
        _check_legacy(root, day, codes)
        _check_attempts(ledger, codes, max_calls)
        if licence_id is None:
            raise Se1RefusedError("data_licence_unavailable")
        if not codes:
            raise Se1RefusedError("no_targets")
        if len(set(codes)) != len(codes):
            raise Se1RefusedError("invalid_targets")
        for code in codes:
            daily_bars.history_path(code)
        owner_id = uuid.UUID(owner)
        grant = daily_bars.read_daily_bars_grant(now=now, user_id=owner_id)
        if not valid_grant(grant, owner_id, now) or str(grant.licence_id) != licence_id:
            raise Se1RefusedError("data_licence_unavailable")
        core = IngestCore(cfg=settings.business.ingest.licences, engine=engine)
        # Recheck every target until its receipt has been applied by this batch.
        pending_codes = set(codes)

        def check_batch_db(conn: Connection) -> None:
            _check_listed_halts(conn)
            bars = bars_table.c
            existing = conn.scalar(select(bars.code).where(
                bars.code.in_(pending_codes), bars.trade_date == day, bars.adj_type == "none",
            ).limit(1))
            if existing is not None:
                raise Se1RefusedError("target_row_exists")
            prior = recovery.prior_attempts(conn, owner_id, day)
            if prior is None:
                raise Se1RefusedError("prior_outbox_unknown")
            if prior.intersection(codes):
                raise Se1RefusedError("already_attempted")

        def preflight(check_files: Callable[[], None]) -> None:
            se1._preflight(
                day, clock, grant, engine=engine, core=core, settings=settings,
                check_files=check_files, check_extra_halts=check_batch_db,
            )
            if daily_bars._stamp(clock).astimezone(BEIJING).date().isoformat() != approved_on:
                raise Se1RefusedError("scope_changed")

        if receipt_dir is None:
            preflight(stops.check)
            print(
                f"dry-run owners={len(targets)} targets={len(codes)} "
                f"digest={digest} estimated_calls={len(codes)} sent=0"
            )
            return

        assert lease is not None  # noqa: S101 - apply has already checked the lease.
        if any(
            (path.parent == root and path.name in LEGACY_FILES)
            or (path.parent == ledger and (path == frozen or path.suffix == ".sent"))
            for path in (receipt_dir, *receipt_dir.parents)
        ):
            raise Se1RefusedError("receipt_directory_unsafe")
        preflight(stops.check)
        try:
            ledger.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            raise Se1RefusedError("stage=reserve reason=attempt_directory_unavailable") from None
        _reserve(frozen, (json.dumps(approval) + "\n").encode())

        for code in codes:
            marker = ledger / f"{code}.sent"
            receipt = Receipt(receipt_dir / code / se1.RESPONSE, clock, code, day)
            check_files = partial(_check_target_files, stops, receipt, marker)
            with se1._handle_hard_stop():
                se1._send_one(
                    receipt, grant, lease, engine=engine, core=core, stops=stops,
                    preflight=partial(preflight, check_files), ledger_dir=ledger,
                    reserve=partial(_reserve_target, marker, receipt, sent),
                    apply_receipt=_apply_final_receipt,
                )
            pending_codes.remove(code)


def main(
    argv: list[str] | None = None,
    *,
    settings: Settings | None = None,
    engine: Engine | None = None,
    clock: daily_bars.Clock = lambda: dt.datetime.now(dt.UTC),
    stops: StopPaths | None = None,
    ledger_root: Path | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="daily-bars-se1-batch", allow_abbrev=False)
    parser.add_argument("--trade-date", required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--approved-scope", metavar="SHA256")
    parser.add_argument("--max-calls", type=int, metavar="N")
    parser.add_argument("--receipt-dir", type=Path, metavar="DIR")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    day = recovery.DAY
    stops = stops or StopPaths()
    sent: list[Receipt] = []
    try:
        if args.trade_date != day.isoformat():
            raise Se1RefusedError("trade_date_not_supported")
        if args.apply and (not args.approved_scope or args.max_calls is None):
            raise Se1RefusedError("approval_required")
        stops.check()
        cfg = settings if settings is not None else Settings(_env_file=None)
        if cfg.daily_bars_source != "mairui":
            raise Se1RefusedError("daily_bars_source_off")
        engine = se1._runtime_engine(cfg, engine, apply=args.apply)
        # The output setting cannot reset the production attempt ledger.
        root = (ledger_root or se1.DEFAULT_RECEIPT_DIR).resolve()
        receipt_dir = None
        if args.apply:
            default_dir = Path(
                os.environ.get("DAILY_BARS_SE1_RECEIPT_DIR") or se1.DEFAULT_RECEIPT_DIR
            )
            receipt_dir = (args.receipt_dir or default_dir).resolve()
        _run_batch(
            day=day, approved_scope=args.approved_scope if args.apply else None,
            max_calls=args.max_calls if args.apply else MAX_CALLS, root=root,
            receipt_dir=receipt_dir, engine=engine, settings=cfg, clock=clock, stops=stops,
            sent=sent,
        )
        return 0
    except egress.EgressDenied as exc:
        reason = exc.code if exc.until is None else f"{exc.code} until={exc.until.isoformat()}"
    except Se1RefusedError as exc:
        reason = str(exc)
    except AppError:
        reason = "calendar_unavailable"
    except daily_lists.DailyHaltError:
        reason = "invalid_targets"
    except KeyboardInterrupt:
        reason = "interrupted"
    except Exception:  # noqa: BLE001 - never print upstream, filesystem or DB exception detail
        reason = "se1_batch_failed_no_retry"
    finally:
        if args.apply:
            summary = f"sent={len(sent)} codes={','.join(receipt.code for receipt in sent)}"
            # The response observer sets received_at before trying to save the receipt.
            if sent and sent[-1].received_at is None:
                summary += f" unknown={sent[-1].code}"
            print(summary)
    print(f"refused: {reason}")
    return 1
