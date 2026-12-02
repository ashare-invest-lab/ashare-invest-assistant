"""Synthetic-only HTTP import rehearsal. Launch only with the disposable socket runner."""

# ruff: noqa: S101, PT018
# Assertions are fixture checks, evaluated by Python without -O.
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import logging
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import create_engine, text

from app.config import Settings
from app.importing.parsers import PARSERS
from app.importing.text import display_width
from app.main import create_app
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.reports.service import build
from selfchecks.pnl_fixture_readings import Basis, archive_reading, fixture_basis


def offline(event: str, args: tuple[Any, ...]) -> None:
    if event == "socket.__new__" and args[1] in (socket.AF_INET, socket.AF_INET6):
        raise RuntimeError("network sockets disabled for import rehearsal")


sys.addaudithook(offline)
BJ = ZoneInfo("Asia/Shanghai")
BASE = "/api/v1"
PG_TRUE = "t"
# This numeric token satisfies the parser syntax; this market exists only in the isolated fixture.
BARE = "699997"
CODE = BARE + ".SH"
NAME = "虚构甲"
root = Path(sys.argv[1]).resolve()
assert root.parent == Path(tempfile.gettempdir()) and re.fullmatch(
    r"pnl-input-[A-Za-z0-9]{8}", root.name
)
pg = "pnl-input-pg-" + root.name.rsplit("-", 1)[1]
assert pg == sys.argv[2] and (root / "pg/.s.PGSQL.5432").is_socket()
url = f"postgresql+psycopg://postgres@/postgres?host={root}/pg"
redis = f"unix://{root}/redis/redis.sock"
engine = create_engine(url)
st = Settings(
    app_env="test",
    database_url=url,
    redis_url=redis,
    session_cookie_secure=False,
    registration_mode="open",
    app_master_key=secrets.token_urlsafe(40),
    import_storage_path=root / "uploads",
)
app = create_app(st)
logging.disable(logging.CRITICAL)
c = TestClient(app, base_url="http://testserver", headers={"Origin": "http://testserver"})
started = dt.datetime.now(BJ)
if not dt.time(17, 21) <= started.time() <= dt.time(23, 55):
    raise SystemExit("Use the Shanghai 17:21–23:55 window; database commits are never backdated.")
day = started.date()
prev = day - dt.timedelta(days=1)


def at(d: dt.date, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime.combine(d, dt.time(hour, minute), BJ)


def check(res: Response, expected: int) -> dict[str, Any]:
    if res.status_code != expected:
        j = res.json()
        error = j.get("error", {}) if isinstance(j, dict) else {}
        raise AssertionError(
            (res.status_code, expected, error.get("code"), str(error.get("details", {}))[:450])
        )
    return res.json()


pw = "Ab9!" + secrets.token_urlsafe(22)
login = "fixture_" + secrets.token_hex(5)
out = check(
    c.post(
        BASE + "/auth/register", json={"username": login, "password": pw, "display_name": "演习"}
    ),
    201,
)
owner = uuid.UUID(out["id"])
# Bootstrap only the synthetic principal approval. Accounts and their facts use authenticated HTTP.
with engine.begin() as db:
    db.execute(text("UPDATE app.users SET status='approved' WHERE id=:i"), {"i": owner})
session = check(c.post(BASE + "/auth/login", json={"username": login, "password": pw}), 200)
c.headers.update({"X-CSRF-Token": session["csrf_token"]})


def idem() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid.uuid4())}


def account(alias: str) -> str:
    return check(
        c.post(
            BASE + "/accounts", headers=idem(), json={"alias": alias, "broker_name": "合成券商"}
        ),
        201,
    )["id"]


a = account("合成甲")
b = account("合成乙")


def upload(acc: str, kind: str, payload: str, **fields: str) -> dict[str, int]:
    batch = check(
        c.post(
            BASE + "/imports",
            data={"account_id": acc, "kind": kind, **fields},
            files={
                "file": (
                    "fixture.csv" if kind == "cash_movements" else "fixture.txt",
                    payload.encode("utf-8-sig"),
                    "text/plain",
                )
            },
        ),
        201,
    )["batch_id"]
    detail = check(c.get(f"{BASE}/imports/{batch}"), 200)
    assert detail["status"] == "previewed", (
        kind,
        detail["status"],
        [x["code"] for x in detail["file_findings"]],
    )
    assert detail["stats"]["error"] == 0, (kind, detail["stats"])
    result = check(
        c.post(
            f"{BASE}/imports/{batch}/confirm",
            headers=idem(),
            json={"mode": "all", "acknowledge_warnings": True},
        ),
        200,
    )
    assert result["status"] == "committed"
    return result["written"]


