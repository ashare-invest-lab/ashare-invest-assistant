"""Compare two stored daily-report revisions and print anonymous counts."""

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from tests.tools.compare_report_gaps import InputError, compare_reports

TRADE_ZONE = timezone(timedelta(hours=8))
CODE = r"[0-9]{6}\.(?:SH|SZ|BJ)"
STOCK_KEY = re.compile(
    rf"stocks\.({CODE})"
    r"(\.(?:(?:technical|capital|fundamental|sentiment|sector_market|news)"
    r"\.f\.[a-z][a-z0-9_]{0,47}|bars|close|change_pct))?"
)
ACCOUNT_KEY = re.compile(rf"account\.({CODE})\.price")
CARD_ISSUE = re.compile(
    r"pipeline\.(security_not_eligible|owned_source_security_missing|"
    rf"engine_policy_seed_missing|evaluated_input_gaps):({CODE})"
)
TOP_KEYS = {
    "account", "account.pnl_day", "cash", "market", "market.basis",
    "market.breadth", "market.regime", "market.turnover", "stocks.change_from_previous",
    "pipeline.analysis", "pipeline.active_instances_missing", "pipeline.version_unavailable",
    "pipeline.owned_market_cache_adapter_missing", "pipeline.daily_bars_not_ready",
    "pipeline.owned_source_or_card_missing",
}
REASONS = {
    "no_source", "not_yet_published", "upstream_error", "quota_deferred", "user_input_missing",
    "data_licence_unavailable", "not_applicable", "suspended", "unavailable", "stale",
}
CARD_TRANSITIONS = {None, "new", "changed", "unchanged", "removed"}

# Project only inventory and machine gap labels across the database boundary.
ARCHIVE_SQL = """
SELECT r.id, r.user_id, r.account_id, r.trade_date, r.revision, r.status, r.generated_at,
       r.body->>'date', r.body->>'account_id', r.body->>'generated_at',
       EXISTS (SELECT 1 FROM app.accounts AS a WHERE a.id = r.account_id
               AND a.user_id = r.user_id),
       CASE WHEN jsonb_typeof(r.body->'stocks') = 'array' THEN (
         SELECT coalesce(jsonb_agg(jsonb_build_array(
             s.value->>'security_code', s.value->>'change_from_previous')), '[]'::jsonb)
         FROM jsonb_array_elements(r.body->'stocks') AS s(value)
       ) END,
       CASE WHEN jsonb_typeof(r.gaps) = 'array' AND r.body->'gaps' = r.gaps THEN (
         SELECT coalesce(jsonb_agg(jsonb_build_array(
             j.value->>'key', j.value->>'reason',
             substring(j.value->>'message' FROM '^六维事实缺口：([a-z][a-z0-9_]{0,47})$')
         ) ORDER BY j.n), '[]'::jsonb)
         FROM jsonb_array_elements(r.gaps) WITH ORDINALITY AS j(value, n)
       ) END
FROM app.daily_reports AS r
WHERE r.user_id = %s AND r.account_id = %s AND r.trade_date = %s
  AND (%s::integer IS NULL OR r.revision = %s)
LIMIT 2
"""

ITEMS_SQL = """
SELECT security_code, relation, facts->>'security_code',
       facts ? 'change_from_previous', facts->>'change_from_previous'
FROM app.daily_report_items
WHERE report_id = %s
"""

READ_ONLY_GRANTS_SQL = """
SELECT NOT EXISTS (
    SELECT 1
    FROM (VALUES ('app.daily_reports'), ('app.daily_report_items'), ('app.accounts')) AS t(name)
    WHERE has_table_privilege(t.name, 'INSERT, UPDATE, DELETE, TRUNCATE')
       OR has_any_column_privilege(t.name, 'INSERT, UPDATE')
)
"""


class ArchiveError(ValueError):
    """The archive has no uniquely attributable, complete comparison."""


@dataclass(frozen=True)
class Selection:
    day: date
    revision: int | None


@dataclass(frozen=True)
class Archive:
    report_id: UUID
    user_id: UUID
    account_id: UUID | None
    day: date
    revision: int
    status: str
    cutoff: datetime | None
    body_day: str | None
    body_account: str | None
    body_cutoff: str | None
    account_owned: bool
    body_cards: list | None
    gaps: list | None


