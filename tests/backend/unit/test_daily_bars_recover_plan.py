"""只读恢复计划，使用一次性 PG、虚构行情和假传输。"""

# ruff: noqa: S101

import datetime as dt
import uuid
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import SecretStr
from sqlalchemy import insert, select, update

from app.cli import __main__ as cli
from app.config import Settings
from app.db.engine import engine_for
from app.db.tables.accounts import accounts, import_batches
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_lists
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.daily_bars_routine import ITEMS
from app.marketdata import daily_bars as market
from app.marketdata import daily_bars_recovery as rules
from app.marketdata.daily_bars_outbox import enqueue
from app.marketdata.quotes_read import _daily_closes
from app.workers import jobs
from tests.backend.unit import test_daily_bars_consumer_c2 as c2

c2_world = c2.world

DAY = dt.date(2026, 11, 30)
CREATED = dt.datetime.combine(DAY, dt.time(17, 15), BEIJING)
SCAN = (CREATED + dt.timedelta(days=1)).replace(hour=19)
A, B, C, OTHER = CODES = ("999991.SH", "999992.SH", "999993.SH", "999994.SH")
ONE, ZERO = Decimal(1), Decimal(0)


def _enqueue(world: SimpleNamespace, grant: fetcher.DailyBarsGrant) -> None:
    with world.engine.begin() as conn:
        assert (
            enqueue(
                conn,
                user_id=grant.user_id,
                trade_date=DAY,
                now=CREATED,
                grant_reader=lambda _: grant,
            )
            == 1
        )


