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
        require(checked["dates"] == [day.isoformat()], "one_trading_day_required")
        result = {}
        for code, op, hi, lo, cl, vol, amount in local.execute(
            "SELECT code,open_cents,high_cents,low_cents,close_cents,volume_shares,amount_yuan FROM bars"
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


def register(conn, bars, *, day, digest, directory, mode, expected, original):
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
    path = directory / f"{day.isoformat()}.json"
    boundary = {
        "snapshot": digest,
        "day": day.isoformat(),
        "listed": stable_hash(sorted(selected)),
    }
    intent = json.loads(ref.read(path)) if path.exists() else None
    if intent is None:
        require(mode != "withdraw" and not local, "missing_batch_evidence")
        count = q(
            text("""SELECT count(*) FROM market.daily_bars WHERE trade_date=:day
            AND adj_type='none' AND source='mairui' AND source_licence_id IS NOT NULL"""),
            opts,
        ).scalar_one()
        require(count == len(owned) == original, "owned_intersection")
    else:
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
    if mode == "preview":
        return result
    if mode == "apply" and intent is not None:
        require(not absent, "unsettled_or_withdrawn")
        return result
    if mode == "withdraw":
        require(not absent or not local, "partial_batch")
        if not local:
            return result
        inputs = [selected[code] for code in local]
    else:
        stamp = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
        remember(path, {**boundary, "owned": owned, "first_seen": stamp.isoformat()})
        inputs = absent
    stats = upsert_daily_bars(
        conn,
        DailyBarsResult(inputs),
        source="tdx_local",
        licence_id=None,
        fetched_at=stamp,
        withdraw_local=(mode == "withdraw"),
    )
    changed = stats.withdrawn if mode == "withdraw" else stats.inserted
    require(changed == len(inputs) and not stats.conflicts, "changed_during_write")
    after = stored(conn, day, selected)
    after_owned, after_local = classify(after, selected)
    require(
        after_owned == owned
        and len(after_local) == (0 if mode == "withdraw" else len(inputs))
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
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--withdraw", action="store_true")
    args = parser.parse_args()
    mode = "apply" if args.apply else "withdraw" if args.withdraw else "preview"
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
        with engine.begin() as conn:
            if mode == "preview":
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            result = register(
                conn,
                bars,
                day=args.day,
                digest=args.sha256,
                directory=directory,
                mode=mode,
                expected=args.expect_listed,
                original=args.expect_owned,
            )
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
