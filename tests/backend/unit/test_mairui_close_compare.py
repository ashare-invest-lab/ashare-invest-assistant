"""Synthetic receipt and coverage tests. No real securities, credentials or network."""

# ruff: noqa: S101
import argparse
import datetime as dt
import http.client
import json
import os
import socket
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import create_autospec, patch
from uuid import UUID

import pytest

from app.cli import mairui_close_compare as cli
from app.cli.__main__ import main as dispatch
from app.db.engine import engine_for as original_engine_for
from app.marketdata import close_comparison as logic
from app.marketdata.daily_finality import BEIJING

DAY = dt.date(2026, 12, 8)
LICENCE = UUID(int=1)
STAMP = dt.datetime.combine(DAY, dt.time(17, 10), BEIJING)
CODES = ("999991.SH", "999992.SZ", "999993.SZ", "999994.SH", "999995.BJ")


@contextmanager
def forbid_http() -> Iterator[None]:
    # 会让它失败的错误实现：离线路径调用 HTTPConnection.connect 建连。
    http_connect = patch.object(
        http.client.HTTPConnection,
        "connect",
        autospec=True,
        side_effect=AssertionError("unexpected HTTP connection"),
    )
    # 会让它失败的错误实现：离线路径调用 urllib.request.urlopen 并吞掉异常。
    urlopen = create_autospec(
        urllib.request.urlopen, spec_set=True, side_effect=AssertionError("unexpected URL request")
    )
    with http_connect as connect, patch.object(urllib.request, "urlopen", urlopen):
        try:
            yield
        finally:
            connect.assert_not_called()
            urlopen.assert_not_called()


@contextmanager
def forbid_guard_calls(*, block_connections: bool = True) -> Iterator[None]:
    with pytest.MonkeyPatch.context() as scoped, ExitStack() as network:
        if block_connections:
            network.enter_context(forbid_http())
            scoped.setenv("DATABASE_URL", "fixture")
            # 会让它失败的错误实现：守卫拒绝前尝试打开原始套接字。
            socket_connect = network.enter_context(
                patch.object(
                    socket.socket,
                    "connect",
                    autospec=True,
                    side_effect=AssertionError("unexpected socket connection"),
                )
            )
            # 会让它失败的错误实现：守卫拒绝前吞错试连一次库。
            engine_for = create_autospec(
                original_engine_for, spec_set=True, side_effect=AssertionError
            )
            scoped.setattr(cli, "engine_for", engine_for)
        # 会让它失败的错误实现：守卫拒绝前调用 _evaluate 再丢弃结果。
        evaluate = create_autospec(cli._evaluate, spec_set=True, side_effect=AssertionError)
        # 会让它失败的错误实现：守卫拒绝前调用 run 再丢弃结果。
        run = create_autospec(cli.run, spec_set=True, side_effect=AssertionError)
        scoped.setattr(cli, "_evaluate", evaluate)
        scoped.setattr(cli, "run", run)
        yield
        evaluate.assert_not_called()
        run.assert_not_called()
        if block_connections:
            engine_for.assert_not_called()
            socket_connect.assert_not_called()


@pytest.fixture
def forbidden_calls() -> Callable[[], AbstractContextManager[None]]:
    return forbid_guard_calls


@pytest.mark.parametrize(
    ("counts", "total", "expected"),
    [
        ([(20, 19)] * 4, 76, 0),
        ([(20, 18), (20, 19), (20, 19), (20, 19)], 0, 11),
        ([(20, 18)] * 4, 0, 11),
        ([(0, 0)] * 4, 0, 11),
        ([(250, 249), (250, 250), (250, 250), (250, 250)], 1000, 11),
        ([(250, 250)] * 4, 1000, 0),
    ],
)
def test_precheck(counts: list[tuple[int, int]], total: int, expected: int) -> None:
    layers, qualified, status = logic.precheck(
        {k: (n, q, 0, 0, 0) for k, (n, q) in zip(logic.LAYERS, counts, strict=True)},
        logic.MIN_COVERAGE,
        total,
    )
    assert status == expected
    assert qualified == sum(q for _, q in counts)
    for layer, (n, q) in zip(layers.values(), counts, strict=True):
        assert layer.ref_missing == n - q
        assert layer.status == ("达标" if n and Decimal(q) / n >= Decimal("0.95") else "参照不足")