def fixed(*fields: str | int) -> str:
    return "".join(str(x) + " " * (18 - display_width(str(x))) for x in fields).rstrip() + "\n"


def tdx_header(parser: str, fields: str) -> str:
    names = {col.field: col.name for col in PARSERS[parser].columns}
    return fixed(*(names[field] for field in fields.split()))


def positions(cash: int, qty: int) -> str:
    mv = qty * 8
    return (
        f"人民币: 余额:{cash} 可用:{cash} 可取:{cash} 参考市值:{mv} 资产:{cash + mv}\n"
        + tdx_header(
            "tdx_positions_v1",
            "security_code name qty sellable_qty cost_price last_price market_value",
        )
        + fixed(BARE, NAME, qty, qty, 8, 8, mv)
    )


def cashfile(deposit: bool = True) -> str:
    return "发生日期,业务名称,发生金额,发生时间,币种\n" + (
        f"{day},银行转证券,25,10:10:00,人民币\n" if deposit else ""
    )


with engine.begin() as db:
    db.execute(
        text(
            "INSERT INTO market.securities(code,type,name,exchange,board,listing_status) "
            "VALUES (:code,'stock',:name,'SH','main','listed')"
        ),
        {"code": CODE, "name": NAME},
    )

assert (
    upload(a, "positions", positions(100, 2), snapshot_as_of=at(prev, 17, 20).isoformat())[
        "snapshot_positions"
    ]
    == 1
)
print("PASS prior positions HTTP 201 -> previewed -> confirm 200; 1 snapshot row", flush=True)
assert (
    upload(a, "positions", positions(125, 2), snapshot_as_of=at(day, 17, 20).isoformat())[
        "snapshot_positions"
    ]
    == 1
)
assert (
    upload(b, "cash_movements", cashfile(), coverage_from=str(day), coverage_to=str(day))[
        "cash_movements"
    ]
    == 1
)
print("PASS current positions and same-owner separate-account cash file", flush=True)

# Market/calendar/permission fixtures only. No remote source, HTTP client, real credential
# or account fact is used here. Placeholder blobs are generated inside the fresh database.
with engine.begin() as db:
    for d in (prev, day):
        db.execute(
            text(
                "INSERT INTO market.trading_calendar(date,is_open,source,first_seen_at,fetched_at) "
                "VALUES (:d,true,'reference',:t,:t)"
            ),
            {"d": d, "t": at(prev, 8)},
        )
    lic = db.execute(
        text(
            "INSERT INTO app.user_data_licences(user_id,ciphertext,licence_hmac,"
            "seal_key_version,tier,status) VALUES (:u,uuid_send(gen_random_uuid()),"
            "uuid_send(gen_random_uuid()),1,'free','active') RETURNING id"
        ),
        {"u": owner},
    ).scalar_one()
    for d in (prev, day):
        bar = DailyBar(
            CODE,
            d,
            "none",
            Decimal(8),
            Decimal(8),
            Decimal(8),
            Decimal(8),
            Decimal(8),
            Decimal(20),
            Decimal(160),
            False,
        )
        changes = upsert_daily_bars(
            db,
            DailyBarsResult(bars=[bar]),
            source="mairui",
            licence_id=lic,
            fetched_at=dt.datetime.now(dt.UTC),
        )
        assert changes.inserted == 1


def terminal(acc: str) -> tuple[str | None, list[str]]:
    val = check(c.get(BASE + "/terminal", params={"account_id": acc}), 200)
    assert val["account"]["account_id"] == acc
    return val["account"]["pnl_day"], [
        x["message"] for x in val["gaps"] if x["key"] == "account.pnl_day"
    ]


v, gap = terminal(a)
assert v is None and any("流水覆盖" in x for x in gap), (
    "wrong-account coverage must not count",
    v,
    gap,
)
assert (
    upload(b, "positions", positions(125, 2), snapshot_as_of=at(day, 17, 20).isoformat())[
        "snapshot_positions"
    ]
    == 1
)
v, gap = terminal(b)
assert v is None and any("上一交易日" in x for x in gap), (
    "other account's base must not count",
    v,
    gap,
)
print(
    "PASS sibling coverage and sibling prior material do not fill missing account inputs",
    flush=True,
)


def basis_at(acc: str, cutoff: dt.datetime) -> Basis | None:
    with engine.begin() as db:
        db.execute(text("SET TRANSACTION READ ONLY"))
        db.execute(text("SET LOCAL TIME ZONE 'Asia/Shanghai'"))
        return fixture_basis(db, owner, acc, prev, day, cutoff)


