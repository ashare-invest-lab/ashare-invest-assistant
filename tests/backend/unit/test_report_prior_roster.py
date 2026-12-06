"""Offline exchange envelopes, isolated PostgreSQL, real worker and archived GET."""

import datetime as dt
import json
from uuid import UUID

import pytest
from app.aggregates.market_limits import close_limit_counts
from app.db.tables.market import (
    daily_bars,
    master_runs,
    master_snapshots,
    securities,
    security_listing_status_history,
    security_risk_flag_history,
)
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.master import roster_delivery, sources, sync
from app.reports import close_limits
from app.workers import daily, jobs
from sqlalchemy import delete, insert, select, text, update

from tests.backend.unit.test_exchange_roster_1650 import deliver, sh, sz
from tests.backend.unit.test_index_bars import db as index_db  # noqa: F401
from tests.backend.unit.test_report_close_limits import (
    CODE,
    COUNT,
    DOWN,
    OPENS,
    SETTINGS,
    UP,
    at,
    seed,
)
from tests.backend.unit.test_report_f50 import report

# Friday's lists can be received on Saturday, ahead of the Monday report.
DAY = next(day for day in reversed(OPENS) if day.weekday() == 0)
PRIOR = OPENS[OPENS.index(DAY) - 1]
SEEN = at(PRIOR + dt.timedelta(days=1), 7, 3)
RECORDED = at(PRIOR + dt.timedelta(days=1), 7, 9)
EXTRA = ("999992.SH", "999993.SH", "999994.SH")
NO_BAR = set(EXTRA[-2:])


def stage(conn, root, *, prior=PRIOR, both=False, bad_name=False, seen=None):
    seen = seen or SEEN
    parts, proof = sh(prior)
    payload = json.loads(parts[0].body)
    payload["result"][0].update(A_STOCK_CODE=CODE[:6], LIST_DATE="2026-01-05")
    if both:
        for code in EXTRA:
            payload["result"].append({**payload["result"][0], "A_STOCK_CODE": code[:6]})
        payload["pageHelp"]["total"] = len(payload["result"])
        totals = json.loads(proof[0].body)
        for row in totals["result"]:
            if row["PRODUCT_NAME"] in {"股票", "主板"}:
                row["SECURITY_NUM"] = len(payload["result"])
        proof[0] = sources.Part(proof[0].url, json.dumps(totals).encode())
    if bad_name:
        payload["result"][0]["SEC_NAME_CN"] = ["*ST虚构"]
    parts[0] = sources.Part(parts[0].url, json.dumps(payload).encode())
    inbox = deliver(root, "sse_list", prior, seen, parts, proof)
    fetch = roster_delivery.fetcher(root, prior, RECORDED)
    incoming = [fetch("sse_list")]
    if both:
        deliver(root, "szse_list", prior, seen, *sz(prior))
        incoming.append(fetch("szse_list"))
    run = sync.apply_run(
        conn, incoming, SETTINGS.business.securities.master, trigger="beat_1800",
        trade_date=prior, now=RECORDED, raw_root=root, rebuild_search_terms=False,
    )
    assert run.status == "ok"
    # Assign fictional registration times to the isolated fixtures.
    conn.execute(update(master_runs).values(finished_at=RECORDED))
    conn.execute(update(securities).values(updated_at=RECORDED))
    return inbox, run


def run_report(engine, owner, root, monkeypatch):
    monkeypatch.setattr(jobs, "_engine", lambda _: engine)
    monkeypatch.setattr(daily, "_phase_now", lambda: at(DAY, 18))
    settings = SETTINGS.model_copy(update={"master_snapshot_path": root})
    assert daily.report_task(settings, str(DAY), str(owner)) == 1
    return report(engine, owner, SETTINGS, DAY)