HISTORY = dict.fromkeys(CODES, Decimal("1.01"))
KEY = f"transport:{UUID(int=3)}:{CODES[0]}:{DAY}:{DAY}:attempt"


@pytest.mark.parametrize(
    ("key", "valid"),
    [
        (KEY, True),
        (KEY + ":pre_send", False),
        (KEY.rsplit(":", 1)[0], False),
        ("transport:", False),
        (KEY.replace(str(UUID(int=3)), "invalid"), False),
        (KEY.replace(str(DAY), "2026-02-31"), False),
        (KEY.replace(str(DAY), "20261208"), False),
        (KEY.replace(str(DAY), "2026-12-07"), False),
        (KEY.replace(str(DAY), "2026-12-07", 1), True),
        (KEY.replace("transport:", "other:"), False),
    ],
)
def test_transport(key: str, valid: bool) -> None:
    assert logic.transport_code(key, DAY) == (CODES[0] if valid else None)


@pytest.mark.parametrize(
    ("stamp", "ok"),
    [
        ("2026-12-08T16:59:00+08:00", False),
        ("2026-12-08T17:10:00+08:00", True),
        ("2026-12-08T09:10:00Z", True),
        ("2026-12-08T16:00:00Z", False),
    ],
)
def test_beijing_window(stamp: str, ok: bool) -> None:
    instant = dt.datetime.fromisoformat(stamp)
    assert logic.in_window(instant, DAY, STAMP + dt.timedelta(days=1)) is ok


def quote(code: str) -> dict[str, object]:
    return {
        "dm": code[:6],
        "t": f"{DAY} 15:30:00",
        "o": "2.01",
        "h": "2.01",
        "l": "2.01",
        "p": "2.01",
        "yc": "2.01",
        "v": "1.01",
        "cje": "203.01",
        "pv": 101,
    }


def members() -> dict[str, logic.Member]:
    ref = {k: Decimal("2.01") for k in logic.PRICES.values()}
    return {
        code: logic.Member(
            layer,
            dict(ref, volume=Decimal(101), amount=Decimal("203.01"), is_suspended=False),
        )
        for code, layer in zip(CODES, (*logic.LAYERS, "bj"), strict=True)
    }


def envelope(rows: list[object]) -> dict[str, object]:
    return {
        "endpoint": "api-245",
        "licence_id": str(LICENCE),
        "trade_date": DAY.isoformat(),
        "requested_at": STAMP.isoformat(),
        "fetched_at": STAMP.isoformat(),
        "rows": rows,
    }


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("requested_at", "2026-12-08T15:05:00+08:00"),
        ("fetched_at", "2026-12-08T17:10:01+08:00"),
        ("fetched_at", "2026-12-09T00:00:00+08:00"),
        ("requested_at", "2026-12-08T17:10"),
        ("rows", []),
        ("endpoint", "other"),
        ("licence_id", str(UUID(int=2))),
        ("trade_date", "2026-12-07"),
    ],
)
def test_no_qualified_receipt(tmp_path: Path, key: str, value: object) -> None:
    data = envelope([quote(CODES[0])])
    data[key] = value
    (tmp_path / "candidate.json").write_text(json.dumps(data))
    assert cli.first_receipt(tmp_path, LICENCE, DAY, STAMP) is None


@pytest.mark.parametrize(
    ("field", "value", "expected", "bucket"),
    [
        ("cje", "153.01", 0, "negative_within"),
        ("cje", "253.01", 0, "positive_within"),
        ("cje", "153", 10, "negative_outside"),
        ("cje", "253.02", 10, "positive_outside"),
        ("cje", "253.010000000000000000000000000000001", 10, "positive_outside"),
        ("p", "2.02", 10, "zero"),
        ("p", "2.011", 10, "zero"),
        ("v", "101", 10, "zero"),
        ("v", "1.0100000000000000000000000000001", 10, "zero"),
        ("v", "1.01", 0, "zero"),
    ],
)
def test_field_thresholds(field: str, value: str, expected: int, bucket: str) -> None:
    rows = [quote(code) for code in CODES]
    rows[0][field] = value
    receipt = logic.Receipt(STAMP, STAMP, list(reversed(rows)))
    results, _, status = logic.compare(members(), receipt, DAY, HISTORY)
    assert status == expected
    sh = results["sh_main"]
    assert sh.amount_delta == {bucket: 1}
    rate = sh.fields[{"cje": "amount", "v": "volume", "p": "close"}[field]]
    assert (rate.compared, rate.matched) == (1, int(not expected))
    assert sh.odd_lot_rate == 1
    assert tuple(results) == logic.LAYERS


