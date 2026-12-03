"""Only the isolated, freshly migrated pg_engine database; no personal data or network."""

import datetime as dt
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import cast, func, insert, literal, select
from sqlalchemy.dialects.postgresql import JSONB

from app.cli import market_rule_seed as seed
from app.config_files import MarketRuleSegment
from app.db.tables.strategy import market_rule_versions as v
from app.market_rules.lots import lot_spec
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import pg_engine as pg_engine

ROOT = Path(__file__).resolve().parents[3] / "config"
DAYS = ["2023-04-10", "2023-08-28", "2026-07-06"]
APPLY = ["--apply", "--sha256", seed.SHA256]


def args(days):
    return [arg for day in days for arg in ("--effective-from", day)]


def command(days):
    return seed.main(["--config-dir", str(ROOT), *APPLY, *args(days)])


def test_invalid_arguments_do_not_echo_input(monkeypatch, capsys):
    monkeypatch.setattr(seed, "create_engine", lambda *a, **kw: pytest.fail("must stay offline"))
    for flags in (
        ["--created-at", "synthetic-value"],
        ["--synthetic-flag=synthetic-value"],
        ["--apply=synthetic-value"],
        ["--effective-from"],
    ):
        with pytest.raises(SystemExit) as exc:
            seed.main(flags)
        assert exc.value.code == 2
        out, err = capsys.readouterr()
        assert not out and err == "规则登记参数无效，请用 --help 查看用法。\n"