def test_worker_freezes_prior_roster_once_per_exchange(index_db, tmp_path, monkeypatch):  # noqa: F811
    engine, _ = index_db
    with engine.begin() as conn:
        owner, licence = seed(conn, day=DAY)
        conn.execute(delete(security_risk_flag_history))
        inbox, run = stage(conn, tmp_path, both=True)
        bar = dict(conn.execute(select(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == DAY,
        )).mappings().one())
        for code in (*EXTRA, "009991.SZ", "309991.SZ"):
            conn.execute(insert(watchlist_items).values(user_id=owner, security_code=code))
            if code not in NO_BAR:
                conn.execute(insert(daily_bars).values({**bar, "code": code}))
        stock = dict(conn.execute(select(securities).where(securities.c.code == CODE)).mappings().one())
        counts = close_limit_counts(conn, [stock], {CODE: bar}, DAY, at(DAY), licence=licence)
        assert counts.verified == 0

    reads = []
    original = roster_delivery.fetcher

    def counted(*args):
        fetch = original(*args)

        def receive(source):
            reads.append(source)
            return fetch(source)

        return receive

    monkeypatch.setattr(roster_delivery, "fetcher", counted)
    body = run_report(engine, owner, tmp_path, monkeypatch)
    down = [item["value"] for item in body["evidence"] if item["key"] == DOWN]
    assert down.count("False") == 4 and down.count(None) == 2
    assert sorted(reads) == ["sse_list", "szse_list"]
    with engine.connect() as conn:
        assert len(body["stocks"]) == 6
        for stock in body["stocks"]:
            code = stock["security_code"]
            snap = conn.scalar(select(data_snapshots.c["items"]).where(
                data_snapshots.c.id == UUID(stock["analysis_snapshot_id"]),
            ))
            proof = snap["basis"]["sentiment"]
            if code in NO_BAR:
                assert proof[UP] == proof[DOWN] == {"trade_date": str(DAY)}
                continue
            assert proof[UP]["is_up"] is (code != "309991.SZ")
            assert proof[DOWN]["is_down"] is False
            source = "sse_list" if code.endswith(".SH") else "szse_list"
            prior = proof[UP]["prior_roster"]
            assert prior == proof[DOWN]["prior_roster"] == proof[COUNT]["window"][0]["prior_roster"]
            assert prior["source"] == source and prior["trade_date"] == str(PRIOR)
            assert prior["snapshot_id"] == run.snaps[source].snapshot_id
            assert prior["receipt_sha256"] == run.snaps[source].receipt_sha256
            assert prior["sha256"] == run.snaps[source].sha256
            assert dt.datetime.fromisoformat(prior["observed_at"]) == SEEN
            assert dt.datetime.fromisoformat(prior["finished_at"]) == RECORDED
            assert all("prior_roster" not in entry for entry in proof[COUNT]["window"][1:])
    assert [item["value"] for item in body["evidence"] if item["key"] == COUNT] == [None] * 6
    inbox.write_bytes(b"invalidated after publication")
    assert report(engine, owner, SETTINGS, DAY) == body
    assert len(reads) == 2


def test_initial_null_cannot_override_conflicts_or_late_material(index_db, tmp_path):  # noqa: F811
    engine, _ = index_db
    with engine.begin() as conn:
        _, licence = seed(conn, day=DAY)
        conn.execute(delete(security_risk_flag_history))
        inbox, run = stage(conn, tmp_path)
        sid = run.snaps["sse_list"].snapshot_id
        period = dict(code=CODE, valid_from=DAY, snapshot_id=sid, risk_flag="st")
        snap = update(master_snapshots).where(master_snapshots.c.id == sid)
        current = daily_bars.c.trade_date == DAY

        def read():
            return close_limits.read(
                conn, [CODE], licence, DAY, at(DAY, 17, 30), roster_root=tmp_path,
            )[CODE][UP]

        assert read().value is True
        for mutation in (
            insert(security_risk_flag_history).values(**period, recorded_at=at(DAY, 18)),
            insert(security_risk_flag_history).values(
                **{**period, "snapshot_id": None}, recorded_at=SEEN,
            ),
            update(security_listing_status_history).values(reason="mairui_list"),
            update(security_listing_status_history).values(valid_from=DAY),
            update(securities).values(name="ST虚构"),
            update(securities).values(board="star"),
            update(securities).values(master_as_of=SEEN + dt.timedelta(seconds=1)),
            update(securities).values(updated_at=at(DAY, 18)),
            update(securities).values(risk_flag="st"),
            update(securities).values(list_date=PRIOR),
            update(master_runs).values(finished_at=at(DAY, 18)),
            update(master_runs).values(started_at=SEEN - dt.timedelta(minutes=1)),
            update(master_runs).values(snapshot_ids=[]),
            snap.values(row_count=100),
            snap.values(parse_status="rejected", reject_reason="empty"),
            snap.values(raw_path="unexpected"),
            update(daily_bars).where(current).values(fetched_at=at(DAY, 17, 31)),
            update(daily_bars).where(current).values(pre_close=None),
        ):
            savepoint = conn.begin_nested()
            conn.execute(mutation)
            result = read()
            assert result.value is None, (mutation, result)
            savepoint.rollback()
        # A visible risk transition uses the normal period, never the previous list.
        savepoint = conn.begin_nested()
        conn.execute(insert(security_risk_flag_history).values(**period, recorded_at=at(DAY, 9)))
        assert read().basis["risk_snapshot"] == sid and "prior_roster" not in read().basis
        savepoint.rollback()
        path = tmp_path / conn.scalar(select(master_snapshots.c.raw_path).where(
            master_snapshots.c.id == sid,
        ))
        raw = path.read_bytes()
        path.write_bytes(raw + b"x")
        assert read().value is None
        path.write_bytes(raw)
        envelope = inbox.read_bytes()
        inbox.write_bytes(envelope + b" ")
        assert read().value is None
        inbox.write_bytes(b"broken")
        assert read().value is None
        inbox.unlink()
        assert read().value is None