@pytest.mark.parametrize(
    ("layer", "t", "ok"),
    [
        (0, "15:00:00", True),
        (1, "14:59:59", False),
        (2, "15:29:59", False),
        (3, "15:30:00", True),
        (3, "17:10:01", False),
    ],
)
def test_row_time(layer: int, t: str, ok: bool) -> None:
    rows = [quote(code) for code in CODES]
    rows[layer]["t"] = f"{DAY} {t}"
    results, _, status = logic.compare(
        members(), logic.Receipt(STAMP, STAMP, list(rows)), DAY, HISTORY
    )
    assert results[logic.LAYERS[layer]].counts["invalid_time"] == int(not ok)
    assert (status == 0) == ok


def test_duplicate_priority_and_exclusions() -> None:
    rows = [quote(code) for code in CODES]
    rows[0]["p"] = "1.99"
    rows.append(rows[1])
    universe = members()
    universe[CODES[2]].reference = {"is_suspended": True, "volume": 0}
    rows[2].update(v=0, cje=0)
    universe[CODES[3]].reference = None
    receipt = logic.Receipt(STAMP, STAMP, list(rows))
    layers, _, status = logic.compare(universe, receipt, DAY, HISTORY)
    assert layers["sh_main"].exit_code() == 10
    assert layers["sz_main"].counts == {"duplicate": 1}
    assert layers["chinext"].counts == {"suspended": 1}
    assert layers["star"].counts == {"ref_missing": 1}
    assert layers["chinext"].fields["close"].compared == 0
    assert status == 11
    universe[CODES[2]] = members()[CODES[2]]
    assert logic.compare(universe, receipt, DAY, HISTORY)[0]["chinext"].counts == {"zero_volume": 1}


