"""Legacy routine and listed HALT matching in a disposable PG with synthetic intents."""

import datetime as dt
import uuid
from dataclasses import replace
from types import SimpleNamespace

import pytest
from app.cli.daily_bars_halt_clear import main as inspect_halts
from app.db.tables.daily_bars import outbox
from app.db.tables.market import trading_calendar
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata.daily_bars_outbox import enqueue
from sqlalchemy import insert, select, update

from tests.backend.unit import test_daily_bars_consumer_c2 as c2

c2_world = c2.world

DAY = dt.date(2026, 11, 30)
CREATED = dt.datetime.combine(DAY, dt.time(17, 15), BEIJING)
LEGACY_ERROR = "daily_bars_uncertain_attempt_no_retry"


@pytest.fixture
def halt_world(c2_world: SimpleNamespace) -> SimpleNamespace:
    world = c2_world
    world.grant = replace(world.grant, start=CREATED, end=CREATED + dt.timedelta(hours=1))
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
    return world


def _enqueue(world: SimpleNamespace, seq: int, *, listed: bool) -> uuid.UUID:
    with world.engine.begin() as conn:
        assert enqueue(
            conn,
            user_id=world.grant.user_id,
            trade_date=DAY,
            now=CREATED,
            grant_reader=lambda _: world.grant,
            batch_kind="backfill" if listed else "daily",
            window_trading_days=1 if listed else None,
            batch_seq=seq,
            universe="listed_sh_sz" if listed else None,
        ) == 1
        return conn.execute(
            select(outbox.c.id).where(outbox.c.batch_seq == seq)
        ).scalar_one()


def _inspect(world: SimpleNamespace, scope: str, item_id: uuid.UUID | None = None) -> int:
    args = ["--approval", "fictional-inspection", "--scope", scope]
    if item_id is not None:
        args.extend(["--id", str(item_id)])
    return inspect_halts(
        args, engine=world.engine, stop=world.root / "STOP", halt=world.root / "HALTED"
    )


@pytest.mark.parametrize("scope", ["routine", "listed"])
def test_legacy_halted_rows_match_only_their_scope(halt_world, capsys, scope):
    world = halt_world
    routine_id = _enqueue(world, 0, listed=False)
    listed_id = _enqueue(world, 1, listed=True)
    with world.engine.begin() as conn:
        conn.execute(
            update(outbox)
            .where(outbox.c.id.in_([routine_id, listed_id]))
            .values(status="halted", error_code=LEGACY_ERROR)
        )
    before = c2.facts(world)
    assert all("recovery_hard_halt" not in run.stats for run in before[1])

    target, other = (routine_id, listed_id) if scope == "routine" else (listed_id, routine_id)
    assert _inspect(world, scope, target) == 0
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == [str(target)]
    assert _inspect(world, scope, other) == 6
    assert (c2.facts(world), world.calls) == (before, [])