@pytest.fixture
def plan(c2_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    world = c2_world
    world.grant = replace(world.grant, start=CREATED, end=SCAN + dt.timedelta(days=1))
    with world.engine.begin() as conn:
        for table in (accounts, import_batches, securities, watchlist_items):
            table.create(conn)
        assert conn.exec_driver_sql("SELECT to_regclass('app.import_batches')").scalar_one()
        conn.execute(
            insert(securities).values(
                type="stock", exchange="SH", name="fictional", board="main", listing_status="listed"
            ),
            [{"code": code} for code in CODES],
        )
        conn.execute(
            insert(watchlist_items).values(user_id=world.grant.user_id),
            [{"security_code": code} for code in (A, B, C)],
        )
        conn.execute(
            insert(trading_calendar),
            [
                {"date": date, "is_open": True}
                for date in (DAY - dt.timedelta(days=3), DAY, SCAN.date())
            ],
        )
    _enqueue(world, world.grant)
    monkeypatch.setattr(fetcher, "daily_universe", market.daily_universe)
    monkeypatch.setattr(daily_lists, "STOP", world.root / "STOP")
    for flag in ("HALT", "ROUTINE_HALT"):
        monkeypatch.setattr(fetcher, flag, world.root / getattr(fetcher, flag).name)
    world.blocked = Mock()
    for attribute, guard in (
        ("app.workers.jobs._redis", world.blocked.worker_redis),
        ("redis.Redis", world.blocked.redis),
        ("app.ingest.egress.mairui_get", world.blocked.egress),
    ):
        guard.side_effect = AssertionError("dry-run must not use Redis or egress")
        monkeypatch.setattr(attribute, guard)
    url = world.engine.url.render_as_string(hide_password=False)
    world.settings = Settings.model_construct(database_url=SecretStr(url))
    try:
        yield world
    finally:
        engine_for(url).dispose()


def _run(
    world: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    *flags: str,
    result: int = 0,
) -> tuple[str, dict[str, str]]:
    before = c2.facts(world)
    task_registry = jobs.TASKS.copy()
    status = cli.COMMANDS["daily-bars-recover"](
        ["--trade-date", str(DAY), *flags], now=SCAN, settings=world.settings
    )
    output = capsys.readouterr().out
    assert before == c2.facts(world)
    assert world.calls == []
    assert world.blocked.mock_calls == []
    assert task_registry == jobs.TASKS
    assert status == result, output
    if not result:
        assert "dry-run" in output.splitlines()
    return output, dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def test_recovery_has_only_read_only_entrypoint(
    plan: SimpleNamespace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    readonly = plan.engine.execution_options(postgresql_readonly=True)
    monkeypatch.setattr(jobs, "_engine", lambda _: readonly)
    _, fields = _run(plan, capsys)
    assert fields["requested_calls"] == "3"


def _bar(code: str, day: dt.date = DAY) -> market.DailyBar:
    return market.DailyBar(code, day, "none", ONE, ONE, ZERO, ONE, ONE, ONE, ONE, False)


def _seed(
    world: SimpleNamespace,
    *bars: market.DailyBar,
    source: str = "mairui",
    stamp: dt.datetime = CREATED,
    licence: uuid.UUID | None = None,
) -> None:
    with world.engine.begin() as conn:
        assert market.upsert_daily_bars(
            conn,
            market.DailyBarsResult(bars=bars),
            source=source,
            fetched_at=stamp,
            licence_id=(licence or world.grant.licence_id) if source == "mairui" else None,
        ).inserted == len(bars)


@pytest.mark.parametrize(
    "evidence",
    [
        "intraday",
        "future-to-query",
        "unverified-suspension",
        "unverified-zero-volume-suspension",
        "verified-suspension",
        "contradictory-suspension",
        "wrong-source",
        "wrong-licence",
        "incomplete-ohlc",
    ],
)
def test_dry_run_counts_closes_and_suspension(
    plan: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    evidence: str,
) -> None:
    zero = replace(_bar(B), close=ZERO, volume=ZERO)
    suspended = market.DailyBar(A, DAY, "none", None, None, None, None, None, None, None, True)
    verified = evidence == "verified-suspension"
    contradictory = evidence == "contradictory-suspension"
    if verified or contradictory:
        _seed(plan, _bar(A, DAY - dt.timedelta(days=3)))
        (item,) = c2.facts(plan)[0]
        bars = {A: replace(_bar(A), is_suspended=True) if contradictory else suspended, B: zero}
        assert (
            consumer.process(
                plan.engine,
                item.id,
                transport=lambda code, *_: (200, bars.get(code)),
                clock=lambda: CREATED,
                grant_reader=lambda _: plan.grant,
                stop=plan.root / "STOP",
                halt=plan.root / "HALT",
                continue_batches=True,
            )
            == "done"
        )
    else:
        stamp = {
            "intraday": CREATED.replace(hour=14, minute=59),
            "future-to-query": SCAN + dt.timedelta(seconds=1),
        }.get(evidence, CREATED)
        bar = {
            "unverified-suspension": suspended,
            "unverified-zero-volume-suspension": replace(suspended, volume=ZERO),
            "incomplete-ohlc": replace(_bar(A), high=None),
        }.get(evidence, _bar(A))
        _seed(
            plan,
            bar,
            stamp=stamp,
            source="tdx_local" if evidence == "wrong-source" else "mairui",
            licence=uuid.UUID(int=815) if evidence == "wrong-licence" else None,
        )
        _seed(plan, zero)
    _, fields = _run(plan, capsys)
    statuses = {
        "verified-suspension": "suspended_verified",
        "unverified-suspension": "suspension_unverified",
        "unverified-zero-volume-suspension": "suspension_unverified",
        "contradictory-suspension": "suspension_unverified",
    }
    status = statuses.get(evidence, "business_row_unreadable")
    assert fields["target"] == fields["target_union"] == "3"
    assert fields["terminal_readable"] == fields["terminal_readable_union"] == "1"
    assert fields["requested_calls"] == fields["estimated_calls"] == "1"
    assert fields["terminal_gap"] == fields["terminal_gap_union"] == ("1" if verified else "2")
    assert fields["suspended_verified"] == ("1" if verified else "0")
    assert fields["expected_close"] == fields["expected_close_union"] == ("2" if verified else "3")
    assert fields[f"{status}_owner_sum"] == fields[f"{status}_union"] == "1"
    assert fields["missing_owner_sum"] == fields["missing_union"] == "1"
    if status == "suspension_unverified":
        assert fields["unfillable_this_batch"] == "1"
        assert fields["unfillable_this_batch_reasons"] == "suspension_row_exists_unverified:1"
    owner, licence = plan.grant.user_id, plan.grant.licence_id
    with plan.engine.connect() as conn:
        row = conn.execute(
            select(daily_bars).where(
                daily_bars.c.code == A,
                daily_bars.c.trade_date == DAY,
            )
        ).one()
        assert rules.bar_status(conn, row, owner, str(licence), DAY, SCAN) == status
        visible = _daily_closes(conn, (A, B, C), licence, SCAN)
    assert {code for code, close in visible.items() if close.trade_date == DAY} == {B}


@pytest.mark.parametrize("available", [True, False], ids=["unreadable-row", "licence-unavailable"])
def test_zero_requests_still_reports_gap(
    plan: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    available: bool,
) -> None:
    _seed(plan, _bar(A), source="tdx_local")
    _seed(plan, _bar(B), _bar(C))
    if not available:
        with plan.engine.begin() as conn:
            conn.execute(update(licences).values(paused_until=SCAN + dt.timedelta(hours=1)))
    _, fields = _run(plan, capsys)
    reason, count = ("business_row_unreadable", "1") if available else ("licence_unavailable", "3")
    assert fields["expected_close"] == fields["expected_close_union"] == "3"
    assert (
        fields["terminal_readable"]
        == fields["terminal_readable_union"]
        == ("2" if available else "0")
    )
    assert fields["requested_calls"] == fields["estimated_calls"] == "0"
    assert fields[f"{reason}_owner_sum"] == fields[f"{reason}_union"] == count
    assert fields["terminal_gap"] == fields["terminal_gap_union"] == count
    assert fields["remaining_gap"] == count
    assert fields["remaining_gap_reasons"] == f"{reason}:{count}"


@pytest.mark.parametrize("second_original", [False, True], ids=["one-original", "ambiguous"])
def test_only_owner_with_original_routine_is_planned(
    plan: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    second_original: bool,
) -> None:
    initial_output, initial = _run(plan, capsys)
    owner = plan.grant
    second = replace(owner, user_id=uuid.UUID(int=814), licence_id=uuid.UUID(int=815))
    with plan.engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=second.user_id,
                username="fictional_overlap",
                display_name="fictional",
                role="user",
                status="approved",
                password_hash="unusable",  # noqa: S106 - inert fixture value
            )
        )
        conn.execute(
            insert(licences).values(id=second.licence_id, user_id=second.user_id, status="active")
        )
        conn.execute(insert(watchlist_items).values(user_id=second.user_id, security_code=OTHER))
        assert market.daily_universe(conn, second.user_id, DAY) == [OTHER]
    if second_original:
        _enqueue(plan, second)
        output, fields = _run(plan, capsys, result=1)
        assert "refused: original_owner_not_unique" in output
        assert fields == {}
        return

    expected = {str(owner.user_id): {"codes": [A, B, C], "licence_id": str(owner.licence_id)}}
    with plan.engine.connect() as conn:
        assert rules.targets(conn, DAY, SCAN) == expected
    output, after = _run(plan, capsys)
    assert output == initial_output
    assert after == initial
    assert after["scope_sha256"] == rules.digest(DAY, rules.TAG, expected)
    keys = (
        "target",
        "target_union",
        "terminal_gap",
        "expected_close",
        "estimated_calls",
        "estimated_calls_lower",
        "requested_calls",
        "requested_calls_union",
    )
    assert {after[key] for key in keys} == {"3"}
    assert (after["owners"], after["batches"], after["terminal_readable"]) == ("1", "1", "0")


