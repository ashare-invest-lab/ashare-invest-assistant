"""Register one checked Shanghai/Shenzhen raw trading day. Defaults to a read-only preview."""

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import tdx_day_reference as ref
import tdx_reference_export as export
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from sqlalchemy import create_engine, text


def require(ok, reason):
    if not ok:
        raise ref.Refused(reason)


def stable_hash(value):
    return ref.sha(ref.json_text(value).encode())


def source(root, digest, day):
    require(export.DIGEST.fullmatch(digest), "snapshot_digest")
    path = ref.plain(root / ref.AREA / (digest + ".sqlite"))
    require(path.stat().st_size <= export.MAX_DB, "snapshot_size")
    data = ref.read(path)
    require(ref.sha(data) == digest, "snapshot_digest")
    with closing(sqlite3.connect(":memory:")) as local:
        local.deserialize(data)
        local.execute("PRAGMA trusted_schema=OFF")
        local.execute("PRAGMA query_only=ON")
        checked = export.checked(local, digest)
        require(day.isoformat() in checked["dates"], "trading_day_not_in_snapshot")
        result = {}
        for code, op, hi, lo, cl, vol, amount in local.execute(
            "SELECT code,open_cents,high_cents,low_cents,close_cents,volume_shares,amount_yuan "
            "FROM bars WHERE trade_date=?", (day.isoformat(),)
        ):
            result[code] = DailyBar(
                code,
                day,
                "none",
                *(Decimal(x) / 100 for x in (op, hi, lo, cl)),
                None,
                Decimal(vol),
                Decimal(amount),
                None,
            )
        return result


POOL = """
WITH history AS (
    SELECT code, count(*) n, min(listing_status) state
    FROM market.security_listing_status_history
    WHERE valid_from <= :day AND (valid_until IS NULL OR valid_until > :day)
    GROUP BY code
)
SELECT s.code, h.n, coalesce(h.state,s.listing_status)
FROM market.securities s LEFT JOIN history h ON h.code=s.code
WHERE s.type='stock' AND s.exchange IN ('SH','SZ') AND right(s.code,2)=s.exchange
  AND (s.list_date IS NULL OR s.list_date <= :day)
  AND (s.delist_date IS NULL OR s.delist_date > :day) AND s.code=ANY(:codes)
"""
STORED = """
SELECT b.code, b.source, b.source_licence_id IS NOT NULL owned, b.fetched_at,
       b.open,b.high,b.low,b.close,b.volume,b.amount,b.pre_close,b.is_suspended,
       md5(to_jsonb(b)::text) fingerprint
FROM market.daily_bars b WHERE b.trade_date=:day AND b.adj_type='none' AND b.code=ANY(:codes)
"""