# Real negative controls: sibling owns the cash journal / sibling owns the only prior snapshot.
absent_cash = basis_at(a, dt.datetime.now(dt.UTC))
absent_prior = basis_at(b, dt.datetime.now(dt.UTC))
assert absent_cash is None and absent_prior is None


def report(expected: Basis) -> dt.datetime:
    now = dt.datetime.now(dt.UTC)
    with engine.begin() as db:
        rid = build(db, owner, day, now)
        stamp = db.execute(
            text("SELECT generated_at FROM app.daily_reports WHERE id=:i"), {"i": rid}
        ).scalar_one()
    body = check(c.get(f"{BASE}/daily-reports/{day}"), 200)
    assert body["account_id"] == a and body["date"] == day.isoformat()
    assert dt.datetime.fromisoformat(body["generated_at"]) == stamp
    assert body["account"] is not None
    actual = basis_at(a, stamp)
    assert actual == expected
    has_gap = any(x["key"] == "account.pnl_day" for x in body["gaps"])
    reading = archive_reading(body["account"]["pnl_day"], has_gap, actual)
    print("observed archive:", reading, "; real external completeness unknown", flush=True)
    return stamp


def diagnose(stamp: dt.datetime) -> dict[str, str] | None:
    if not sys.argv[3]:
        return None
    path = Path(sys.argv[3])
    blob = path.read_bytes()
    assert (
        hashlib.sha256(blob).hexdigest()
        == "8168ead4c7254ba907a4d1dd250f444fe8c45b4f053cd86891738f88993a68b8"
    )
    cmd = [
        "/bin/bash",
        str(Path(__file__).with_name("pnl-local-docker.sh")),
        str(root / "docker-client"),
        "exec",
        "-i",
        pg,
        "psql",
        "-X",
        "-q",
        "--csv",
        "-U",
        "postgres",
        "-v",
        f"day={day}",
        "-v",
        "cutoff=" + stamp.isoformat(),
        "-f",
        "-",
    ]
    proc = subprocess.run(cmd, input=blob, capture_output=True, check=False)  # noqa: S603
    assert proc.returncode == 0, proc.stderr.decode()
    rows = list(csv.DictReader(io.StringIO(proc.stdout.decode())))
    assert len(rows) == 1 and rows[0]["matched_reports"] == "1"
    assert rows[0]["strictly_calculable"] in ("", "f") and rows[0]["confirmed_exact_zero"] == ""
    return rows[0]


# Cash-only correction: unchanged prices/quantities, actual asset increase equals net deposit.
assert (
    upload(a, "cash_movements", cashfile(), coverage_from=str(day), coverage_to=str(day))[
        "cash_movements"
    ]
    == 1
)
v, gap = terminal(a)
assert Decimal(v) == 0 and not gap, ("cash-only transfer must be neutral", v, gap)
independent = (Decimal(125) + 2 * Decimal(8)) - (Decimal(100) + 2 * Decimal(8)) - Decimal(25)
assert independent == 0
stamp = report(Basis(Decimal(116), Decimal(141), Decimal(25), Decimal(0)))
diag = diagnose(stamp)
if diag:
    assert (
        diag["database_inputs_pass"] == PG_TRUE and diag["zero_if_external_events_complete"] == "t"
    ), diag
print("PASS deposit: terminal 0.00; archive classified separately", flush=True)

# The actual delivery statement and the updated broker snapshot are both imported by HTTP.
events = tdx_header(
    "tdx_trades_v1", "trade_date trade_time security_code biz qty price amount net_amount balance"
) + fixed(day.strftime("%Y%m%d"), "10:15:00", BARE, "转托管转入", 1, 0, 0, 0, 125)
assert upload(a, "trades", events)["events"] == 1
assert (
    upload(a, "positions", positions(125, 3), snapshot_as_of=dt.datetime.now(BJ).isoformat())[
        "snapshot_positions"
    ]
    == 1
)
v, gap = terminal(a)
assert Decimal(v) == 0 and not gap, ("transfer-in at previous close must be neutral", v, gap)
assert (Decimal(125) + 3 * Decimal(8)) - (Decimal(100) + 2 * Decimal(8)) - Decimal(25) - Decimal(
    8
) == 0
stamp2 = report(Basis(Decimal(116), Decimal(149), Decimal(25), Decimal(8)))
assert stamp2 > stamp
diag = diagnose(stamp2)
if diag:
    assert (
        diag["unsafe_event_count"] == "0"
        and diag["database_inputs_pass"] == PG_TRUE
        and diag["zero_if_external_events_complete"] == "t"
    ), diag
