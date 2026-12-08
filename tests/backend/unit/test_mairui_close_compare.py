"""Synthetic receipt and coverage tests. No real securities, credentials or network."""

# ruff: noqa: S101
import datetime as dt
import json
import os
import socket
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from app.cli import mairui_close_compare as cli
from app.cli.__main__ import main as dispatch
from app.marketdata import close_comparison as logic
from app.marketdata.daily_finality import BEIJING

DAY = dt.date(2026, 12, 8)
LICENCE = UUID(int=1)
STAMP = dt.datetime.combine(DAY, dt.time(17, 10), BEIJING)
CODES = ("999991.SH", "999992.SZ", "999993.SZ", "999994.SH", "999995.BJ")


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
        {k: (n, q, 0) for k, (n, q) in zip(logic.LAYERS, counts, strict=True)},
        logic.MIN_COVERAGE,
        total,
    )
    assert status == expected
    assert qualified == sum(q for _, q in counts)
    for layer, (n, q) in zip(layers.values(), counts, strict=True):
        assert layer.ref_missing == n - q
        assert layer.status == ("达标" if n and Decimal(q) / n >= Decimal("0.95") else "参照不足")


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
    results, _, status = logic.compare(members(), receipt, DAY)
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
    results, _, status = logic.compare(members(), logic.Receipt(STAMP, STAMP, list(rows)), DAY)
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
    layers, _, status = logic.compare(universe, receipt, DAY)
    assert layers["sh_main"].exit_code() == 10
    assert layers["sz_main"].counts == {"duplicate": 1}
    assert layers["chinext"].counts == {"suspended": 1}
    assert layers["star"].counts == {"ref_missing": 1}
    assert layers["chinext"].fields["close"].compared == 0
    assert status == 11
    universe[CODES[2]] = members()[CODES[2]]
    assert logic.compare(universe, receipt, DAY)[0]["chinext"].counts == {"zero_volume": 1}


def test_fetch_disabled_before_any_connection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def deny(*args: object) -> None:
        pytest.fail("unexpected network connection")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(cli, "engine_for", deny)
    args = ["compare", "--mode", "fetch-once", *cli_args(tmp_path)]
    assert dispatch(["mairui-close-compare", *args]) == 20
    assert capsys.readouterr().out.strip().splitlines() == [
        "compare earliest_requested_at=- exit=20 reason=fetch_once_disabled"
    ]
    assert (
        json.loads(next(tmp_path.glob("*/compare.json")).read_text())["reason"]
        == "fetch_once_disabled"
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


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ([], "card_missing"),
        (["--card-id", "  "], "card_missing"),
        (["--card-id", "fixture", "--licence-id", ""], "licence_missing_or_invalid"),
        (
            ["--card-id", "fixture", "--min-ref-coverage", "0.94999"],
            "invalid_min_ref_coverage",
        ),
        (
            ["--card-id", "fixture", "--min-ref-coverage", "1.001"],
            "invalid_min_ref_coverage",
        ),
    ],
)
def test_guards(tmp_path: Path, extra: list[str], reason: str) -> None:
    assert cli.main(["precheck", *cli_args(tmp_path), *extra]) == 20
    assert json.loads(next(tmp_path.glob("*/precheck.json")).read_text())["reason"] == reason


@pytest.mark.parametrize(
    ("option", "label"),
    [("--trade-date", "--trade-date"), ("--min-ref-total", "未知参数")],
)
def test_rejected_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], option: str, label: str
) -> None:
    value = "4" if option == "--min-ref-total" else CODES[0]
    with pytest.raises(SystemExit) as exc:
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
        ("nonnumeric", "volume_evidence_missing"),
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
    rows[-1]["t"] = f"{DAY} 14:59:00"
    if case == "missing":
        del rows[-1]["v"]
    elif case == "nonnumeric":
        rows[-1]["v"] = True
    elif case == "zero":
        rows[-1]["v"] = 0
    layers, _, status = logic.compare(roster, logic.Receipt(STAMP, STAMP, list(rows)), DAY)
    assert status == 0
    assert layers["sh_main"].counts == {expected: 1}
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unavailable(*args: object) -> None:
        raise RuntimeError("synthetic diagnostic for 999991")

    monkeypatch.setenv("DATABASE_URL", "fixture")
    monkeypatch.setattr(cli, "engine_for", unavailable)
    args = ["precheck", *cli_args(tmp_path), "--card-id", "../fi/x:t_1-"]
    assert cli.main(args) == 30
    assert "9999" not in capsys.readouterr().out
    folder = tmp_path / "precheck-fixt_1--2026-12-08-20261208T091000000000Z"
    first = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert first.keys() == {"precheck.md", "precheck.json"}
    assert all(b"9999" not in content for content in first.values())
    monkeypatch.setattr(cli, "run", lambda _: pytest.fail("duplicate invocation"))
    assert cli.main(args) == 20
    assert "reason=output_exists" in capsys.readouterr().out
    assert first == {p.name: p.read_bytes() for p in folder.iterdir()}


def test_partial_report_can_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_summary(source: Path, target: Path) -> None:
        if target.suffix == ".json":
            raise OSError
        source.rename(target)

    args = ["precheck", *cli_args(tmp_path)]
    with monkeypatch.context() as scoped:
        scoped.setattr(os, "replace", fail_summary)
        assert cli.main(args) == 30
    assert not list(tmp_path.iterdir())
    assert cli.main(args) == 20
    assert (
        json.loads(next(tmp_path.glob("*/precheck.json")).read_text())["reason"] == "card_missing"
    )


def test_identity_conflict_cannot_be_hidden_by_an_extra_matching_row() -> None:
    rows = [quote(code) for code in CODES]
    rows.append({**rows[0], "code": CODES[1]})
    roster = members()
    roster[CODES[0]].reference = {"is_suspended": True, "volume": 0}
    roster[CODES[2]].reference = {"is_suspended": True, "volume": 0}
    rows[2]["v"] = 0  # cje remains positive
    compared, identities, status = logic.compare(
        roster, logic.Receipt(STAMP, STAMP, list(rows)), DAY
    )
    assert compared["chinext"].counts == {"pending": 1}
    assert identities["conflicting_identity"] == 1
    assert compared["sh_main"].counts["identity_conflict"] == 1
    assert compared["sz_main"].counts["identity_conflict"] == 1
    assert status == 11
