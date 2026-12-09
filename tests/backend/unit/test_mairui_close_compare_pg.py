"""只在新建的隔离测试库播种虚构夹具。直接种日线仅用于只读查询验收。"""

# ruff: noqa: S101
import datetime as dt
import json
import os
import socket
from collections.abc import Callable, Iterator
from ipaddress import ip_address
from pathlib import Path
from typing import Any, cast
from unittest.mock import DEFAULT, Mock, create_autospec
from uuid import UUID, uuid4

import psycopg
import pytest
from sqlalchemy import Connection, Engine, insert, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, DBAPIError, OperationalError

from app.cli import mairui_close_compare as cli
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
    assert_limitation_outputs,
    cli_args,
    envelope,
    forbid_guard_calls,
    forbid_http,
    history_receipt,
    quote,
    registered_card,
)
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401


def is_loopback(host: str) -> bool:
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def is_loopback_db_host(host: str | None) -> bool:
    return host is not None and (host.lower() == "localhost" or is_loopback(host))


@pytest.fixture
def database(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Engine:
    url = os.environ.get("AIA_TEST_DATABASE_URL")
    if not url:
        pytest.skip("缺 AIA_TEST_DATABASE_URL")
    try:
        configured = make_url(url)
    except ArgumentError:
        pytest.fail("临时 PostgreSQL 地址无效", pytrace=False)
    if configured.query or not is_loopback_db_host(configured.host):
        pytest.fail("临时 PostgreSQL 必须使用无查询参数的回环地址", pytrace=False)
    try:
        with engine_for(url).connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError:
        pytest.skip("临时 PostgreSQL 无法连接")
    engine = cast(Engine, request.getfixturevalue("isolated_pg"))
    monkeypatch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
    return engine


@pytest.fixture(autouse=True)
def run_cli(
    database: Engine, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[list[str], int], int]]:
    connect = socket.socket.connect
    non_loopback_calls: list[object] = []

    def loopback_connect(
        sock: socket.socket, address: str | bytes | tuple[str, int] | tuple[str, int, int, int]
    ) -> None:
        local_ip = isinstance(address, tuple) and is_loopback(address[0])
        unix_path = sock.family == socket.AF_UNIX and isinstance(address, (str, bytes))
        if unix_path or local_ip:
            connect(sock, address)
            return
        non_loopback_calls.append(address)
        raise AssertionError("unexpected non-loopback socket connection")

    # socket.socket.connect 是 C 方法：直接赋 Mock 会丢掉 self，side_effect 收不到地址。
    # 用描述符包装，把实例作为第一个参数传入，self 与地址都能拿到。
    class SocketConnectSpy(Mock):
        def __get__(self, obj: object, owner: type | None = None) -> object:
            if obj is None:
                return self
            return lambda address: self(obj, address)

    socket_spy = SocketConnectSpy(spec_set=connect, side_effect=loopback_connect)

    isolated_url = database.url.render_as_string(hide_password=False)

    def is_isolated_url(url: str) -> bool:
        return url == isolated_url and is_loopback_db_host(make_url(url).host)

    def isolated_engine_only(url: str, profile: str = "default") -> object:
        if not is_isolated_url(url):
            raise AssertionError("unexpected database URL outside the isolated fixture")
        return DEFAULT  # Delegate to the wrapped engine_for.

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
        expected_calls += db_calls
        before = engine_spy.call_count
        status = cli.main(args)
        assert engine_spy.call_count - before == db_calls
        return status

    # 会让它失败的错误实现：真实离线路径吞错调用 urllib.request.urlopen。
    # 会让它失败的错误实现：真实离线路径吞错尝试连接非回环地址 192.0.2.1。
    with forbid_http(), pytest.MonkeyPatch.context() as scoped:
        scoped.setattr(socket.socket, "connect", socket_spy)
        yield invoke
    assert not non_loopback_calls
    for call in engine_spy.call_args_list:
        url = call.args[0] if call.args else call.kwargs["url"]
        if not is_isolated_url(url):
            pytest.fail("CLI database URL did not match the isolated fixture", pytrace=False)
    assert engine_spy.call_count == expected_calls


@pytest.fixture
def receipt_reads(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, Mock]:
    # 会让它失败的错误实现：预检或证据不足的比较提前读取快照回执。
    first_receipt = create_autospec(cli.first_receipt, spec_set=True, wraps=cli.first_receipt)
    # 会让它失败的错误实现：预检或证据不足的比较提前读取历史回执。
    history_volumes = create_autospec(cli.history_volumes, spec_set=True, wraps=cli.history_volumes)
    monkeypatch.setattr(cli, "first_receipt", first_receipt)
    monkeypatch.setattr(cli, "history_volumes", history_volumes)
    return first_receipt, history_volumes


def assert_no_receipt_reads(receipt_reads: tuple[Mock, Mock]) -> None:
    for receipt_read in receipt_reads:
        receipt_read.assert_not_called()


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
    receipt_reads: tuple[Mock, Mock],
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
    with forbid_guard_calls(block_connections=False):
        assert run_cli(["compare", *args, "--mode", "fetch-once"], 0) == 20
    with database.begin() as conn:
        intent = seed(conn)
        for code in CODES:
            log(conn, intent, code)
    monkeypatch.setattr(cli, "MIN_REF_TOTAL", 4)
    for command, original in (("precheck", "precheck_passed"), ("compare", "passed")):
        extra = ["--receipt-dir", str(receipts), "--history-receipt-dir", str(receipts)]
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
        if command == "precheck":
            # 会让它失败的错误实现：预检通过后仍读取回执再输出已知限制。
            assert_no_receipt_reads(receipt_reads)


def test_native_cli(
    database: Engine,
    run_cli: Callable[[list[str], int], int],
    receipt_reads: tuple[Mock, Mock],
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
        for receipt_read in receipt_reads:
            receipt_read.reset_mock()
        read_members.reset_mock()
        # 非交易日也要查询隔离库的交易日历。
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
        if command == "precheck" or result["reason"] == "precheck_insufficient":
            # 会让它失败的错误实现：precheck 或预检未通过的 compare 偷偷读取回执。
            assert_no_receipt_reads(receipt_reads)
        if result["reason"] in {"not_trading_day", "log_history_insufficient"}:
            # 会让它失败的错误实现：非交易日或请求日志不足时仍读取证券名册。
            read_members.assert_not_called()
        return result

    # 会让它失败的错误实现：非交易日拒绝前尝试发 HTTP 请求或读取名册和回执。
    check("precheck", 20, "not_trading_day")
    with database.begin() as conn:
        intent = seed(conn)
    # 会让它失败的错误实现：没有合格请求日志时仍读取名册或回执。
    empty = check("precheck", 11, "log_history_insufficient")
    assert empty["earliest_requested_at"] is None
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
    receipt_reads: tuple[Mock, Mock],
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
    # 会让它失败的错误实现：核对请求时间和参照内容的预检读取回执。
    assert_no_receipt_reads(receipt_reads)


def test_listing_and_publication_as_of(
    database: Engine,
    tmp_path: Path,
    receipt_reads: tuple[Mock, Mock],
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
    # 会让它失败的错误实现：核对上市状态或发布时点的预检读取回执。
    assert_no_receipt_reads(receipt_reads)


def test_pending_dates_and_non_stock_identity(
    database: Engine,
    tmp_path: Path,
    receipt_reads: tuple[Mock, Mock],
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
    # 会让它失败的错误实现：核对待定日期或非股票标识的预检读取回执。
    assert_no_receipt_reads(receipt_reads)