print("PASS security transfer: terminal 0.00; new archive classified separately", flush=True)


# Positive control: imported cash dividend is internal return, not an external transfer.
dividend = tdx_header(
    "tdx_trades_v1", "trade_date trade_time security_code biz qty price amount net_amount balance"
) + fixed(day.strftime("%Y%m%d"), "10:20:00", BARE, "红利入账", 0, 0, 0, 3, 128)
assert upload(a, "trades", dividend)["events"] == 1
assert (
    upload(a, "positions", positions(128, 3), snapshot_as_of=dt.datetime.now(BJ).isoformat())[
        "snapshot_positions"
    ]
    == 1
)
v, gap = terminal(a)
assert Decimal(v) == 3 and not gap, ("internal dividend remains P&L", v, gap)
assert (Decimal(128) + 3 * Decimal(8)) - (Decimal(100) + 2 * Decimal(8)) - Decimal(25) - Decimal(
    8
) == 3
stamp3 = report(Basis(Decimal(116), Decimal(152), Decimal(25), Decimal(8)))
assert stamp3 > stamp2
diag = diagnose(stamp3)
if diag:
    assert (
        diag["database_inputs_pass"] == PG_TRUE and diag["zero_if_external_events_complete"] == "f"
    ), diag
print(
    "PASS internal dividend positive control: terminal 3.00; new archive classified separately",
    flush=True,
)

# Withdraw cash and transfer securities back out through the same formal import APIs.
withdraw = cashfile().replace("银行转证券,25", "证券转银行,7")
assert (
    upload(a, "cash_movements", withdraw, coverage_from=str(day), coverage_to=str(day))[
        "cash_movements"
    ]
    == 1
)
transfer_out = events.replace("转托管转入", "转托管转出")
assert upload(a, "trades", transfer_out)["events"] == 1
assert (
    upload(a, "positions", positions(121, 2), snapshot_as_of=dt.datetime.now(BJ).isoformat())[
        "snapshot_positions"
    ]
    == 1
)
v, gap = terminal(a)
assert Decimal(v) == 3 and not gap
closed_basis = Basis(Decimal(116), Decimal(137), Decimal(18), Decimal(0))
stamp4 = report(closed_basis)
assert stamp4 > stamp3
diag = diagnose(stamp4)
if diag:
    assert (
        diag["database_inputs_pass"] == PG_TRUE and diag["zero_if_external_events_complete"] == "f"
    )
print("PASS withdrawal and transfer-out retain 3.00 internal return", flush=True)


def must_refuse(raw: str, basis: Basis | None) -> None:
    try:
        archive_reading(raw, False, basis)
    except ValueError:
        return
    raise AssertionError("accepted unsupported or incorrect reading")


assert archive_reading("3.00", False, basis_at(a, stamp4)).startswith("3.00")
assert archive_reading("0.00", False, basis_at(a, stamp)).startswith("0.00")
must_refuse("0.00", basis_at(a, stamp3))  # supported inputs establish a positive dividend
must_refuse("0.00", absent_cash)
must_refuse("0.00", absent_prior)
print(
    "PASS acceptance controls: supported numeric zero and gain; wrong and unsupported zero refused"
)
print("PASS 4 pinned readiness replays" if diag else "SKIP optional pinned readiness SQL")


# An explicitly covered empty cash journal is distinct from no evidence of coverage.
flat = account("合成丙")
for d in (prev, day):
    assert (
        upload(flat, "positions", positions(100, 2), snapshot_as_of=at(d, 17, 20).isoformat())[
            "snapshot_positions"
        ]
        == 1
    )
assert terminal(flat)[0] is None
assert (
    upload(flat, "cash_movements", cashfile(False), coverage_from=str(day), coverage_to=str(day))[
        "cash_movements"
    ]
    == 0
)
v, gap = terminal(flat)
assert Decimal(v) == 0 and not gap
print("PASS known flat fixture: explicit header-only coverage writes 0 movements; terminal 0.00")

with engine.connect() as db:
    stats = db.execute(
        text(
            "SELECT (SELECT count(*) FROM app.accounts), "
            "(SELECT count(*) FROM app.import_batches WHERE status='committed'), "
            "(SELECT count(*) FROM app.broker_position_snapshots), "
            "(SELECT count(*) FROM app.cash_movements), "
            "(SELECT count(*) FROM app.account_events), (SELECT count(*) FROM app.daily_reports)"
        )
    ).one()
assert tuple(stats) == (3, 15, 8, 3, 3, 4), tuple(stats)
print("PASS 3 accounts, 15 confirmed batches, 8 snapshots, 3 movements, 3 events, 4 reports")