def test_fetch_disabled_before_any_connection(
    forbidden_calls: Callable[[], AbstractContextManager[None]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = ["compare", "--mode", "fetch-once", *cli_args(tmp_path)]
    # 会让它失败的错误实现：fetch-once 被拒绝前先试连库或发一次 urllib 请求。
    with forbidden_calls():
        assert dispatch(["mairui-close-compare", *args]) == 20
    assert capsys.readouterr().out.strip().splitlines() == [
        "compare earliest_requested_at=- exit=20 reason=fetch_once_disabled"
    ]
    assert (
        json.loads(next(tmp_path.glob("*/compare.json")).read_text())["reason"]
        == "fetch_once_disabled"
    )


def registered_card(directory: Path, **changes: object) -> Path:
    directory.mkdir(exist_ok=True)
    data = {
        "card_id": "fixture",
        "licence_id": str(LICENCE),
        "trade_date": str(DAY),
        "min_ref_coverage": 0.95,
        "design_version": "COLLECTION-DESIGN@e4459727",
    } | changes
    card = directory / "fixture.json"
    card.write_text(json.dumps(data))
    return card


def history_receipt(code: str, volume: object = "1.01") -> dict[str, object]:
    return dict(
        envelope([{"t": str(DAY), "v": volume}]),
        endpoint="api-247",
        code=code,
        start=str(DAY),
        end=str(DAY),
    )


def cli_args(directory: Path, as_of: dt.datetime = STAMP) -> list[str]:
    return [
        "--trade-date",
        str(DAY),
        "--as-of",
        as_of.isoformat(),
        "--licence-id",
        str(LICENCE),
        "--output-dir",
        str(directory),
    ]


def assert_limitation_outputs(
    stdout: str, report: dict[str, Any], markdown: str, *, original: str | None
) -> None:
    if original is None:
        # 会让它失败的错误实现：给守卫拒绝或内部错误附加任一限制输出。
        assert "known_limitations=" not in stdout
        assert "known_limitations" not in report
        assert "verdict_before_limitations" not in report
        assert "已知限制" not in markdown
        return

    # 会让它失败的错误实现：自然 11 丢弃原判及限制清单（X1）。
    assert report["verdict_before_limitations"] == original
    limitations = report["known_limitations"]
    assert [item["id"] for item in limitations] == ["B1", "B2", "B4"]
    assert all(item["status"] == "未达标" for item in limitations)
    assert all(item["transferred_to"] == "MR01-IMPL2" for item in limitations)
    # 会让它失败的错误实现：stdout 只在改判时列限制（X3）或一律不列（M6）。
    assert stdout.splitlines()[-1].endswith(" known_limitations=B1,B2,B4")
    # 会让它失败的错误实现：Markdown 只在改判时列限制（X2）或一律不列（M7）。
    lines = markdown.splitlines()
    assert "## 已知限制（未达标，转 MR01-IMPL2）" in lines
    for code, description in cli.KNOWN_LIMITATIONS:
        assert f"- {code}：{description}" in lines


@pytest.mark.parametrize(
    ("command", "original_code", "reason"),
    [
        # 会让它失败的错误实现：precheck 或 compare 的成功原判仍退出 0。
        ("precheck", 0, "precheck_passed"),
        ("compare", 0, "passed"),
        # 会让它失败的错误实现：mismatch 原 10 未改判（M4）。
        ("compare", 10, "mismatch"),
        # 会让它失败的错误实现：覆盖 precheck_insufficient 原判或漏列限制（X1–X3）。
        ("precheck", 11, "precheck_insufficient"),
        # 会让它失败的错误实现：缺快照回执的自然 11 漏记原判或限制（X1–X3）。
        ("compare", 11, "receipt_missing"),
        # 会让它失败的错误实现：比较证据不足的自然 11 漏记原判或限制（X1–X3）。
        ("compare", 11, "insufficient_evidence"),
        # 会让它失败的错误实现：日志不足的自然 11 漏记原判或限制（X1–X3）。
        ("precheck", 11, "log_history_insufficient"),
        # 会让它失败的错误实现：缺历史目录的自然 11 漏记原判或限制。
        ("compare", 11, "history_evidence_missing"),
        # 会让它失败的错误实现：守卫 20 也被改判或附加限制清单（M10）。
        ("precheck", 20, "not_trading_day"),
        # 会让它失败的错误实现：内部异常也被改判或附加限制清单。
        ("compare", 30, "internal_error"),
    ],
)
def test_cli_limitation_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    original_code: int,
    reason: str,
) -> None:
    card = registered_card(tmp_path / "cards")
    args = [command, *cli_args(tmp_path), "--card-id", "fixture", "--card-dir", str(card.parent)]

    def evaluate_report(_: argparse.Namespace, __: cli.ExecutionCard) -> cli.Report:
        if original_code == 30:
            raise RuntimeError("synthetic evaluation error")
        return cli.Report(original_code, reason)

    evaluate = create_autospec(cli._evaluate, spec_set=True, side_effect=evaluate_report)
    monkeypatch.setattr(cli, "_evaluate", evaluate)
    changed = original_code in (0, 10)
    expected_code = 11 if changed else original_code
    assert cli.main(args) == expected_code
    evaluate.assert_called_once()
    path = next(tmp_path.glob(f"*/{command}.json"))
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["exit_code"] == expected_code
    assert report["reason"] == ("known_limitations_unresolved" if changed else reason)
    assert_limitation_outputs(
        capsys.readouterr().out,
        report,
        path.with_suffix(".md").read_text(encoding="utf-8"),
        original=reason if expected_code == 11 else None,
    )


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ([], "card_unmatched"),
        (["--card-id", "../fixture"], "card_unmatched"),
        (["--card-id", "x" * 65], "card_unmatched"),
        (["--card-id", "999991"], "card_unmatched"),
        (["--card-id", "fixture", "--min-ref-coverage", "0.96"], "card_unmatched"),
        (["--card-id", "fixture", "--licence-id", ""], "licence_missing_or_invalid"),
        (
            ["--card-id", "fixture", "--min-ref-coverage", "0.94999"],
            "card_unmatched",
        ),
        (
            ["--card-id", "fixture", "--min-ref-coverage", "1.001"],
            "card_unmatched",
        ),
    ],
)
def test_guards(
    forbidden_calls: Callable[[], AbstractContextManager[None]],
    tmp_path: Path,
    extra: list[str],
    reason: str,
) -> None:
    card = registered_card(tmp_path / "cards")
    # 会让它失败的错误实现：参数或执行卡守卫拒绝前吞错试连一次库再返回 20。
    with forbidden_calls():
        args = ["precheck", *cli_args(tmp_path), "--card-dir", str(card.parent), *extra]
        assert cli.main(args) == 20
    report = next(tmp_path.glob("*/precheck.json"))
    assert json.loads(report.read_text())["reason"] == reason
    assert report.parent.name.startswith("precheck-invalid-card-")