def _select(connection, selector, owner, account, label):
    rows = connection.execute(
        ARCHIVE_SQL,
        (owner, account, selector.day, selector.revision, selector.revision),
    ).fetchall()
    if len(rows) != 1:
        raise ArchiveError(f"{label}: expected one matching archive revision")
    return Archive(*rows[0])


def _validate_archive(archive, label):
    if archive.status not in {"ready", "partial"} or archive.revision < 1:
        raise ArchiveError(f"{label}: revision is not a completed report")
    if (
        archive.account_id is None or not archive.account_owned
        or archive.body_account != str(archive.account_id)
    ):
        raise ArchiveError(f"{label}: archive account scope cannot be established")
    if archive.body_day != archive.day.isoformat():
        raise ArchiveError(f"{label}: archive trade date is inconsistent")
    try:
        body_cutoff = datetime.fromisoformat(archive.body_cutoff)
        if body_cutoff.utcoffset() is None or archive.cutoff != body_cutoff:
            raise ValueError
        if archive.cutoff.astimezone(TRADE_ZONE).date() < archive.day:
            raise ValueError
    except (AttributeError, OverflowError, TypeError, ValueError):
        raise ArchiveError(f"{label}: archive cutoff cannot be established") from None
    if archive.body_cards is None or archive.gaps is None:
        raise ArchiveError(f"{label}: complete card and gap inventories are required")


def _active_cards(connection, archive, label):
    _validate_archive(archive, label)
    cards = {}
    for code, transition in archive.body_cards:
        if (
            not isinstance(code, str) or not re.fullmatch(CODE, code)
            or transition not in CARD_TRANSITIONS or code in cards
        ):
            raise ArchiveError(f"{label}: invalid or duplicate card in archive body")
        cards[code] = transition

    items = set()
    for code, relation, fact_code, has_transition, transition in connection.execute(
        ITEMS_SQL, (archive.report_id,),
    ):
        if (
            code not in cards or code in items or relation not in {"holding", "watchlist"}
            or (fact_code is not None and fact_code != code)
            or (has_transition and cards[code] != transition)
        ):
            raise ArchiveError(f"{label}: report items do not match archive cards")
        items.add(code)
    if items != cards.keys():
        raise ArchiveError(f"{label}: report items do not cover archive cards")
    return {code for code, transition in cards.items() if transition != "removed"}


def _card_alias(code, cards, aliases, label):
    if code not in cards:
        raise ArchiveError(f"{label}: gap refers to an absent or removed card")
    return aliases[code]


def _anon_key(key, cards, aliases, label):
    if key in TOP_KEYS:
        return key
    if isinstance(key, str):
        stock = STOCK_KEY.fullmatch(key)
        if stock:
            alias = _card_alias(stock[1], cards, aliases, label)
            return f"stocks.{alias}{stock[2] or ''}"
        account = ACCOUNT_KEY.fullmatch(key)
        if account:
            alias = _card_alias(account[1], cards, aliases, label)
            return f"account.{alias}.price"
        issue = CARD_ISSUE.fullmatch(key)
        if issue:
            alias = _card_alias(issue[2], cards, aliases, label)
            return f"stocks.{alias}.pipeline.{issue[1]}"
    raise ArchiveError(f"{label}: unsupported archive gap key")


def _snapshot(archive, cards, aliases, label):
    gaps = []
    for number, (key, reason, machine_reason) in enumerate(archive.gaps, 1):
        if reason not in REASONS:
            raise ArchiveError(f"{label}: unsupported archive gap reason")
        safe_key = _anon_key(key, cards, aliases, label)
        if machine_reason and reason == "no_source" and safe_key.startswith("stocks.") and ".f." in safe_key:
            reason = machine_reason
        gaps.append({"n": number, "key": safe_key, "reason": reason})
    return {
        "schema_version": 1,
        "scope": "scope-1",
        "trade_date": archive.day.isoformat(),
        "cutoff": archive.cutoff.isoformat(),
        "strategy_active": None,
        "cards": sorted(aliases[code] for code in cards),
        "gaps": gaps,
    }


