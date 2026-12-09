"""只在新建的隔离测试库播种虚构夹具。直接种日线仅用于只读查询验收。"""

# ruff: noqa: S101
import datetime as dt
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from unittest.mock import DEFAULT, Mock, create_autospec
from uuid import UUID, uuid4

import psycopg
import pytest
import sqlalchemy
from sqlalchemy import Connection, Engine, insert, text, update
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, DBAPIError, OperationalError

from app.cli import mairui_close_compare as cli
from app.db import engine as db_engine
from app.db.engine import engine_for
from app.db.tables.daily_bars import outbox
from app.db.tables.market import (
    daily_bars,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.marketdata import close_comparison as logic
from tests.backend.unit.test_mairui_close_compare import (
    CODES,
    DAY,
    HISTORY,
    LICENCE,
    STAMP,
    EgressAudit,
    ReceiptSpies,
    SocketEgressGuard,
    assert_limitation_outputs,
    cli_args,
    envelope,
    forbid_guard_calls,
    forbid_http,
    history_receipt,
    quote,
    registered_card,
    spy_on_receipts,
)
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401


# Restrict the fixture's initial probe as well as the CLI calls below.
LOCAL_PG_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


@pytest.fixture
def database(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Engine:
    url = os.environ.get("AIA_TEST_DATABASE_URL")
    if not url:
        pytest.skip("缺 AIA_TEST_DATABASE_URL")
    try:
        configured = make_url(url)
    except ArgumentError:
        pytest.fail("临时 PostgreSQL 地址无效", pytrace=False)
    if configured.query or configured.host not in LOCAL_PG_HOSTS:
        pytest.fail("临时 PostgreSQL 必须使用无查询参数的回环地址", pytrace=False)
    try:
        with engine_for(url).connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError:
        pytest.skip("临时 PostgreSQL 无法连接")
    engine = cast(Engine, request.getfixturevalue("isolated_pg"))
    monkeypatch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
    return engine


@contextmanager
def isolated_cli_io(url: URL) -> Iterator[None]:
    host, port, database_name = url.host, url.port or 5432, url.database
    assert host in LOCAL_PG_HOSTS and host is not None and database_name
    # isolated_pg resolves localhost to 127.0.0.1 through its explicit hostaddr.
    address = "127.0.0.1" if host == "localhost" else host
    hosts = frozenset({host, address})

    def isolated_engine(url: str | URL, *_: object, **__: object) -> bool:
        try:
            candidate = make_url(url)
        except ArgumentError:
            return False
        return (
            candidate.host in hosts
            and (candidate.port or 5432) == port
            and candidate.database == database_name
            and candidate.query.keys() <= {"hostaddr", "connect_timeout"}
            and candidate.query.get("hostaddr", address) == address
        )

    def isolated_psycopg(conninfo: str = "", **kwargs: Any) -> bool:
        # These are Python connection options, so libpq's conninfo parser never sees them.
        options = {"autocommit", "prepare_threshold", "context", "row_factory", "cursor_factory"}
        try:
            params = psycopg.conninfo.conninfo_to_dict(
                conninfo, **{key: value for key, value in kwargs.items() if key not in options}
            )
        except (psycopg.Error, TypeError, ValueError):
            return False
        requested_host = params.get("host")
        requested_address = params.get("hostaddr")
        return (
            (requested_host is not None or requested_address is not None)
            and (requested_host is None or requested_host in hosts)
            and (requested_address is None or requested_address == address)
            and params.get("port") in (port, str(port))
            and params.get("dbname") == database_name
            and "service" not in params
        )

    with pytest.MonkeyPatch.context() as scoped, forbid_http():
        sockets = SocketEgressGuard(scoped, (host, port), hosts)
        database = EgressAudit()
        # 会让它失败的错误实现：绕过 cli.engine_for，经 sqlalchemy 给回环他口建引擎。
        database.watch(scoped, sqlalchemy, "create_engine", isolated_engine)
        # 会让它失败的错误实现：用 app.db.engine 的 create_engine 别名给其他库建引擎。
        database.watch(scoped, db_engine, "create_engine", isolated_engine)
        # 会让它失败的错误实现：绕过 SQLAlchemy，直接用 psycopg 连回环他口。
        database.watch(scoped, psycopg, "connect", isolated_psycopg)
        try:
            yield
        finally:
            try:
                sockets.assert_clean()
            finally:
                database.assert_clean()


@pytest.fixture(autouse=True)
def run_cli(
    database: Engine, monkeypatch: pytest.MonkeyPatch, receipt_guard: "ReceiptAudit"
) -> Iterator[Callable[[list[str], int], int]]:
    isolated_url = database.url.render_as_string(hide_password=False)

    def isolated_engine_only(url: str, profile: str = "default") -> object:
        if url != isolated_url:
            raise AssertionError("unexpected database URL outside the isolated fixture")
        return DEFAULT

    # 会让它失败的错误实现：真实离线路径吞错调用 engine_for 连接非测试库。
    engine_spy = create_autospec(
        engine_for,
        spec_set=True,
        wraps=engine_for,
        side_effect=isolated_engine_only,
    )
    monkeypatch.setattr(cli, "engine_for", engine_spy)
    expected_calls = 0

    def invoke(args: list[str], db_calls: int) -> int:
        nonlocal expected_calls
        receipt_guard.cli_calls += 1
        expected_calls += db_calls
        before = engine_spy.call_count
        # Fixtures may create engines while preparing data, outside the CLI boundary.
        with (
            isolated_cli_io(database.url),
            forbid_guard_calls() if db_calls == 0 else nullcontext(),
        ):
            status = cli.main(args)
        # 会让它失败的错误实现：守卫拒绝前连隔离库，或一次预检重复取引擎。
        assert engine_spy.call_count - before == db_calls
        return status

    try:
        yield invoke
    finally:
        for call in engine_spy.call_args_list:
            url = call.args[0] if call.args else call.kwargs["url"]
            if url != isolated_url:
                pytest.fail("CLI database URL did not match the isolated fixture", pytrace=False)
        # 会让它失败的错误实现：未经过 invoke 的路径额外调用 engine_for。
        assert engine_spy.call_count == expected_calls


def assert_receipt_calls(spy: Mock, *, expected: bool) -> None:
    if expected:
        # 会让它失败的错误实现：用固定判值跳过本次应执行的回执读取。
        assert spy.call_count >= 1
    else:
        # 会让它失败的错误实现：预检、守卫拒绝或缺快照时继续调用本应跳过的读取函数。
        spy.assert_not_called()


@dataclass
class ReceiptAudit:
    spies: ReceiptSpies
    cli_calls: int = 0
    checked_calls: int = 0
    last_counts: tuple[int, ...] = (0,) * len(ReceiptSpies._fields)
    checked_comparison: bool = False

    def assert_accounted(self) -> None:
        for name, spy, accounted in zip(
            self.spies._fields, self.spies, self.last_counts, strict=True
        ):
            # 会让它失败的错误实现：在两次对账之间或最后一次对账后额外读取回执。
            assert spy.call_count == accounted, name

    @contextmanager
    def check(self, command: str, original: str) -> Iterator[None]:
        self.assert_accounted()
        before = self.cli_calls
        for spy in self.spies:
            spy.reset_mock()
        yield
        # 会让它失败的错误实现：一个对账块漏跑 CLI，或把多次 CLI 执行合在一起。
        assert self.cli_calls == before + 1
        comparison_verdicts = {"insufficient_evidence", "passed", "mismatch"}
        compared = command == "compare" and original in comparison_verdicts
        sought_snapshot = compared or (command == "compare" and original == "receipt_missing")
        # 会让它失败的错误实现：预检或坏卡直接扫回执目录，或 compare 读回执时绕过 receipts。
        assert_receipt_calls(self.spies.receipts, expected=sought_snapshot)
        # 会让它失败的错误实现：compare 在非交易日或日志不足时吞错读取快照，或缺快照却没尝试读。
        assert_receipt_calls(self.spies.first_receipt, expected=sought_snapshot)
        # 会让它失败的错误实现：receipt_missing 后仍吞错读历史，或有快照却跳过历史读取。
        assert_receipt_calls(self.spies.history_volumes, expected=compared)
        # 会让它失败的错误实现：提前返回前直接 read_json，或快照对账跳过底层读文件。
        assert_receipt_calls(self.spies.read_json, expected=sought_snapshot)
        self.last_counts = tuple(spy.call_count for spy in self.spies)
        self.checked_calls += 1
        self.checked_comparison |= compared


@pytest.fixture(autouse=True)
def receipt_guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[ReceiptAudit]:
    audit = ReceiptAudit(spy_on_receipts(monkeypatch))
    try:
        yield audit
    finally:
        if audit.checked_calls:
            # 会让它失败的错误实现：混合用例的某次 CLI 执行漏对账，即使该次零读取。
            assert audit.checked_calls == audit.cli_calls
            audit.assert_accounted()
        else:
            audit.spies.assert_no_reads()


@pytest.fixture
def allow_receipt_reads(receipt_guard: ReceiptAudit) -> Iterator[ReceiptAudit]:
    yield receipt_guard
    # 会让它失败的错误实现：只执行预检或拒绝分支，漏跑读到快照和历史的比较。
    assert receipt_guard.checked_comparison


def seed(conn: Connection) -> UUID:
    owner, run, intent = uuid4(), uuid4(), uuid4()
    # Fictional user required by the outbox foreign key.
    conn.execute(
        insert(users).values(
            id=owner,
            username="fictional_compare",
            password_hash="unused",  # noqa: S106 - fictional fixture
            role="user",
            status="approved",
        )
    )
    conn.execute(
        insert(pipeline_runs).values(id=run, kind="daily_batch", run_date=DAY, status="ok")
    )
    conn.execute(
        insert(outbox).values(
            id=intent,
            user_id=owner,
            pipeline_run_id=run,
            kind="mairui_daily_bars",
            idempotency_key="fixture",
            trade_date=DAY,
            batch_kind="daily",
            batch_seq=0,
            source_licence_id=LICENCE,
            receipt_id=uuid4(),
            receipt_digest="fictional",
            status="done",
            finished_at=STAMP,
        )
    )
    conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
    for code, board in zip(CODES, ("main", "main", "chinext", "star", "bse"), strict=True):
        conn.execute(
            insert(securities).values(
                code=code,
                exchange=code[-2:],
                board=board,
                type="stock",
                name="虚构",
                list_date=DAY,
                updated_at=STAMP,
            )
        )
        # 仅为隔离库内的虚构参照行，无生产写入口或 BJ 放行含义。
        conn.execute(
            insert(daily_bars).values(
                code=code,
                trade_date=DAY,
                source="mairui",
                source_licence_id=LICENCE,
                fetched_at=STAMP,
                open=2.01,
                high=2.01,
                low=2.01,
                close=2.01,
                pre_close=2.01,
                volume=101,
                amount=203.01,
                is_suspended=False,
            )
        )
    return intent


def log(
    conn: Connection,
    intent: UUID,
    code: str,
    *,
    requested: dt.datetime = STAMP,
    suffix: str = "",
    **changes: object,
) -> None:
    values: dict[str, object] = {
        "requester": "fixture",
        "priority": "P1",
        "endpoint_key": "daily_bars.history",
        "status": "done",
        "requested_at": requested,
        "finished_at": requested,
        "licence_id": LICENCE,
        "dedup_key": f"transport:{intent}:{code}:{DAY}:{DAY}:attempt{suffix}",
    }
    conn.execute(insert(ingest_request_log).values(**(values | changes)))


@pytest.mark.parametrize(
    ("limitation", "description"),
    [
        ("B1", "发布时点用 outbox 完成时刻代理，该时刻早于事务提交"),
        ("B2", "请求与正式行版本无强绑定"),
        ("B4", "历史上市状态表允许就地更新，板块取自主表，两者均非不可变版本"),
    ],
    ids=["B1", "B2", "B4"],
)
def test_known_limitation(
    database: Engine,
    run_cli: Callable[[list[str], int], int],
    allow_receipt_reads: ReceiptAudit,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    limitation: str,
    description: str,
) -> None:
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    (receipts / "bulk.json").write_text(json.dumps(envelope([quote(code) for code in CODES])))
    for code in CODES:
        (receipts / f"{code}.json").write_text(json.dumps(history_receipt(code)))
    card = registered_card(tmp_path / "cards")
    args = [*cli_args(tmp_path), "--card-dir", str(card.parent), "--card-id", "fixture"]
    # 会让它失败的错误实现：fetch-once 拒绝前先发 HTTP 请求、连库或评估。
    with allow_receipt_reads.check("compare", "fetch_once_disabled"):
        assert run_cli(["compare", *args, "--mode", "fetch-once"], 0) == 20
    with database.begin() as conn:
        intent = seed(conn)
        for code in CODES:
            log(conn, intent, code)
    monkeypatch.setattr(cli, "MIN_REF_TOTAL", 4)
    for command, original in (("precheck", "precheck_passed"), ("compare", "passed")):
        extra = ["--receipt-dir", str(receipts), "--history-receipt-dir", str(receipts)]
        # 会让它失败的错误实现：预检通过后也读取回执，或 compare 通过时未读取真实夹具。
        with allow_receipt_reads.check(command, original):
            assert run_cli([command, *args, *(extra if command == "compare" else [])], 1) == 11
        assert capsys.readouterr().out.rstrip().endswith("known_limitations=B1,B2,B4")
        path = next(tmp_path.glob(f"{command}-fixture-*/*{command}.json"))
        report = json.loads(path.read_text())
        assert report["qualified_total"] == 4
        assert report["exit_code"] == 11
        assert report["reason"] == "known_limitations_unresolved"
        assert report["verdict_before_limitations"] == original
        assert [item["id"] for item in report["known_limitations"]] == ["B1", "B2", "B4"]
        assert {
            "id": limitation,
            "description": description,
            "status": "未达标",
            "transferred_to": "MR01-IMPL2",
        } in report["known_limitations"]
        detail = path.with_suffix(".md").read_text()
        assert "## 已知限制（未达标，转 MR01-IMPL2）" in detail
        assert f"- {limitation}：{description}" in detail


def test_native_cli(
    database: Engine,
    run_cli: Callable[[list[str], int], int],
    receipt_guard: ReceiptAudit,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    card = registered_card(tmp_path / "cards")
    histories = tmp_path / "history"
    histories.mkdir()
    args = ["--card-id", "fixture", "--card-dir", str(card.parent), "--receipt-dir", str(receipts)]
    # 会让它失败的错误实现：非交易日或请求日志不足时仍调用 read_members。
    read_members = create_autospec(cli.read_members, spec_set=True, wraps=cli.read_members)
    monkeypatch.setattr(cli, "read_members", read_members)

    def check(command: str, expected: int, original: str) -> dict[str, Any]:
        output = tmp_path_factory.mktemp("report")
        history = ["--history-receipt-dir", str(histories)] if command == "compare" else []
        read_members.reset_mock()
        # 非交易日也要查询隔离库的交易日历。
        with receipt_guard.check(command, original):
            assert run_cli([command, *cli_args(output), *args, *history], 1) == expected
        (directory,) = output.iterdir()
        summary = capsys.readouterr().out
        assert len(summary.splitlines()) == 1
        assert "9999" not in summary
        report = (directory / f"{command}.json").read_text(encoding="utf-8")
        markdown = (directory / f"{command}.md").read_text(encoding="utf-8")
        assert "9999" not in report
        assert "9999" not in markdown
        result = cast(dict[str, Any], json.loads(report))
        assert result["exit_code"] == expected
        # 会让它失败的错误实现：自然 11 漏掉原判或限制，或非交易日被附加限制。
        if result["exit_code"] == 11:
            changed = original in {"precheck_passed", "passed", "mismatch"}
            assert result["reason"] == ("known_limitations_unresolved" if changed else original)
            assert_limitation_outputs(summary, result, markdown, original=original)
        elif result["exit_code"] == 20:
            assert result["reason"] == original
            assert_limitation_outputs(summary, result, markdown, original=None)
        if result["reason"] in {"not_trading_day", "log_history_insufficient"}:
            # 会让它失败的错误实现：非交易日或请求日志不足时仍读取证券名册。
            read_members.assert_not_called()
        return result

    # 会让它失败的错误实现：缺 card_id 时绕过高层回执函数，直接读取 JSON。
    output = tmp_path_factory.mktemp("missing-card")
    with receipt_guard.check("compare", "card_unmatched"):
        assert run_cli(["compare", *cli_args(output), "--card-dir", str(card.parent)], 0) == 20
    assert "reason=card_unmatched" in capsys.readouterr().out

    # 会让它失败的错误实现：非交易日拒绝前尝试发 HTTP 请求或读取名册和回执。
    check("precheck", 20, "not_trading_day")
    check("compare", 20, "not_trading_day")
    with database.begin() as conn:
        intent = seed(conn)
    # 会让它失败的错误实现：没有合格请求日志时仍读取名册或回执。
    empty = check("precheck", 11, "log_history_insufficient")
    assert empty["earliest_requested_at"] is None
    assert check("compare", 11, "log_history_insufficient")["earliest_requested_at"] is None
    before = STAMP - dt.timedelta(minutes=11)
    tomorrow = dt.datetime.combine(DAY + dt.timedelta(days=1), dt.time(), STAMP.tzinfo)
    with database.begin() as conn:
        # An earlier out-of-window call must not hide the valid endpoint at 17:10.
        log(conn, intent, CODES[0], requested=before)
        log(conn, intent, CODES[0])
        log(conn, intent, CODES[0])
        log(conn, intent, CODES[1], requested=before)
        log(conn, intent, CODES[2], suffix=":pre_send")
        log(conn, intent, CODES[3])
        log(conn, uuid4(), CODES[1])
        log(conn, intent, CODES[1], dedup_key="transport:bad:short")
        log(conn, intent, CODES[1], requested=tomorrow)
        log(conn, intent, CODES[1], licence_id=uuid4())
        log(conn, intent, CODES[1], endpoint_key="other")
        log(conn, intent, CODES[4], status="queued")
    # 会让它失败的错误实现：compare 预检未通过时仍读取快照回执或历史回执。
    partial = check("compare", 11, "precheck_insufficient")
    assert partial["earliest_requested_at"] == before.isoformat()
    assert partial["bj_listed"] == 1
    assert partial["qualified_total"] == 2
    assert [item["qualified"] for item in partial["layers"].values()] == [1, 0, 0, 1]
    assert all(item["listed"] == 1 for item in partial["layers"].values())
    with database.begin() as conn:
        log(conn, intent, CODES[1])
        log(conn, intent, CODES[2])
    assert check("precheck", 11, "precheck_insufficient")["qualified_total"] == 4
    monkeypatch.setattr(cli, "MIN_REF_TOTAL", 4)
    precheck = check("precheck", 11, "precheck_passed")
    assert precheck["qualified_total"] == 4
    assert precheck["verdict_before_limitations"] == "precheck_passed"
    receipt = receipts / "bulk.json"
    early = (STAMP - dt.timedelta(hours=2, minutes=5)).isoformat()
    rows = [quote(code) for code in reversed(CODES)]
    receipt.write_text(json.dumps(dict(envelope(list(rows)), requested_at=early, fetched_at=early)))
    # 会让它失败的错误实现：把早于合格时点的快照当作有效回执。
    check("compare", 11, "receipt_missing")
    receipt.write_text(json.dumps(envelope(list(rows))))
    for code in CODES[1:]:
        (histories / f"{code}.json").write_text(json.dumps(history_receipt(code)))
    # 会让它失败的错误实现：缺历史回执时用快照量冒充历史量证据。
    sh = check("compare", 11, "insufficient_evidence")["comparison"]["sh_main"]
    assert sh["counts"] == {"history_evidence_missing": 1}
    assert sh["fields"]["volume"]["compared"] == 0
    assert sh["fields"]["close"]["compared"] == 1
    later = (STAMP + dt.timedelta(minutes=2)).isoformat()
    args.extend(["--as-of", later])
    sh_history = histories / "sh.json"
    sh_history.write_text(
        json.dumps(dict(history_receipt(CODES[0]), requested_at=later, fetched_at=later))
    )
    # 会让它失败的错误实现：使用正式参照入库后才请求的历史回执。
    assert check("compare", 11, "insufficient_evidence")["comparison"]["sh_main"]["counts"] == {
        "history_evidence_missing": 1
    }
    sh_history.write_text(json.dumps(history_receipt(CODES[0])))
    result = check("compare", 11, "passed")
    assert result["verdict_before_limitations"] == "passed"
    for layer in result["comparison"].values():
        assert layer["status"] == "通过"
        assert all(
            r == {"matched": 1, "compared": 1, "rate": 1.0, "differences": {}}
            for r in layer["fields"].values()
        )
    rows[-1]["p"] = "2.02"
    receipt.write_text(json.dumps(envelope(list(rows))))
    # 会让它失败的错误实现：原 10 不改判，或改判后丢失 mismatch 原因。
    mismatch = check("compare", 11, "mismatch")
    assert mismatch["comparison"]["sh_main"]["fields"]["close"]["matched"] == 0
    assert mismatch["reason"] == "known_limitations_unresolved"
    assert mismatch["verdict_before_limitations"] == "mismatch"
    with database.begin() as conn:
        # Delisted history learned after as_of must not erase an earlier listed member.
        conn.execute(
            insert(security_listing_status_history).values(
                code=CODES[0],
                listing_status="delisted",
                valid_from=DAY,
                reason="exchange_delist_list",
                recorded_at=tomorrow,
            )
        )
        conn.execute(
            update(daily_bars).where(daily_bars.c.code == CODES[1]).values(fetched_at=before)
        )
        conn.execute(
            update(daily_bars).where(daily_bars.c.code == CODES[2]).values(fetched_at=tomorrow)
        )
        conn.execute(
            update(daily_bars)
            .where(daily_bars.c.code == CODES[3])
            .values(source_licence_id=uuid4())
        )
    assert check("precheck", 11, "precheck_insufficient")["qualified_total"] == 1
    args.extend(["--as-of", tomorrow.isoformat()])
    late = check("precheck", 11, "precheck_insufficient")
    assert late["layers"]["sh_main"]["listed"] == 0
    assert late["qualified_total"] == 0
    registered_card(card.parent, trade_date=str(DAY - dt.timedelta(days=1)))
    args.extend(["--trade-date", str(DAY - dt.timedelta(days=1))])
    with database.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=DAY - dt.timedelta(days=1), is_open=True))
    # 会让它失败的错误实现：当日早于最早请求日志时仍读取名册或回执。
    check("precheck", 11, "log_history_insufficient")
    check("compare", 11, "log_history_insufficient")
    registered_card(card.parent)
    args.extend(["--trade-date", str(DAY), "--as-of", STAMP.isoformat()])
    with database.begin() as conn:
        conn.execute(update(outbox).where(outbox.c.id == intent).values(source_licence_id=uuid4()))
    assert check("precheck", 11, "precheck_insufficient")["qualified_total"] == 0
    with cli.read_only(database) as conn:
        assert conn.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        with pytest.raises(DBAPIError) as refused:
            conn.execute(update(trading_calendar).values(is_open=False))
    assert isinstance(refused.value.orig, psycopg.errors.ReadOnlySqlTransaction)


def test_first_request_proof_and_reference_content(
    database: Engine,
    tmp_path: Path,
    run_cli: Callable[[list[str], int], int],
) -> None:
    later = STAMP + dt.timedelta(minutes=5)
    midnight = dt.datetime.combine(DAY + dt.timedelta(days=1), dt.time(), STAMP.tzinfo)
    with database.begin() as conn:
        intent = seed(conn)
        log(conn, intent, CODES[0], requested=later)  # sent after fetched_at
        log(conn, intent, CODES[1], finished_at=midnight)
        log(conn, intent, CODES[2], finished_at=None)
        log(conn, intent, CODES[2], requested=later)
        conn.execute(
            update(daily_bars).where(daily_bars.c.code == CODES[2]).values(fetched_at=later)
        )
        log(conn, intent, CODES[3])
        conn.execute(update(daily_bars).where(daily_bars.c.code == CODES[3]).values(close=None))

    card = registered_card(tmp_path / "cards")

    def precheck(as_of: dt.datetime) -> dict[str, Any]:
        directory = tmp_path / as_of.date().isoformat()
        args = ["precheck", *cli_args(directory, as_of), "--card-id", "fixture"]
        assert run_cli([*args, "--card-dir", str(card.parent)], 1) == 11
        return cast(dict[str, Any], json.loads(next(directory.glob("*/precheck.json")).read_text()))

    result = precheck(midnight)["layers"]
    assert [r["ref_missing"] for r in result.values()] == [1, 1, 1, 0]
    assert [r["ref_incomplete"] for r in result.values()] == [0, 0, 0, 1]
    assert all(r["qualified"] == 0 and r["listed"] == 1 for r in result.values())
    with database.begin() as conn:
        conn.execute(
            update(daily_bars).where(daily_bars.c.code == CODES[3]).values(is_suspended=True)
        )
        conn.execute(
            update(securities).where(securities.c.code == CODES[0]).values(board="chinext")
        )
    report = precheck(later)
    assert report["board_anomaly"] == 1
    assert report["bj_listed"] == 1
    assert report["layers"]["chinext"]["listed"] == 1
    assert report["layers"]["sh_main"]["listed"] == 0
    assert report["layers"]["star"]["qualified"] == 1


def test_listing_and_publication_as_of(
    database: Engine,
    tmp_path: Path,
    run_cli: Callable[[list[str], int], int],
) -> None:
    future = STAMP + dt.timedelta(days=2)
    card = registered_card(tmp_path / "cards")
    args = ["--card-id", "fixture", "--card-dir", str(card.parent)]

    def precheck(name: str, as_of: dt.datetime = STAMP) -> dict[str, Any]:
        output = tmp_path / name
        assert run_cli(["precheck", *cli_args(output, as_of), *args], 1) == 11
        assert "上市未核实" in next(output.glob("*/precheck.md")).read_text()
        return cast(
            dict[str, Any], json.loads(next(output.glob("*/precheck.json")).read_text())["layers"]
        )

    with database.begin() as conn:
        intent = seed(conn)
        for code in CODES:
            log(conn, intent, code)
        conn.execute(
            update(securities)
            .where(securities.c.code == CODES[0])
            .values(listing_status="delisted", delist_date=DAY, updated_at=future)
        )
        conn.execute(update(securities).where(securities.c.code == CODES[1]).values(list_date=None))
        conn.execute(
            insert(security_listing_status_history).values(
                code=CODES[1],
                valid_from=DAY,
                listing_status="listed",
                recorded_at=STAMP,
                reason="exchange_list",
            )
        )
        conn.execute(
            update(securities)
            .where(securities.c.code == CODES[2])
            .values(listing_status="delisted", list_date=None)
        )
    layers = precheck("roster")
    assert [r["listed"] for r in layers.values()] == [1, 1, 1, 1]
    assert [r["listing_unverified"] for r in layers.values()] == [1, 0, 1, 0]
    assert [r["qualified"] for r in layers.values()] == [0, 1, 0, 1]
    assert precheck("later", future)["sh_main"]["listed"] == 0

    for name, finished, status in (
        ("late", future, "done"),
        ("null", None, "done"),
        ("failed", STAMP, "failed"),
    ):
        with database.begin() as conn:
            conn.execute(
                update(outbox)
                .where(outbox.c.id == intent)
                .values(finished_at=finished, status=status)
            )
        assert precheck(name)["star"]["ref_missing"] == 1


def test_pending_dates_and_non_stock_identity(
    database: Engine,
    tmp_path: Path,
    run_cli: Callable[[list[str], int], int],
) -> None:
    with database.begin() as conn:
        intent = seed(conn)
        for code in CODES:
            log(conn, intent, code)
        for code, status in zip(CODES[:2], ("delisting_period", "missing_from_list"), strict=True):
            conn.execute(
                insert(security_listing_status_history).values(
                    code=code,
                    valid_from=DAY,
                    listing_status=status,
                    recorded_at=STAMP,
                    reason="exchange_list",
                )
            )
        conn.execute(
            update(securities)
            .where(securities.c.code == CODES[2])
            .values(
                listing_status="delisted",
                list_date=None,
                delist_date=DAY,
            )
        )
        conn.execute(
            update(securities)
            .where(securities.c.code == CODES[3])
            .values(
                listing_status="delisted",
                list_date=DAY + dt.timedelta(days=1),
                delist_date=None,
            )
        )
        conn.execute(
            insert(securities).values(
                code="999991.SZ",
                type="etf",
                name="虚构",
                exchange="SZ",
                list_date=None,
                updated_at=STAMP,
            )
        )
    card = registered_card(tmp_path / "cards")
    args = ["--card-id", "fixture", "--card-dir", str(card.parent)]
    assert run_cli(["precheck", *cli_args(tmp_path), *args], 1) == 11
    layers = json.loads(next(tmp_path.glob("*/precheck.json")).read_text())["layers"]
    for key in ("listed", "listing_pending", "qualified"):
        assert [r[key] for r in layers.values()] == [1, 1, 0, 0]
    assert all(r["listing_unverified"] == 0 and r["ref_missing"] == 0 for r in layers.values())
    with cli.read_only(database) as conn:
        roster = cli.read_members(conn, DAY, LICENCE, STAMP)
    assert roster["999991.SZ"].layer == "non_stock"
    receipt = logic.Receipt(STAMP, STAMP, [quote(CODES[0])])
    comparison, identities, _ = logic.compare(roster, receipt, DAY, HISTORY)
    assert identities == {"ambiguous": 1}
    assert comparison["sh_main"].counts == {"identity_conflict": 1}