@pytest.mark.parametrize(
    ("length", "flag", "status"),
    [(64, None, 11), (64, "0.980", 11), (64, "0.95", 20), (65, None, 20)],
)
def test_registered_threshold_and_max_id(
    forbidden_calls: Callable[[], AbstractContextManager[None]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    length: int,
    flag: str | None,
    status: int,
) -> None:
    card_id = "x" * length
    card = registered_card(tmp_path / "cards", card_id=card_id, min_ref_coverage=0.98)
    card.rename(card.with_name(f"{card_id}.json"))
    args = ["--card-id", card_id, "--card-dir", str(card.parent)]

    def observe(_: argparse.Namespace, checked: cli.ExecutionCard) -> cli.Report:
        assert checked.minimum == Decimal("0.98")
        return cli.Report(0, "precheck_passed")

    if status != 20:
        monkeypatch.setattr(
            cli, "_evaluate", create_autospec(cli._evaluate, spec_set=True, side_effect=observe)
        )
    if flag is not None:
        args.extend(["--min-ref-coverage", flag])
    # 会让它失败的错误实现：阈值不符或卡号超长时仍调用 _evaluate 再返回 20。
    with forbidden_calls() if status == 20 else nullcontext():
        assert cli.main(["precheck", *cli_args(tmp_path), *args]) == status
    report = json.loads(next(tmp_path.glob("*/precheck.json")).read_text())
    if status == 20:
        assert report["reason"] == "card_unmatched"
    else:
        assert report["reason"] == "known_limitations_unresolved"
        assert report["verdict_before_limitations"] == "precheck_passed"


@pytest.mark.parametrize(
    ("option", "label"),
    [("--trade-date", "--trade-date"), ("--min-ref-total", "未知参数")],
)
def test_rejected_arguments(
    forbidden_calls: Callable[[], AbstractContextManager[None]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    option: str,
    label: str,
) -> None:
    value = "4" if option == "--min-ref-total" else CODES[0]
    # 会让它失败的错误实现：解析非法参数时先初始化数据库或启动评估再退出 2。
    with forbidden_calls(), pytest.raises(SystemExit) as exc:
        cli.main(["precheck", *cli_args(tmp_path), option, value])
    assert exc.value.code == 2
    assert capsys.readouterr().err == f"参数错误：{label}\n"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("missing_ref", "ref_missing"),
        ("incomplete_ref", "ref_incomplete"),
        ("missing", "volume_evidence_missing"),
        ("snapshot_only", "volume_evidence_missing"),
        ("nonnumeric", "volume_evidence_missing"),
        ("early", "invalid_time"),
        ("zero", "zero_volume"),
    ],
)
def test_exclusions_with_comparable_peer(case: str, expected: str) -> None:
    roster = members()
    peer = roster["999995.SH"] = logic.Member("sh_main", roster.pop(CODES[-1]).reference)
    if case == "missing_ref":
        peer.reference = None
    elif case == "incomplete_ref":
        assert peer.reference is not None
        peer.reference = dict(peer.reference, amount=None)
    rows = [quote(code) for code in roster]
    if case not in ("missing", "snapshot_only"):
        rows[-1]["t"] = f"{DAY} 14:59:00"
    if case in ("missing", "snapshot_only"):
        del rows[-1]["v"]
    elif case == "nonnumeric":
        rows[-1]["v"] = True
    elif case == "zero":
        rows[-1]["v"] = 0
    history = dict(HISTORY)
    if case == "snapshot_only":
        history["999995.SH"] = Decimal("1.01")
    layers, _, status = logic.compare(roster, logic.Receipt(STAMP, STAMP, list(rows)), DAY, history)
    counts = {expected: 1}
    if case in ("early", "missing", "nonnumeric"):
        counts["history_evidence_missing"] = 1
    if case == "nonnumeric":
        counts["invalid_time"] = 1
    insufficient = case in ("early", "missing", "nonnumeric", "snapshot_only")
    assert layers["sh_main"].exit_code() == status == (11 if insufficient else 0)
    assert layers["sh_main"].counts == counts
    assert all(f.compared == 1 for f in layers["sh_main"].fields.values())