def test_offline_requires_exact_bytes_and_confirmation(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(seed, "create_engine", lambda *a, **kw: pytest.fail("must stay offline"))
    monkeypatch.setenv("CONFIG_DIR", str(ROOT))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert seed.main([]) == 0
    output = capsys.readouterr().out
    assert all(day in output for day in DAYS) and seed.SHA256 in output
    assert "全局" in output and "未核实" in output and "不可修改或删除" in output
    assert seed.main(args(DAYS[-1:])) == 0
    assert DAYS[0] not in capsys.readouterr().out
    for flags in (
        ["--apply"],
        APPLY,
        ["--apply", *args(DAYS)],
        [*APPLY, *args(DAYS)],
        [*APPLY, "--sha256", seed.SHA256, *args(DAYS)],
        [*APPLY, *args([DAYS[0]] * 2)],
        args(["2030-01-01"]),
        args(["20260706"]),
    ):
        assert seed.main(flags) != 0
    cfg = ["--config-dir", str(tmp_path)]
    assert seed.main(cfg) != 0
    raw = (ROOT / "market_rules.yaml").read_bytes()
    for changed in (raw.replace(b"buy_lot: 100", b"buy_lot: 200"), raw + b"\n", b"bad yaml"):
        (tmp_path / "market_rules.yaml").write_bytes(changed)
        assert seed.main([*cfg, *APPLY, *args(DAYS)]) != 0
        assert seed.main([*cfg, "--sha256", hashlib.sha256(changed).hexdigest()]) != 0
    with pytest.raises(seed.RegistrationError):
        seed._apply(bytearray(raw), DAYS, seed.SHA256)


@pytest.fixture
def db(pg_engine, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", pg_engine.url.render_as_string(hide_password=False))
    return pg_engine


def rows(db):
    with db.connect() as conn:
        return conn.execute(select(v).order_by(v.c.effective_from)).all()


def test_subset_visibility_and_retry(db):
    with db.connect() as conn:
        cutoff = conn.scalar(select(func.clock_timestamp()))
    assert command(DAYS[:1]) == 1 and rows(db) == []
    assert command(DAYS[-1:]) == 0
    (current,) = rows(db)
    assert current.created_at > cutoff and current.source_note == seed.SOURCE
    assert command([DAYS[0]]) == 1  # missing intervening stamp duty change
    assert rows(db) == [current]
    assert command(DAYS) == 0
    registered = rows(db)
    assert registered[-1] == current
    assert registered[0].created_at == registered[1].created_at > cutoff
    assert command(DAYS[::-1]) == 0 and rows(db) == registered
    with db.connect() as conn:
        # Same two boundaries as plans.generation. No visibility at an old cutoff.
        def read(day, at):
            return conn.execute(
                select(v)
                .where(v.c.effective_from <= day, v.c.created_at <= at)
                .order_by(v.c.effective_from.desc())
                .limit(1)
            ).first()

        assert read(current.effective_from, cutoff) is None
        assert read(dt.date(2023, 4, 9), registered[0].created_at) is None
        for row in registered:
            got = read(row.effective_from, row.created_at)
            assert row == got
            segment = MarketRuleSegment.model_validate(got.rules)
            assert segment.effective_from == row.effective_from
            assert segment.fees.commission_rate_default_pct is None
            assert lot_spec(segment, board="star", security_type="stock").min_buy == 200


@pytest.mark.parametrize("conflict", ["source", "nested", "precision", "alien", "future"])
def test_conflict_anywhere_preserves_registry(db, conflict):
    day = dt.date.fromisoformat(DAYS[0])
    raw = (ROOT / "market_rules.yaml").read_bytes()
    body = json.loads(seed._rules(raw)[day])
    if conflict == "nested":
        body["risk_warning"]["applies_to_boards"].clear()
    if conflict == "precision":
        exact = json.dumps(body).replace("0.001", "0.001000000000000000001")
        assert json.loads(exact) == body and exact != json.dumps(body)
        body = cast(literal(exact), JSONB)
    with db.begin() as conn:
        now = conn.scalar(select(func.clock_timestamp()))
        conn.execute(
            insert(v).values(
                id=uuid4(),
                effective_from=day if conflict != "alien" else day + dt.timedelta(days=1),
                source_note="other" if conflict == "source" else seed.SOURCE,
                rules=body,
                created_at=now + dt.timedelta(days=1) if conflict == "future" else now,
            )
        )
    before = rows(db)
    assert command(DAYS[-1:]) == 1
    assert command(DAYS) == 1 and rows(db) == before


def test_matching_but_backdated_version_is_not_a_valid_retry(db):
    day = dt.date.fromisoformat(DAYS[-1])
    content = seed._rules((ROOT / "market_rules.yaml").read_bytes())[day]
    with db.begin() as conn:
        conn.execute(
            insert(v).values(
                id=uuid4(),
                effective_from=day,
                rules=json.loads(content),
                source_note=seed.SOURCE,
                created_at=dt.datetime(2020, 1, 1, tzinfo=dt.UTC),
            )
        )
    before = rows(db)
    assert command(DAYS[-1:]) == 1
    assert command(DAYS) == 1 and rows(db) == before


def test_database_before_source_commit_refused(db, monkeypatch):
    assert seed.SOURCE_COMMITTED_AT.timestamp() == 1796260047
    with db.connect() as conn:
        future = conn.scalar(select(func.clock_timestamp())) + dt.timedelta(days=1)
    monkeypatch.setattr(seed, "SOURCE_COMMITTED_AT", future)
    assert command(DAYS) == 1 and rows(db) == []


def test_write_time_before_source_rolls_back(db, monkeypatch):
    earlier = seed.SOURCE_COMMITTED_AT - dt.timedelta(microseconds=1)
    clock = SimpleNamespace(
        clock_timestamp=func.clock_timestamp, statement_timestamp=lambda: literal(earlier)
    )
    monkeypatch.setattr(seed, "func", clock)
    assert command(DAYS) == 1 and rows(db) == []


def test_batch_failure_and_concurrent_retries(db):
    with db.begin() as conn:
        conn.exec_driver_sql(
            "ALTER TABLE app.market_rule_versions ADD CONSTRAINT synthetic_failure "
            "CHECK (effective_from <> DATE '2023-08-28')"
        )
    assert command(DAYS) == 1 and rows(db) == []
    with db.begin() as conn:
        conn.exec_driver_sql(
            "ALTER TABLE app.market_rule_versions DROP CONSTRAINT synthetic_failure"
        )
    start = Barrier(2)
    raw = (ROOT / "market_rules.yaml").read_bytes()

    def apply():
        start.wait(timeout=5)
        return seed._apply(raw, DAYS, seed.SHA256)

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(apply) for _ in range(2)]
        assert sorted(f.result(timeout=12) for f in futures) == [0, 3]
    assert len(rows(db)) == 3