def compare_archive(connection, baseline, later, *, owner=None, account=None):
    """Compare an explicitly authorized scope on a fresh connection."""
    if not isinstance(owner, UUID) or not isinstance(account, UUID):
        raise ArchiveError("comparison requires an explicit owner and account scope")
    if baseline.day > later.day:
        raise ArchiveError("later archive precedes baseline")
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        connection.execute("SET LOCAL statement_timeout = '15s'")
        connection.execute("SET LOCAL search_path = pg_catalog")
        if not connection.execute(READ_ONLY_GRANTS_SQL).fetchone()[0]:
            raise ArchiveError("archive comparison requires a role without archive write grants")
        old = _select(connection, baseline, owner, account, "baseline")
        new = _select(connection, later, owner, account, "later")
        if (old.user_id, old.account_id) != (new.user_id, new.account_id):
            raise ArchiveError("selected archives do not share the same owner and account")
        if (old.day, old.revision) >= (new.day, new.revision):
            raise ArchiveError("select two distinct revisions in chronological order")
        old_cards = _active_cards(connection, old, "baseline")
        new_cards = _active_cards(connection, new, "later")

    aliases = {
        code: f"C{index}"
        for index, code in enumerate(sorted(old_cards) + sorted(new_cards - old_cards), 1)
    }
    try:
        # The archives lack field-level qualification for #688 checks.
        result = compare_reports(
            _snapshot(old, old_cards, aliases, "baseline"),
            _snapshot(new, new_cards, aliases, "later"),
        )
    except InputError:
        raise ArchiveError("archive comparison has inconsistent gap or cutoff data") from None
    return {
        **result["summary"],
        "baseline_cards": len(old_cards),
        "later_cards": len(new_cards),
        "removed_cards": len(old_cards - new_cards),
        "added_cards": len(new_cards - old_cards),
    }


def _selector(value):
    day, separator, revision = value.partition("@")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        raise ArchiveError("use YYYY-MM-DD or YYYY-MM-DD@revision")
    if separator and not re.fullmatch(r"[1-9][0-9]{0,9}", revision):
        raise ArchiveError("revision must be a positive integer")
    number = int(revision) if separator else None
    if number is not None and number > 2147483647:
        raise ArchiveError("revision is outside the archive integer range")
    return Selection(date.fromisoformat(day), number)


class _Parser(argparse.ArgumentParser):
    def error(self, _message):
        raise ArchiveError("invalid arguments, see --help")


def _scope_from_stdin():
    content = sys.stdin.read(129)
    try:
        if len(content) >= 129:
            raise ValueError
        owner, account = content.split()
        return UUID(owner), UUID(account)
    except ValueError:
        raise ArchiveError("scope input requires the owner and account UUIDs") from None


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument("--socket-dir", required=True, type=Path, help="local PostgreSQL socket directory")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--database", required=True)
    parser.add_argument("--reader", required=True, help="PostgreSQL read-only role")
    parser.add_argument("--baseline", required=True, help="YYYY-MM-DD[@revision]")
    parser.add_argument("--later", required=True, help="YYYY-MM-DD[@revision]")
    parser.add_argument(
        "--scope-stdin", action="store_true", help="read owner and account UUIDs from stdin",
    )
    try:
        args = parser.parse_args(argv)
        baseline, later = _selector(args.baseline), _selector(args.later)
        if not args.scope_stdin:
            raise ArchiveError("supply the authorized owner and account via --scope-stdin")
        owner, account = _scope_from_stdin()
        socket_dir = str(args.socket_dir)
        if not socket_dir.startswith("/") or "," in socket_dir or not args.socket_dir.is_dir():
            raise ArchiveError("use one existing absolute local socket directory")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,62}", name)
               for name in (args.database, args.reader)):
            raise ArchiveError("database and reader must be PostgreSQL names")
        if os.environ.get("PGHOSTADDR") or os.environ.get("PGSERVICE"):
            raise ArchiveError("clear PGHOSTADDR and PGSERVICE before using the local socket")
        if not 1 <= args.port <= 65535:
            raise ArchiveError("port is outside the valid range")
        import psycopg

        try:
            with psycopg.connect(
                host=socket_dir, port=args.port, dbname=args.database, user=args.reader,
                connect_timeout=5, options="-c default_transaction_read_only=on",
            ) as connection:
                result = compare_archive(
                    connection, baseline, later, owner=owner, account=account,
                )
        except psycopg.Error:
            raise ArchiveError("read-only archive query failed") from None
    except ArchiveError as exc:
        print(f"archive comparison error: {exc}", file=sys.stderr)
        return 2
    except ValueError:
        print("archive comparison error: invalid trade date", file=sys.stderr)
        return 2
    except ImportError:
        print("archive comparison error: use the repository backend environment", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