@pytest.mark.parametrize("previous", [True, False])
def test_no_old_success_fallback_or_implicit_rule(index_db, tmp_path, previous):  # noqa: F811
    engine, _ = index_db
    with engine.begin() as conn:
        _, licence = seed(conn, day=DAY, rule_source=None)
        conn.execute(delete(security_risk_flag_history))
        stage(conn, tmp_path, prior=PRIOR if previous else PRIOR - dt.timedelta(days=1))
        result = close_limits.read(
            conn, [CODE], licence, DAY, at(DAY), roster_root=tmp_path,
        )[CODE][UP]
        assert result.value is None
        assert "未登记适用于该交易日的限价规则版本" in result.message
        assert ("风险警示" in result.message) is not previous
        assert ("prior_roster" in result.basis) is previous


@pytest.mark.parametrize("case", ["inverted", "infinite", "url", "newer_invalid", "bad_name"])
def test_bad_receipt_is_local_to_the_affected_evidence(
    index_db, tmp_path, monkeypatch, case,  # noqa: F811
):
    engine, _ = index_db
    with engine.begin() as conn:
        owner, _ = seed(conn, day=DAY)
        conn.execute(delete(security_risk_flag_history))
        _, run = stage(conn, tmp_path, both=True, bad_name=case == "bad_name")
        sid = run.snaps["sse_list"].snapshot_id
        snap = update(master_snapshots).where(master_snapshots.c.id == sid)
        if case == "inverted":
            conn.execute(update(master_runs).values(started_at=at(DAY, 18)))
        elif case == "infinite":
            conn.execute(snap.values(fetched_at=text("'-infinity'::timestamptz")))
        elif case == "url":
            conn.execute(snap.values(url=sources.SOURCES["szse_list"].url))
        elif case == "newer_invalid":
            conn.execute(insert(master_runs).values(
                trigger="beat_0730", started_at=RECORDED, status="ok",
                finished_at=RECORDED + dt.timedelta(minutes=1),
                stats=run.stats, snapshot_ids=[],
            ))
        elif case == "bad_name":
            bar = dict(conn.execute(select(daily_bars).where(
                daily_bars.c.code == CODE, daily_bars.c.trade_date == DAY,
            )).mappings().one())
            conn.execute(insert(watchlist_items).values(user_id=owner, security_code=EXTRA[0]))
            conn.execute(insert(daily_bars).values({**bar, "code": EXTRA[0]}))

    body = run_report(engine, owner, tmp_path, monkeypatch)
    by_code = {item["id"].split(":")[0]: item["value"]
               for item in body["evidence"] if item["key"] == UP}
    assert by_code[CODE] is None
    if case == "bad_name":
        assert by_code[EXTRA[0]] == "True"


def test_new_delivery_can_reuse_earlier_identical_raw(index_db, tmp_path):  # noqa: F811
    engine, _ = index_db
    with engine.begin() as conn:
        _, licence = seed(conn, day=DAY)
        conn.execute(delete(security_risk_flag_history))
        earlier = PRIOR - dt.timedelta(days=1)
        _, first = stage(conn, tmp_path, prior=earlier, seen=at(earlier, 18))
        _, fresh = stage(conn, tmp_path)
        assert first.snaps["sse_list"].snapshot_id == fresh.snaps["sse_list"].snapshot_id
        result = close_limits.read(
            conn, [CODE], licence, DAY, at(DAY), roster_root=tmp_path,
        )[CODE][UP]
        assert result.value is True
        proof = result.basis["prior_roster"]
        assert proof["run_id"] == fresh.run_id
        assert dt.datetime.fromisoformat(proof["observed_at"]) == SEEN
        assert dt.datetime.fromisoformat(proof["started_at"]) == RECORDED