def test_receipts_keep_one_complete_batch(tmp_path: Path) -> None:
    data = envelope([quote(CODES[0])])
    (tmp_path / "z.json").write_text(json.dumps(data))
    (tmp_path / "b.json").write_text(json.dumps(dict(data, rows=[quote(CODES[2])])))
    (tmp_path / "0.json").write_text("1e9999999999999999999999999999")
    (tmp_path / "1.json").write_bytes(b"\xff")
    later = (STAMP + dt.timedelta(minutes=2)).isoformat()
    data.update(requested_at=later, fetched_at=later, rows=[quote(CODES[1])])
    (tmp_path / "a.json").write_text(json.dumps(data))
    first = cli.first_receipt(tmp_path, LICENCE, DAY, STAMP + dt.timedelta(hours=1))
    assert first is not None
    assert first.rows == [quote(CODES[2])]


def test_database_error_is_redacted(
    forbidden_calls: Callable[[], AbstractContextManager[None]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unavailable(*args: object) -> None:
        raise RuntimeError("synthetic diagnostic for 999991")

    monkeypatch.setenv("DATABASE_URL", "fixture")
    card = registered_card(tmp_path / "cards")
    args = ["precheck", *cli_args(tmp_path), "--card-dir", str(card.parent), "--card-id", "fixture"]
    with monkeypatch.context() as scoped:
        scoped.setattr(cli, "engine_for", unavailable)
        assert cli.main(args) == 30
    assert "9999" not in capsys.readouterr().out
    folder = tmp_path / "precheck-fixture-2026-12-08-20261208T091000000000Z"
    first = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert first.keys() == {"precheck.md", "precheck.json"}
    assert all(b"9999" not in content for content in first.values())
    # 会让它失败的错误实现：发现输出已存在后仍调用 run 或试连库再返回 20。
    with forbidden_calls():
        assert cli.main(args) == 20
    assert "reason=output_exists" in capsys.readouterr().out
    assert first == {p.name: p.read_bytes() for p in folder.iterdir()}


def test_partial_report_can_retry(
    forbidden_calls: Callable[[], AbstractContextManager[None]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_summary(source: Path, target: Path) -> None:
        if target.suffix == ".json":
            raise OSError
        source.rename(target)

    monkeypatch.delenv("AIA_MAIRUI_CARD_DIR", raising=False)
    args = ["precheck", *cli_args(tmp_path)]
    # 会让它失败的错误实现：卡目录缺失时仍试连库，再在回滚后重试。
    with forbidden_calls(), monkeypatch.context() as scoped:
        scoped.setattr(os, "replace", fail_summary)
        assert cli.main(args) == 30
    assert not list(tmp_path.iterdir())
    # 会让它失败的错误实现：重试发现卡目录缺失后仍试连库再返回 20。
    with forbidden_calls():
        assert cli.main(args) == 20
    assert (
        json.loads(next(tmp_path.glob("*/precheck.json")).read_text())["reason"]
        == "card_registry_missing"
    )


def test_identity_conflict_cannot_be_hidden_by_an_extra_matching_row() -> None:
    rows = [quote(code) for code in CODES]
    rows.append({**rows[0], "code": CODES[1]})
    roster = members()
    roster[CODES[0]].reference = {"is_suspended": True, "volume": 0}
    roster[CODES[2]].reference = {"is_suspended": True, "volume": 0}
    rows[2]["v"] = 0  # cje remains positive
    compared, identities, status = logic.compare(
        roster, logic.Receipt(STAMP, STAMP, list(rows)), DAY, HISTORY
    )
    assert compared["chinext"].counts == {"pending": 1}
    assert identities["conflicting_identity"] == 1
    assert compared["sh_main"].counts["identity_conflict"] == 1
    assert compared["sz_main"].counts["identity_conflict"] == 1
    assert status == 11


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "absent",
        "id",
        "licence",
        "date",
        "floor",
        "ceiling",
        "version",
        "no_version",
        "incomplete",
        "symlink",
        "directory",
        "malformed",
    ],
)
def test_registry_guards(
    forbidden_calls: Callable[[], AbstractContextManager[None]],
    tmp_path: Path,
    case: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = registered_card(tmp_path / "registry")
    monkeypatch.delenv("AIA_MAIRUI_CARD_DIR", raising=False)
    if case != "missing":
        monkeypatch.setenv("AIA_MAIRUI_CARD_DIR", str(card.parent))
    changes: dict[str, dict[str, object]] = {
        "id": {"card_id": "different"},
        "licence": {"licence_id": str(UUID(int=2))},
        "date": {"trade_date": "2026-12-07"},
        "floor": {"min_ref_coverage": 0.94},
        "ceiling": {"min_ref_coverage": 1.001},
        "version": {"design_version": "other"},
    }
    if case in changes:
        registered_card(card.parent, **changes[case])
    elif case == "no_version":
        data = json.loads(card.read_text())
        del data["design_version"]
        card.write_text(json.dumps(data))
    elif case == "incomplete":
        card.write_text("{}")
    elif case == "malformed":
        card.write_text("{")
    elif case in {"symlink", "absent", "directory"}:
        other = card.rename(card.with_suffix(".other"))
        if case == "symlink":
            card.symlink_to(other)
        elif case == "directory":
            card.mkdir()
    # 会让它失败的错误实现：卡目录缺失或卡校验失败时仍试连库再返回 20。
    with forbidden_calls():
        assert cli.main(["precheck", *cli_args(tmp_path), "--card-id", "fixture"]) == 20
    report = next(tmp_path.glob("*/precheck.json")).read_text()
    assert json.loads(report)["reason"] == (
        "card_registry_missing" if case == "missing" else "card_unmatched"
    )
    assert str(LICENCE) not in report


def test_compare_requires_history_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    card = registered_card(tmp_path / "registry")
    monkeypatch.setenv("AIA_MAIRUI_CARD_DIR", str(card.parent))
    monkeypatch.setenv("DATABASE_URL", "fixture")
    # 会让它失败的错误实现：缺历史回执目录时仍试连库、读快照回执或读历史回执再返回 11。
    engine_for = create_autospec(original_engine_for, spec_set=True, side_effect=AssertionError)
    first_receipt = create_autospec(cli.first_receipt, spec_set=True, side_effect=AssertionError)
    history_volumes = create_autospec(
        cli.history_volumes, spec_set=True, side_effect=AssertionError
    )
    monkeypatch.setattr(cli, "engine_for", engine_for)
    monkeypatch.setattr(cli, "first_receipt", first_receipt)
    monkeypatch.setattr(cli, "history_volumes", history_volumes)
    # 会让它失败的错误实现：缺历史回执目录时吞错尝试外连再返回 11。
    with forbid_http(), patch.object(
        socket.socket, "connect", autospec=True, side_effect=AssertionError
    ) as connect:
        assert cli.main(["compare", *cli_args(tmp_path), "--card-id", "fixture"]) == 11
    connect.assert_not_called()
    path = next(tmp_path.glob("*/compare.json"))
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["exit_code"] == 11
    assert report["reason"] == "history_evidence_missing"
    assert_limitation_outputs(
        capsys.readouterr().out,
        report,
        path.with_suffix(".md").read_text(encoding="utf-8"),
        original="history_evidence_missing",
    )
    engine_for.assert_not_called()
    first_receipt.assert_not_called()
    history_volumes.assert_not_called()


def test_history_selection(tmp_path: Path) -> None:
    later = STAMP + dt.timedelta(minutes=1)
    first = history_receipt(CODES[0])
    for name, record in {
        "z": history_receipt(CODES[0], "1.010"),
        "b": dict(first, fetched_at=later.isoformat()),
        "a": dict(
            history_receipt(CODES[0], 8),
            requested_at=later.isoformat(),
            fetched_at=later.isoformat(),
        ),
        "early": dict(
            first, code=CODES[1], requested_at=(STAMP - dt.timedelta(seconds=1)).isoformat()
        ),
        "late": dict(
            first, code=CODES[1], fetched_at=(later + dt.timedelta(seconds=1)).isoformat()
        ),
        "licence": dict(first, code=CODES[1], licence_id=str(UUID(int=2))),
        "endpoint": dict(first, code=CODES[1], endpoint="api-245"),
        "range": dict(first, code=CODES[1], start="2026-12-09"),
        "date": dict(first, code=CODES[1], rows=[{"t": "2026-12-07", "v": 1}]),
        "duplicate": dict(first, code=CODES[1], rows=[{"t": str(DAY), "v": 1}] * 2),
        "bad": history_receipt(CODES[1], True),
        "conflict": dict(first, code=CODES[1], rows=[{"t": str(DAY), "v": 1, "dm": CODES[0]}]),
    }.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(record))
    (tmp_path / "corrupt.json").write_bytes(b"\xff")
    target = tmp_path / "ignored"
    target.write_text(json.dumps(history_receipt(CODES[2])))
    (tmp_path / "link.json").symlink_to(target)
    (tmp_path / "after-bar.json").write_text(
        json.dumps(dict(first, code=CODES[1], fetched_at=later.isoformat()))
    )
    bounds = {CODES[0]: later, CODES[1]: STAMP, CODES[2]: later}
    assert cli.history_volumes(tmp_path, LICENCE, DAY, later, bounds) == {CODES[0]: Decimal("1.01")}


@pytest.mark.parametrize(
    "row",
    [
        {"t": "20261208"},
        {"t": "2026-12-08 00:00:00"},
        {"code": "999991.sh"},
        {"dm": 999991},
    ],
)
def test_normalized_history(tmp_path: Path, row: dict[str, object]) -> None:
    record = history_receipt(CODES[0])
    record["rows"] = [{"t": str(DAY), "v": "1.01", **row}]
    (tmp_path / "history.json").write_text(json.dumps(record))
    assert cli.history_volumes(tmp_path, LICENCE, DAY, STAMP, {CODES[0]: STAMP}) == {
        CODES[0]: Decimal("1.01")
    }


@pytest.mark.parametrize("separate", [True, False])
def test_conflicting_history(tmp_path: Path, separate: bool) -> None:
    record = history_receipt(CODES[0])
    second = {"t": "20261208", "v": "2"}
    if separate:
        (tmp_path / "another.json").write_text(json.dumps(dict(record, rows=[second])))
    else:
        record["rows"] = [{"t": str(DAY), "v": "1.01"}, second]
    (tmp_path / "receipt.json").write_text(json.dumps(record))
    history = cli.history_volumes(tmp_path, LICENCE, DAY, STAMP, {CODES[0]: STAMP})
    receipt = logic.Receipt(STAMP, STAMP, [quote(code) for code in CODES])
    layers, _, status = logic.compare(members(), receipt, DAY, HISTORY | history)
    assert layers["sh_main"].exit_code() == status == 11
    assert layers["sh_main"].counts == {"history_evidence_conflict": 1}
    assert layers["sh_main"].fields["volume"].compared == 0


def test_three_way_volume_and_missing_priority() -> None:
    roster = members()
    receipt = logic.Receipt(STAMP, STAMP, [quote(code) for code in CODES])
    # Both raw lots agree, but the stored share count differs.
    ref = roster[CODES[0]].reference
    assert ref is not None
    roster[CODES[0]].reference = dict(ref, volume=102)
    layers, _, status = logic.compare(roster, receipt, DAY, HISTORY)
    assert status == 10
    assert layers["sh_main"].fields["volume"].matched == 0

    history = dict(HISTORY)
    history[CODES[0]] = Decimal("1.01000000000000000000000000000001")
    roster = members()
    layers, _, status = logic.compare(roster, receipt, DAY, history)
    assert status == 10
    assert layers["sh_main"].fields["volume"].matched == 0
    peer = "999995.SH"
    roster[peer] = logic.Member("sh_main", roster.pop(CODES[-1]).reference)
    layers, _, status = logic.compare(roster, receipt, DAY, history)
    assert status == 11
    sh = layers["sh_main"]
    assert sh.exit_code() == 11
    assert sh.counts["history_evidence_missing"] == 1
    assert sh.fields["volume"].compared == 1
    assert sh.fields["close"].compared == 2