def remember(path, info):
    """Publish an immutable, fsynced intent before the writer may touch any row."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        tmp = Path(temp.name)
        temp.write(ref.json_text(info).encode())
        temp.flush()
        os.fsync(temp.fileno())
    try:
        os.link(tmp, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        tmp.unlink()


def stored(conn, day, bars):
    return {
        r.code: r for r in conn.execute(text(STORED), {"day": day, "codes": list(bars)})
    }


def suspended_outside(conn, day, selected):
    """Preserve explicit suspensions with no trade and either no price or unchanged prior close."""
    placeholders = dict(conn.execute(text("""
        SELECT code,md5(to_jsonb(b)::text) FROM market.daily_bars b
        WHERE trade_date=:day AND adj_type='none' AND source='mairui'
          AND source_licence_id IS NOT NULL AND code <> ALL(:codes)
          AND is_suspended IS TRUE AND coalesce(volume,0)=0 AND coalesce(amount,0)=0
          AND ((open IS NULL AND high IS NULL AND low IS NULL AND close IS NULL)
            OR (volume=0 AND amount=0 AND close>0 AND close=pre_close
                AND open=close AND high=close AND low=close))
    """), {"day": day, "codes": list(selected)}).all())
    if not placeholders:
        return {}
    valid = conn.execute(text(POOL), {"day": day, "codes": list(placeholders)})
    return {
        stable_hash(code): placeholders[code]
        for code, count, status in valid if (count or 0) <= 1 and status == "listed"
    }


def other_instruments(conn, day, selected):
    """Preserve known instruments outside the SH/SZ stock universe; never classify an unknown code."""
    rows = conn.execute(text("""
        SELECT b.code,md5(to_jsonb(b)::text) FROM market.daily_bars b
        JOIN market.securities s ON s.code=b.code AND s.exchange=right(b.code,2)
        WHERE b.trade_date=:day AND b.adj_type='none' AND b.source='mairui'
          AND b.source_licence_id IS NOT NULL AND b.code <> ALL(:codes)
          AND ((s.type='stock' AND s.exchange='BJ')
            OR (s.type='cdr' AND s.exchange IN ('SH','SZ')))
    """), {"day": day, "codes": list(selected)})
    return {stable_hash(code): fingerprint for code, fingerprint in rows}


def preserved_proof(saved, current, expected, reason):
    require(
        len(saved) == expected and all(current.get(k) == v for k, v in saved.items()),
        reason,
    )
    return saved


def check_first_write(conn, day, owned, protected, original, outside):
    total = conn.execute(text("""
        SELECT count(*) FROM market.daily_bars WHERE trade_date=:day
          AND adj_type='none' AND source='mairui' AND source_licence_id IS NOT NULL
    """), {"day": day}).scalar_one()
    require(
        total == len(owned) + len(protected)
        and len(owned) == original and len(protected) == outside,
        "owned_intersection",
    )


def classify(rows, bars):
    owned, local = {}, []
    for code, r in rows.items():
        if r.source == "mairui" and r.owned:
            owned[stable_hash(code)] = r.fingerprint
            continue
        bar = bars[code]
        require(
            r.source == "tdx_local"
            and not r.owned
            and r.pre_close is None
            and r.is_suspended is None
            and (r.open, r.high, r.low, r.close, r.volume, r.amount)
            == (bar.open, bar.high, bar.low, bar.close, bar.volume, bar.amount),
            "existing_price_conflict",
        )
        local.append(code)
    return owned, local


def journal(directory, day):
    """One immutable, contiguous chain per day. A missing predecessor is an unknown outcome."""
    start = directory / (day.isoformat() + ".json")
    followers = sorted(directory.glob(day.isoformat() + ".*.json"))
    events = []
    for index, path in enumerate(([start] if start.exists() else []) + followers):
        expected = start if not index else directory / f"{day}.{index:06}.json"
        require(path == expected, "receipt_sequence")
        event = json.loads(ref.read(path))
        require(event.get("version") == 2, "receipt_without_transaction_proof")
        require(
            event["previous"] == (stable_hash(events[-1]) if events else None),
            "receipt_chain",
        )
        events.append(event)
    return events


def append_event(directory, day, events, event):
    path = directory / (f"{day}.{len(events):06}.json" if events else f"{day}.json")
    entry = {
        **event,
        "version": 2,
        "previous": stable_hash(events[-1]) if events else None,
    }
    remember(path, entry)
    events.append(entry)


def tx_scope(conn):
    database, oid, started, reads_system = conn.exec_driver_sql("""
        SELECT current_database(),oid::text,pg_postmaster_start_time()::text,
               has_function_privilege(current_user, 'pg_catalog.pg_control_system()', 'EXECUTE')
        FROM pg_database WHERE datname=current_database()
    """).one()
    # A restricted role may lack pg_control_system(). Fail closed across restarts
    # in that case, rather than equating identically named databases in different clusters.
    cluster = (
        conn.exec_driver_sql(
            "SELECT system_identifier::text FROM pg_control_system()"
        ).scalar_one()
        if reads_system
        else started
    )
    return {"database": [database, oid, cluster], "started": started}


def transaction_status(conn, intent):
    current = tx_scope(conn)
    if (
        not isinstance(intent["db"], dict)
        or intent["db"].get("database") != current["database"]
    ):
        return "unknown"
    if intent["verified"]:
        return "committed"
    if intent["db"] != current:
        return "unknown"
    return (
        conn.execute(
            text("SELECT pg_xact_status(CAST(:xid AS xid8))"), {"xid": intent["xid"]}
        ).scalar_one()
        or "unknown"
    )


def register(conn, bars, *, day, digest, directory, mode, expected, original,
             outside=0, other=0):
    require(outside >= 0 and other >= 0, "expected_outside_counts")
    opts = {"day": day, "codes": list(bars)}
    q = conn.execute
    conn.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
    conn.exec_driver_sql("SET LOCAL lock_timeout='2s'")
    conn.exec_driver_sql("SET LOCAL statement_timeout='15s'")
    permissions = q(
        text("""SELECT current_user='aia_ingest',
        has_table_privilege(current_user,'market.daily_bars','SELECT'),
        has_table_privilege(current_user,'market.daily_bars','INSERT'),
        has_table_privilege(current_user,'market.daily_bars','DELETE'),
        (SELECT is_open FROM market.trading_calendar WHERE date=:day),
        (clock_timestamp() AT TIME ZONE 'Asia/Shanghai') >= :day + time '17:10'"""),
        opts,
    ).one()
    require(all(permissions), "role_calendar_or_close")
    require(
        q(
            text("SELECT pg_try_advisory_xact_lock(143, :daykey)"),
            {"daykey": day.toordinal()},
        ).scalar_one(),
        "batch_busy",
    )
    pool = q(text(POOL), opts).all()
    require(all((r.n or 0) <= 1 for r in pool), "ambiguous_listing")
    selected = {r.code: bars[r.code] for r in pool if r[2] == "listed"}
    require(len(selected) == expected > 0, "listed_intersection")
    rows = stored(conn, day, selected)
    owned, local = classify(rows, selected)
    boundary = {
        "snapshot": digest,
        "day": day.isoformat(),
        "listed": stable_hash(sorted(selected)),
    }
    events = journal(directory, day)
    intent = events[-1] if events else None
    protected = suspended_outside(conn, day, selected) if outside else {}
    unrelated = other_instruments(conn, day, selected) if other else {}
    if intent is None:
        require(mode in ("preview", "apply") and not local, "missing_batch_evidence")
        require(len(protected) == outside and len(unrelated) == other, "owned_intersection")
    else:
        protected = preserved_proof(
            intent.get("outside_suspended", {}), protected, outside,
            "original_suspension_changed",
        )
        unrelated = preserved_proof(
            intent.get("other_instruments", {}), unrelated, other, "other_instrument_changed",
        )
        require(all(intent[k] == v for k, v in boundary.items()), "batch_changed")
        require(
            len(intent["owned"]) == original
            and all(owned.get(k) == v for k, v in intent["owned"].items()),
            "original_owned_changed",
        )
        stamp = datetime.fromisoformat(intent["first_seen"])
        require(all(rows[k].fetched_at == stamp for k in local), "local_stamp_changed")
    absent = [bar for code, bar in selected.items() if code not in rows]
    result = {
        "mode": mode,
        "snapshot": digest,
        "candidates": len(bars),
        "listed": len(selected),
        "owned": len(owned),
        "existing_local": len(local),
        "absent": len(absent),
        "affected": 0,
    }
    if protected:
        boundary["outside_suspended"] = protected
        result["preserved_outside_suspensions"] = len(protected)
    if unrelated:
        boundary["other_instruments"] = unrelated
        result["preserved_other_instruments"] = len(unrelated)
    status = "new"
    if intent is not None:
        status = transaction_status(conn, intent)
        result["transaction"] = status
        result["action"] = intent["action"]
    if intent is None or (status == "aborted" and intent["action"] == "apply"):
        # A rolled-back attempt has never registered this batch. Recheck today's
        # complete official inventory before previewing or making its first write.
        check_first_write(conn, day, owned, protected | unrelated, original, outside + other)
    if mode == "preview":
        if intent is not None:
            require(status in ("aborted", "committed"), "transaction_unconfirmed")
            if status == "committed":
                require(
                    not (local if intent["action"] == "withdraw" else absent),
                    "partial_batch",
                )
            elif intent["action"] == "apply":
                require(not local and owned == intent["owned"], "partial_batch")
            else:
                require(not absent, "partial_batch")
        return result
    action = "withdraw" if mode == "withdraw" else "apply"
    if intent is not None:
        if status == "aborted":
            action = intent["action"]
            if action == "withdraw":
                require(
                    mode in ("withdraw", "recover")
                    and not absent
                    and all(
                        owned.get(k) == v for k, v in intent["preserved_owned"].items()
                    ),
                    "aborted_withdrawal_only",
                )
            else:
                require(
                    mode == "recover"
                    and action == "apply"
                    and owned == intent["owned"]
                    and not local
                    and len(absent) == expected - original,
                    "aborted_requires_recovery",
                )
        else:
            require(status == "committed", "transaction_unconfirmed")
            if intent["action"] == "withdraw":
                require(not local, "partial_batch")
                require(mode in ("withdraw", "confirm"), "batch_withdrawn")
            else:
                require(not absent, "partial_batch")
            if not intent["verified"]:
                append_event(directory, day, events, {**intent, "verified": True})
            if intent["action"] == "withdraw" or mode != "withdraw":
                return result
    if action == "withdraw":
        inputs = [selected[code] for code in local]
    else:
        stamp = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
        inputs = absent
    append_event(
        directory,
        day,
        events,
        {
            **boundary,
            "owned": events[0]["owned"] if events else owned,
            "first_seen": stamp.isoformat(),
            "action": action,
            "preserved_owned": owned if action == "withdraw" else {},
            "verified": False,
            "xid": conn.exec_driver_sql(
                "SELECT pg_current_xact_id()::text"
            ).scalar_one(),
            "db": tx_scope(conn),
        },
    )
    stats = upsert_daily_bars(
        conn,
        DailyBarsResult(inputs),
        source="tdx_local",
        licence_id=None,
        fetched_at=stamp,
        withdraw_local=(action == "withdraw"),
    )
    changed = stats.withdrawn if action == "withdraw" else stats.inserted
    require(changed == len(inputs) and not stats.conflicts, "changed_during_write")
    after = stored(conn, day, selected)
    after_owned, after_local = classify(after, selected)
    if protected:
        preserved_proof(protected, suspended_outside(conn, day, selected), outside, "suspension_readback")
    if unrelated:
        preserved_proof(unrelated, other_instruments(conn, day, selected), other, "other_instrument_readback")
    require(
        after_owned == owned
        and len(after_local) == (0 if action == "withdraw" else len(inputs))
        and all(after[k].fetched_at == stamp for k in after_local),
        "readback_mismatch",
    )
    result["affected"] = changed
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--receipt-dir", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    parser.add_argument("--expect-listed", type=int, required=True)
    parser.add_argument("--expect-owned", type=int, required=True)
    parser.add_argument(
        "--expect-suspended-outside", type=int, default=0,
        help="exact count of licensed no-trade suspensions outside the input, including unchanged prior close",
    )
    parser.add_argument(
        "--expect-other-instruments", type=int, default=0,
        help="exact count of already licensed BJ stocks and SH/SZ depositary receipts outside the import",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--withdraw", action="store_true")
    modes.add_argument(
        "--recover",
        action="store_true",
        help="verify a lost acknowledgement or resume the server-proved aborted registration or withdrawal",
    )
    args = parser.parse_args()
    mode = next(
        (m for m in ("apply", "withdraw", "recover") if getattr(args, m)), "preview"
    )
    try:
        directory = ref.plain(args.receipt_dir)
        require(
            directory.is_dir()
            and directory.stat().st_uid == os.geteuid()
            and directory.stat().st_mode & 0o777 == 0o700,
            "private_receipt_dir",
        )
        bars = source(args.data_root, args.sha256, args.day)
        engine = create_engine(
            os.environ["DATABASE_URL"], isolation_level="SERIALIZABLE"
        )
        options = {
            "day": args.day,
            "digest": args.sha256,
            "directory": directory,
            "expected": args.expect_listed,
            "original": args.expect_owned,
            "outside": args.expect_suspended_outside,
            "other": args.expect_other_instruments,
        }
        with engine.begin() as conn:
            if mode == "preview":
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            result = register(conn, bars, mode=mode, **options)
        if mode != "preview":
            with engine.begin() as conn:
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                confirmation = register(conn, bars, mode="confirm", **options)
                require(
                    confirmation.get("transaction") == "committed", "commit_unconfirmed"
                )
                result.update(transaction="committed", action=confirmation["action"])
        print(ref.json_text(result))
    except Exception as exc:  # noqa: BLE001 -- drivers can include a URL or raw row in their errors.
        reason = (
            str(exc)
            if isinstance(exc, ref.Refused)
            else "transaction_or_receipt_unconfirmed"
        )
        print("HOLD " + reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
