"""真 PG 只读 CLI 验收。所有写入仅用于随机隔离 schema 中的虚构夹具。"""

# ruff: noqa: ANN401, S101
from __future__ import annotations

import datetime as dt
import inspect
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
from psycopg.errors import ReadOnlySqlTransaction
from sqlalchemy import Connection, Engine, delete, insert, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, DBAPIError, OperationalError
from sqlalchemy.schema import CreateSchema, DropSchema

from app.cli import daily_bars_gaps as cli
from app.db.tables.accounts import (
    accounts,
    broker_position_snapshot_items,
    broker_position_snapshots,
    import_batches,
    opening_positions,
    trades,
)
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_holds, user_data_licence_status
from app.db.tables.market import daily_bars, minute_bars, securities, trading_calendar
from app.db.tables.market import security_listing_status_history as listing_history
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.users import users
from app.ingest import egress
from app.marketdata import daily_bars_outbox, quotes_read
from app.marketdata.daily_bars_gaps import Coverage, ScopeReport, scan
from app.marketdata.daily_finality import BEIJING
from app.workers import jobs

LATEST = dt.date(2026, 12, 1)
MONDAY = LATEST - dt.timedelta(days=1)
DAYS = [LATEST - dt.timedelta(days=i) for i in reversed(range(28))]
OPEN = [day for day in DAYS if day.weekday() < 5]
NOW = dt.datetime.combine(LATEST, dt.time(19), BEIJING)
CODES = [f"68999{i}.SH" for i in range(1, 6)]
OTHER, OLD = "689996.SH", "689997.SH"
OWNER, LICENCE = uuid4(), uuid4()
OHLC = dict.fromkeys(("open", "high", "low", "close"), 10)
Run = Callable[..., Any]