@pytest.mark.parametrize(
    ("provenance", "expected_routine", "expected_original"),
    [
        pytest.param("wrong-created-day", False, False, id="wrong-created-day"),
        pytest.param("wrong-key", False, False, id="wrong-key"),
        pytest.param("closed-day", False, False, id="closed-day"),
        pytest.param("open-day", True, True, id="open-day"),
        pytest.param("empty-universe", True, True, id="empty-universe"),
        pytest.param("recovery", True, False, id="recovery"),
        pytest.param("codes_filter", False, False, id="codes_filter"),
    ],
)
def test_original_identity_matches_routine_definition(
    plan: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    provenance: str,
    expected_routine: bool,
    expected_original: bool,
) -> None:
    stats = {
        "empty-universe": {"universe": ""},
        "recovery": {"recovery": "fictional"},
        "codes_filter": {"codes_filter": [A]},
    }
    owner = plan.grant
    expected = {str(owner.user_id): {"codes": [A, B, C], "licence_id": str(owner.licence_id)}}
    with plan.engine.begin() as conn:
        if provenance in stats:
            conn.execute(
                update(pipeline_runs).values(stats=pipeline_runs.c.stats.concat(stats[provenance]))
            )
        elif provenance in {"closed-day", "open-day"}:
            conn.execute(
                update(trading_calendar)
                .where(trading_calendar.c.date == DAY)
                .values(is_open=provenance == "open-day")
            )
        else:
            changes = (
                {"created_at": SCAN.replace(hour=0, minute=1)}
                if provenance == "wrong-created-day"
                else {"idempotency_key": "fictional-nonroutine"}
            )
            conn.execute(update(outbox).values(**changes))
        (intent,) = conn.execute(ITEMS).mappings()
        is_routine = consumer.routine(conn, intent)
        assert is_routine is expected_routine
        original = is_routine and "recovery" not in intent["stats"]
        assert original is expected_original
        observed = rules.targets(conn, DAY, SCAN)
    if provenance == "closed-day":
        output, fields = _run(plan, capsys, result=1)
        assert "refused: trade-date is not an open trading day" in output
        assert fields == {}
    assert observed == (expected if original else {}), f"routine() returned {is_routine}"
    if provenance == "closed-day":
        return
    output, fields = _run(plan, capsys, result=int(not expected_original))
    if expected_original:
        assert fields["owners"] == "1"
    else:
        assert "refused: original_owner_not_unique" in output
        assert fields == {}