@pytest.fixture(autouse=True)
def no_egress(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    mocks = []
    for module, name in (
        (egress, "mairui_get"),
        (daily_bars_outbox, "enqueue"),
        (jobs, "_push"),
        (httpx.Client, "send"),
        (httpx.AsyncClient, "send"),
    ):
        mock = Mock(side_effect=AssertionError(name))
        monkeypatch.setattr(module, name, mock)
        mocks.append(mock)
    yield
    for mock in mocks:
        mock.assert_not_called()


@pytest.fixture
def pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    preset = os.getenv("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置", pytrace=False)
    try:
        url = make_url(preset)
    except (ArgumentError, ValueError):
        pytest.fail("测试 PG DSN 格式不合规", pytrace=False)
    if (
        url.drivername not in {"postgresql", "postgresql+psycopg", "postgresql+psycopg2"}
        or not url.host or url.port is None or not 1 <= url.port <= 65535
        or not url.database or url.query
    ):
        pytest.fail("测试 PG DSN 格式不合规", pytrace=False)
    engine = sa.create_engine(url.set(drivername="postgresql+psycopg"),
                              connect_args={"connect_timeout": 2})
    schema = "gap_n1_" + uuid4().hex
    isolated = engine.execution_options(schema_translate_map={"app": schema, "market": schema})
    monkeypatch.setattr(user_data_licence_status, "_use_schema_map", True)

    @sa.event.listens_for(isolated, "before_cursor_execute")
    def guard(_conn: Connection, _cursor: object, statement: str, *_args: object) -> None:
        assert "app." not in statement
        assert "market." not in statement

    try:
        try:
            conn = isolated.connect()
        except (DBAPIError, OSError):
            pytest.fail("隔离测试 PG 无法连接", pytrace=False)
        with conn, conn.begin():
            conn.execute(CreateSchema(schema))
            # 复制查询依赖的列和类型，隔离迁移、触发器与生产表。
            metadata = sa.MetaData()
            for table in (
                accounts, broker_position_snapshot_items, broker_position_snapshots,
                import_batches, opening_positions, trades, outbox, user_data_licence_status,
                user_data_licence_holds, daily_bars, minute_bars, securities,
                listing_history, trading_calendar, pipeline_runs, watchlist_items, data_snapshots,
                users,
            ):
                columns = [sa.Column(col.name, col.type) for col in table.c]
                sa.Table(table.name, metadata, *columns, schema=schema)
            metadata.create_all(conn)
        monkeypatch.setenv("DATABASE_URL", "isolated-test-engine")
        try:
            yield isolated
        finally:
            with engine.begin() as conn:
                conn.execute(DropSchema(schema, cascade=True))
    finally:
        engine.dispose()


@pytest.mark.parametrize(("preset", "message"), [
    (None, "未设置"),
    ("not-a-url", "格式不合规"),
    ("postgresql://localhost:not-a-port/aia", "格式不合规"),
    ("postgresql://localhost/aia", "格式不合规"),
    ("sqlite://localhost:15433/aia", "格式不合规"),
    ("postgresql://localhost:15433/aia", "无法连接"),
])
def test_pg_fixture_fails(
    monkeypatch: pytest.MonkeyPatch, preset: str | None, message: str,
) -> None:
    if preset is None:
        monkeypatch.delenv("AIA_TEST_DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("AIA_TEST_DATABASE_URL", preset)
    endpoints = []

    def cannot_connect(engine: Engine) -> Connection:
        endpoints.append((engine.url.host, engine.url.port))
        raise OperationalError(None, None, OSError("模拟连接失败"))

    monkeypatch.setattr(Engine, "connect", cannot_connect)
    # Require the precise pytest failure outcome for bad setup.
    with pytest.raises(BaseException, match=message) as result:
        next(inspect.unwrap(pg)(monkeypatch))
    assert isinstance(result.value, pytest.fail.Exception)
    assert endpoints == ([("localhost", 15433)] if message == "无法连接" else [])


def at(day: dt.date, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute), BEIJING)


def seed(pg: Engine, *, gaps: bool = False, lifecycle: bool = False) -> None:
    start = at(OPEN[0], 0)
    account, snapshot, batch = uuid4(), uuid4(), uuid4()
    source = {"source": "mairui", "source_licence_id": LICENCE, **OHLC}
    with pg.begin() as conn:
        conn.execute(insert(trading_calendar), [
            {"date": day, "is_open": day in OPEN} for day in DAYS
        ])
        conn.execute(insert(users).values(id=OWNER, status="approved", created_at=start))
        conn.execute(user_data_licence_status.insert().values(
            id=LICENCE, user_id=OWNER, provider="mairui", status="active",
            created_at=start, status_changed_at=start,
        ))
        conn.execute(insert(securities), [
            {
                "code": code, "type": "stock", "exchange": "SH",
                "listing_status": "delisted" if code == OLD and lifecycle else "listed",
                "list_date": MONDAY if lifecycle and code == CODES[0] else OPEN[0],
                "delist_date": LATEST if lifecycle and code == OLD else None,
            }
            for code in [*CODES, OTHER, OLD]
        ])
        conn.execute(insert(watchlist_items), [
            {"user_id": OWNER, "security_code": code, "added_at": NOW if i == 0 else start,
             "removed_at": None}
            for i, code in enumerate(CODES[:-1])
        ] + ([{"user_id": OWNER, "security_code": OLD, "added_at": start, "removed_at": NOW}]
             if lifecycle else []))
        conn.execute(insert(accounts).values(id=account, user_id=OWNER, created_at=start))
        conn.execute(insert(import_batches).values(id=batch, status="committed"))
        conn.execute(insert(broker_position_snapshots).values(
            id=snapshot, account_id=account, version_no=1, created_at=start, import_batch_id=batch,
        ))
        conn.execute(insert(broker_position_snapshot_items).values(
            snapshot_id=snapshot, security_code=CODES[-1], quantity=10,
        ))
        # 仅隔离 schema 的虚构行情夹具，无生产写入口。
        conn.execute(insert(daily_bars).values(adj_type="none", is_suspended=False, volume=10,
                                               **source), [
            {"code": code, "trade_date": day, "fetched_at": at(day, 17, 20)}
            for day in OPEN for code in CODES
            if not (gaps and (day == MONDAY or (day == LATEST and code == CODES[-1])))
        ])
        labels = [at(LATEST, hour, minute) + dt.timedelta(minutes=i)
                  for hour, minute in ((9, 31), (13, 1)) for i in range(120)]
        conn.execute(insert(minute_bars).values(revision=0, is_final=False,
                                                fetched_at=at(LATEST, 15, 5), **source), [
            {
                "code": code, "ts": label, "row_id": uuid4(),
                "volume": 0 if i == 0 else 10, "amount": 0 if i == 0 else 100,
            }
            for code in CODES
            for i, label in enumerate(labels)
        ])


@pytest.fixture
def run(
    pg: Engine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Run:
    monkeypatch.setattr(cli, "engine_for", lambda _url: pg)

    def report(*args: str, now: dt.datetime = NOW) -> Any:
        assert cli.main(list(args), now=now) == 0
        output = capsys.readouterr().out
        return json.loads(output) if "md" not in args and "both" not in args else output

    return report


def test_baseline(pg: Engine, run: Run) -> None:
    seed(pg, gaps=True)
    assert run()["current"]["totals"]["daily"]["terminal_readable"]["bars"] == 94
    early_day = dt.date(2026, 11, 13)
    with pg.begin() as conn:
        conn.execute(update(daily_bars).where(daily_bars.c.trade_date == early_day)
                     .values(fetched_at=at(early_day, 15, 6)))
        conn.execute(update(daily_bars).where(daily_bars.c.trade_date == LATEST)
                     .values(fetched_at=at(LATEST, 17, 10)))
    report = run()
    current = report["current"]
    assert report["requested_trading_days"] == 20
    before, latest = current["days"][-2:]
    assert before["date"] == str(MONDAY)
    assert before["daily"]["terminal_readable"]["missing"] == 5
    assert latest["date"] == str(LATEST)
    assert latest["daily"]["terminal_readable"]["missing"] == 1
    assert latest["minute"]["terminal_readable"]["missing"] == 0
    assert latest["minute"]["has_rows"]["rows"] == 1200
    assert current["totals"]["daily"]["denominator_symbol_days"] == 100
    totals = current["totals"]["daily"]["terminal_readable"]
    assert totals["bars"] == 89
    assert totals["missing"] == 6
    assert totals["early_final_unverified_symbol_days"] == 5
    assert latest["daily"]["terminal_readable"]["bars"] == 4
    assert all(
        end < str(early_day) or start > str(early_day)
        for intervals in current["gap_intervals"]["daily"].values()
        for start, end in intervals
    )
    assert current["daily_early_final_unverified"] == [
        {"date": str(early_day), "owner_id": str(OWNER), "code": code,
         "reason": "daily_early_final_unverified", "enqueue_eligible": False}
        for code in CODES
    ]
    assert report["read_side_sha"] == "8315c766"
    assert report["read_side_predicate"] == "final_daily_bar_clause"
    assert report["daily_final_after_beijing"] == "17:10:00"
    assert report["daily_final_after_mst"] == "02:10"
    assert report["deployed_read_side"] == {
        "shas": ["b7dc78c4", "8e99f0d6"], "final_after_beijing": "15:00",
        "final_after_mst": "00:00",
    }
    assert current["totals"]["minute"]["terminal_readable"]["missing"] == 22800
    assert report["market"]["totals"]["daily"]["denominator_symbol_days"] == 140
    assert report["requested_calls"] == 0
    assert report["batch_counts"]["gap_count"] == {"daily": 6, "minute": 95}
    assert "enqueue_eligible=false" in run("--format", "md")

    with pg.connect() as conn:
        for day, expected in ((early_day, set()), (LATEST, set(CODES[:-1]))):
            closes = quotes_read._daily_closes(conn, tuple(CODES), LICENCE, at(day, 17, 10))
            assert {code for code, row in closes.items() if row.trade_date == day} == expected


@pytest.mark.parametrize(("day", "daily", "minute"), [(MONDAY, 5, 5), (LATEST, 1, 0)])
def test_batch_counts(pg: Engine, run: Run, day: dt.date, daily: int, minute: int) -> None:
    seed(pg, gaps=True)
    with pg.begin() as conn:
        conn.execute(update(watchlist_items).values(added_at=at(OPEN[0], 0)))
    report = run("--days", "1", now=at(day, 19))
    assert report["batch_counts"] == {
        "gap_count": {"daily": daily, "minute": minute},
        "deduped_enqueued": 0,
        "requests": 0,
        "receipts": 0,
        "filled": 0,
        "terminal_readable_target_days": 0,
    }
    assert "只读 dry-run" in report["batch_counts_notes"]
    assert report["requested_calls"] == 0
    markdown = run("--days", "1", "--format", "md", now=at(day, 19))
    assert (
        f"gap_count（日线={daily}，分钟={minute}），deduped_enqueued=0，requests=0，"
        "receipts=0，filled=0，terminal_readable_target_days=0"
    ) in markdown.splitlines()


def test_batch_targets_match_owner_and_frequency() -> None:
    other_owner = uuid4()
    daily, minute = Coverage(), Coverage()
    daily.gap_targets.update((OWNER, code) for code in CODES[:3])
    daily.gap_targets.add((other_owner, CODES[0]))
    minute.gap_targets.add((OWNER, CODES[0]))
    daily.readable_targets.update({(OWNER, CODES[0]), (other_owner, CODES[1])})
    minute.readable_targets.update({(OWNER, CODES[0]), (OWNER, CODES[2])})
    scope = ScopeReport()
    scope.add(LATEST, daily, minute)
    assert scope.gap_count == {"daily": 3, "minute": 1}
    assert scope.terminal_readable_target_days == 1


def test_intervals(pg: Engine, run: Run) -> None:
    seed(pg, gaps=True)
    intervals = run("--days", "3")["current"]["gap_intervals"]
    assert intervals["daily"][CODES[0]] == [[str(MONDAY), str(MONDAY)]]
    assert intervals["daily"][CODES[-1]] == [[str(MONDAY), str(LATEST)]]
    assert intervals["minute"][CODES[-1]] == [[str(OPEN[-3]), str(MONDAY)]]
    assert run("--days", "1")["current"]["gap_intervals"]["daily"] == {
        CODES[-1]: [[str(LATEST), str(LATEST)]]
    }
    with pg.begin() as conn:
        conn.execute(delete(trading_calendar).where(
            trading_calendar.c.date == MONDAY - dt.timedelta(days=1),
        ))
    report = run("--days", "3")
    assert report["issues"]["calendar_not_covered"] == 1
    assert report["current"]["gap_intervals"]["minute"][CODES[-1]] == [
        [str(OPEN[-3]), str(OPEN[-3])], [str(MONDAY), str(MONDAY)],
    ]


@pytest.mark.parametrize(("hour", "minute", "expected"), [
    (14, 59, OPEN[-3:-1]), (15, 0, OPEN[-2:]), (15, 1, OPEN[-2:]),
])
def test_closed_session_window(
    pg: Engine, run: Run, hour: int, minute: int, expected: list[dt.date],
) -> None:
    seed(pg, gaps=True)
    report = run("--days", "2", now=at(LATEST, hour, minute).astimezone(dt.UTC))
    assert report["known_trading_days"] == 2
    assert report["calendar_uncovered_dates"] == 0
    for scope in ("current", "historical", "market"):
        assert [row["date"] for row in report[scope]["days"]] == list(map(str, expected))


def test_complete_readonly(pg: Engine, run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(pg)

    @contextmanager
    def connect() -> Iterator[Mock]:
        with pg.connect() as live:
            # Make the returned connection distinct while applying the real PG options.
            unconfigured = Mock(spec=Connection)
            unconfigured.execution_options.side_effect = live.execution_options
            yield unconfigured

    def checked(conn: Connection, *args: Any, **kwargs: Any) -> Any:
        assert conn.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
        assert conn.exec_driver_sql("SHOW transaction_isolation").scalar_one() == "repeatable read"
        with pytest.raises(DBAPIError) as error, conn.begin_nested():
            conn.execute(insert(trading_calendar).values(date=LATEST, is_open=True))
        assert isinstance(error.value.orig, ReadOnlySqlTransaction)
        return scan(conn, *args, **kwargs)

    cli_engine = Mock(spec=Engine)
    cli_engine.connect.side_effect = connect
    monkeypatch.setattr(cli, "engine_for", lambda _url: cli_engine)
    monkeypatch.setattr(cli, "scan", checked)
    both = run("--days", "1", "--format", "both")
    document, markdown = both.split("\n\n# 行情缺口", 1)
    report = json.loads(document)
    assert report["current"]["gap_intervals"] == {"daily": {}, "minute": {}}
    minute = report["current"]["days"][0]["minute"]
    terminal = minute["terminal_readable"]
    assert terminal["bars"] == terminal["expected"] == 5 * 240
    assert terminal["missing"] == terminal["pending_symbol_days"] == 0
    assert minute["as_of_backtestable"]["bars"] == 0
    assert minute["as_of_backtestable"]["reference_only"] is True
    assert report["requested_calls"] == 0
    assert "| 有行 | 终端可读 | 当时可回测（分钟仅供参考） |" in markdown


def test_lifecycle_and_history(pg: Engine, run: Run) -> None:
    seed(pg, lifecycle=True)
    report = run("--days", "3")
    current, historical = report["current"]["days"], report["historical"]["days"]
    assert [d["daily"]["denominator_symbol_days"] for d in current] == [4, 5, 5]
    assert [d["daily"]["denominator_symbol_days"] for d in historical] == [1, 1, 0]
    assert OLD not in report["current"]["gap_intervals"]["daily"]
    assert report["historical"]["gap_intervals"]["daily"][OLD] == [
        [str(OPEN[-3]), str(MONDAY)]
    ]
    assert current[-2]["daily"]["as_of_backtestable"]["bars"] == 3


def test_list_date_unknown(pg: Engine, run: Run) -> None:
    seed(pg, gaps=True, lifecycle=True)
    code = CODES[-1]
    with pg.begin() as conn:
        conn.execute(update(securities).where(securities.c.code.in_((code, OLD)))
                     .values(list_date=None))
        conn.execute(insert(listing_history).values(
            code=OLD, listing_status="listed", valid_from=OPEN[0], valid_until=LATEST,
        ))

    report = run("--days", "2")
    current, historical, market = (report[key] for key in ("current", "historical", "market"))
    for kind in ("daily", "minute"):
        assert current["totals"][kind]["denominator_symbol_days"] == 10
        assert historical["totals"][kind]["denominator_symbol_days"] == 1
        assert market["totals"][kind]["denominator_symbol_days"] == 13
    assert current["gap_intervals"]["daily"][code] == [[str(MONDAY), str(LATEST)]]
    assert current["gap_intervals"]["minute"][code] == [[str(MONDAY), str(MONDAY)]]
    assert historical["gap_intervals"]["daily"][OLD] == [[str(MONDAY), str(MONDAY)]]
    assert current["list_date_unknown"] == {code: 2}
    assert historical["list_date_unknown"] == {OLD: 1}
    assert market["list_date_unknown"] == {code: 2, OLD: 1}
    markdown = run("--days", "2", "--format", "md")
    assert "### 上市日未知（list_date_unknown）" in markdown
    assert f"- {code} × 2 日" in markdown


def test_auction_and_special_day(pg: Engine, run: Run) -> None:
    seed(pg)
    flags = ("--days", "1")
    m = minute_bars.c
    labels = [at(LATEST, 14, 58), at(LATEST, 14, 59), at(LATEST, 15)]
    rows = [sa.and_(m.code == code, m.ts == label)
            for code, label in zip(CODES[:3], labels, strict=True)]
    with pg.begin() as conn:
        conn.execute(update(minute_bars).where(rows[0]).values(is_final=None))
    for removed, missing in (([], 0), (rows[:1], 1), (rows[1:], 3)):
        if removed:
            with pg.begin() as conn:
                conn.execute(delete(minute_bars).where(sa.or_(*removed)))
        report = run(*flags)
        assert report["batch_counts"]["gap_count"] == {"daily": 0, "minute": missing}
        assert report["batch_counts"]["terminal_readable_target_days"] == 0
        current = report["current"]
        minute = current["days"][0]["minute"]
        assert minute["terminal_readable"]["bars"] == 1200 - missing
        assert minute["terminal_readable"]["missing"] == missing
        assert minute["as_of_backtestable"]["bars"] == 0
        assert list(current["gap_intervals"]["minute"]) == CODES[:missing]
    report = run(*flags, "--special-minute-day", f"{LATEST}=虚构时段通知")
    special = report["current"]["days"][0]["minute"]
    assert special["terminal_readable"]["special_session_symbol_days"] == 5
    assert special["terminal_readable"]["missing"] == 0
    assert special["has_rows"]["rows"] == 1197
    assert "虚构时段通知" in run(
        *flags, "--format", "md", "--special-minute-day", f"{LATEST}=虚构时段通知"
    )


def test_entrypoint_help(capsys: pytest.CaptureFixture[str]) -> None:
    from app.cli.__main__ import main

    with pytest.raises(SystemExit) as result:
        main(["daily-bars-gaps", "--help"])
    assert result.value.code == 0
    assert "daily-bars-gaps" in capsys.readouterr().out


def test_visibility(pg: Engine, run: Run) -> None:
    seed(pg)
    d, m = daily_bars.c, minute_bars.c
    with pg.begin() as conn:
        for code, stamp in zip(
            CODES,
            [at(LATEST, 14, 59), at(LATEST, 15), at(LATEST, 15, 6),
             at(LATEST, 17, 9), at(LATEST, 17, 10)],
            strict=True,
        ):
            conn.execute(update(daily_bars).where(
                d.code == code, d.trade_date == LATEST,
            ).values(fetched_at=stamp))
        code, label = CODES[1], at(LATEST, 9, 31)
        conn.execute(update(minute_bars).where(m.code == code, m.ts == label).values(is_final=True))
        conn.execute(insert(minute_bars).values(
            code=code, ts=label, source="mairui", source_licence_id=LICENCE,
            is_final=False, revision=1, row_id=uuid4(), fetched_at=at(LATEST, 18),
            **OHLC,
        ))
    report = run("--days", "1", now=at(LATEST, 17, 10))
    scope = report["current"]
    row = scope["days"][0]
    assert row["daily"]["has_rows"] == {"rows": 4, "symbol_days": 4, "no_row_symbol_days": 1}
    assert row["daily"]["terminal_readable"]["bars"] == 1
    assert row["daily"]["terminal_readable"]["missing"] == 1
    assert scope["gap_intervals"]["daily"] == {CODES[0]: [[str(LATEST), str(LATEST)]]}
    assert report["batch_counts"]["gap_count"]["daily"] == 1
    assert [(item["code"], item["enqueue_eligible"])
            for item in scope["daily_early_final_unverified"]] == [
        (code, False) for code in CODES[1:4]
    ]
    assert row["daily"]["as_of_backtestable"]["bars"] == 0
    assert row["minute"]["has_rows"]["rows"] == 1201
    assert row["minute"]["terminal_readable"]["bars"] == 1200
    assert row["minute"]["as_of_backtestable"]["bars"] == 1
    early = run("--days", "1", now=at(LATEST, 17, 9))["current"]["days"][0]
    terminal = early["daily"]["terminal_readable"]
    assert terminal["early_final_unverified_symbol_days"] == 3
    assert terminal["pending_symbol_days"] == 2
    assert terminal["missing"] == terminal["bars"] == 0
    markdown = run("--days", "1", "--format", "md")
    assert "early_not_final" in markdown
    assert "15:00 ≤ fetched_at < 17:10" in markdown

    with pg.begin() as conn:
        latest = d.trade_date == LATEST
        conn.execute(update(daily_bars).where(latest, d.code == CODES[1])
                     .values(source_licence_id=uuid4()))
        conn.execute(update(daily_bars).where(latest, d.code == CODES[2]).values(open=None))
        conn.execute(update(daily_bars).where(latest, d.code == CODES[-1])
                     .values(fetched_at=at(LATEST, 20)))
    scope = run("--days", "1")["current"]
    assert [item["code"] for item in scope["daily_early_final_unverified"]] == [CODES[3]]
    terminal = scope["days"][0]["daily"]["terminal_readable"]
    assert terminal["bars"] == 0
    assert terminal["missing"] == 4


def test_verified_suspension(pg: Engine, run: Run) -> None:
    seed(pg)
    codes = CODES[1:3]
    run_id = uuid4()
    with pg.begin() as conn:
        conn.execute(update(daily_bars).where(
            daily_bars.c.code.in_(codes), daily_bars.c.trade_date == LATEST,
        ).values(is_suspended=True, volume=0))
        conn.execute(delete(minute_bars).where(minute_bars.c.code == codes[0]))
        conn.execute(insert(pipeline_runs).values(
            id=run_id, kind="daily_batch", step="daily_bars.fetch", run_date=LATEST, status="ok",
            stats={"user_id": str(OWNER), "reserved": 2, "settled": 2, "inserted": 2,
                   "plan": [[code, str(LATEST), str(LATEST)] for code in codes]},
        ))
        conn.execute(insert(outbox).values(
            pipeline_run_id=run_id, user_id=OWNER, source_licence_id=LICENCE,
            trade_date=LATEST, status="done", receipt_digest="fictional",
            attempted_at=at(LATEST, 17, 15), finished_at=at(LATEST, 17, 25),
        ))
    report = run("--days", "1")
    assert report["batch_counts"]["gap_count"] == {"daily": 0, "minute": 0}
    row = report["current"]["days"][0]
    assert row["daily"]["terminal_readable"]["suspended_symbol_days"] == 2
    assert row["daily"]["terminal_readable"]["expected"] == 3
    assert row["minute"]["terminal_readable"]["suspended_symbol_days"] == 1
    assert row["minute"]["terminal_readable"]["expected"] == 720
    assert row["minute"]["terminal_readable"]["missing"] == 0
    assert row["minute"]["issues"]["suspension_minute_conflict"] == 1
