"""Synthetic owner, title receipts and wall-clock boundaries. No upstream."""

import base64
import datetime as dt
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from app.api.v1 import security_announcements as api
from app.config import Settings
from app.db.tables.market import raw_payloads, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.ingest import announcement_raw as src
from app.ingest import daily_lists, egress
from app.ingest.core import IngestCore
from app.marketdata import f23_lexicon_v3 as rules
from app.marketdata import owned_announcements as owned
from app.reports import dimensions
from sqlalchemy import delete, insert, select, update

from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    pg_engine as pg_engine,  # noqa: PLC0414 - pytest fixture
)
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    seed_owner,
)

DAY = dt.date(2026, 12, 7)
FRI = DAY - dt.timedelta(days=3)
CODE = "999991.SH"
RISK = "关于收到立案告知书的公告"
SAFE = "关于召开股东大会的公告"
FIELD = "f.ann_risk_count_10d"


def at(day, h=18, m=5):
    return dt.datetime.combine(day, dt.time(h, m), src.BEIJING)


def test_frozen_reference(repo_root, tmp_path):
    # 会让它失败的错误实现：运行时回读 docs 或改用旧匹配器。
    root = repo_root / "docs/strategies/T-R62"
    for ext, name, sha in [
        (
            "yaml",
            "f23_lexicon_v3.yaml",
            "8a545da8eef56a30804a998f238d6a18c54469d3544840773d251d15922da05a",
        ),
        (
            "py",
            "match_f23_v3.py",
            "46a5a9be0e3fa86265a616b01346b5791c81c5b687259e779f365fa20918d06c",
        ),
    ]:
        raw = Path(rules.__file__).with_suffix("." + ext).read_bytes()
        assert raw == (root / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == sha
        (tmp_path / ("f23_lexicon_v3." + ext)).write_bytes(raw)
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import f23_lexicon_v3 as f; assert f.match('关于收到立案告知书的公告')[0]",
        ],
        cwd=tmp_path,
        check=True,
        env={"PYTHONPATH": str(tmp_path)},
    )
    cases = yaml.safe_load((root / "f23_v3_cases.yaml").read_text())["cases"]
    assert len(cases) == 34
    for case in cases:
        hit, cats, flags = rules.match_detail(case["title"])
        assert hit == case["policy_hit"]
        assert set(case.get("categories") or []) <= set(cats)
        if case.get("expect_flag"):
            assert flags.get("controller_equity") == case["expect_flag"]
    assert not rules.match("控股股东承诺不减持及实际控制人通过大宗交易减持")[0]
    assert rules.match(RISK)[0] and not rules.match(SAFE)[0]
    # The worker imports daily_lists before the API router has been initialized.
    subprocess.run(
        [sys.executable, "-c", "import app.ingest.benchmark_close"],
        cwd=repo_root / "src/backend",
        check=True,
    )
    worker = (repo_root / "src/backend/app/workers/ingest.py").read_text()
    assert "tick as tick_announcements" in worker and "tick_announcements(" in worker
    compose = (repo_root / "deploy/compose/docker-compose.yml").read_text()
    assert (
        "aia_receipts:/run/aia/receipts:ro" in compose
        and "ingest_state:/run/aia/state" in compose
    )
    assert str(src.AUTHORIZATION) == "/run/aia/receipts/mairui-stock-announcements.json"
    assert str(src.HALT) == "/run/aia/state/halt/mairui-announcements.HALTED"


def prepare(c):
    pair = seed_owner(c)
    c.execute(
        insert(securities).values(
            code=CODE,
            exchange="SH",
            type="stock",
            name="合成",
            listing_status="listed",
            master_as_of=at(FRI),
        )
    )
    days = [DAY + dt.timedelta(days=i) for i in range(-45, 3)]
    c.execute(
        insert(trading_calendar),
        [{"date": d, "is_open": d.weekday() < 5} for d in days],
    )
    return pair


def item(title=SAFE, t=FRI, link=None):
    return {
        "zq": CODE[:6],
        "zt": title,
        "t": t.isoformat(),
        "nr": link,
        "zy": "不可外露",
        "lx": 1,
        "gs": "PDF",
    }


def save(c, pair, rows, stamp=None):
    stamp = stamp or at(FRI)
    owner, licence = pair
    day = stamp.date()
    slot = stamp.strftime("%H:%M")
    req = src.identity(owner, licence, CODE, FRI if slot == "08:15" else day, slot, day)
    attempt = uuid4()
    c.execute(
        insert(ingest_request_log).values(
            id=attempt,
            requested_at=stamp,
            requester=src.KIND,
            priority="P2",
            dataset=src.DATASET,
            endpoint_key=src.KEY,
            licence_id=licence,
            symbols_count=1,
            dedup_key=src.digest(req),
            status="done",
            http_status=200,
            finished_at=stamp,
        )
    )
    raw = json.dumps(rows).encode()
    c.execute(
        insert(raw_payloads).values(
            endpoint=src.ENDPOINT,
            request_id=attempt,
            fetched_at=stamp,
            params_hash=src.digest(req),
            status="ok",
            body_hash=hashlib.sha256(raw).hexdigest(),
            body={
                "request": req,
                "request_id": str(attempt),
                "scope_id": str(uuid4()),
                "content_base64": base64.b64encode(raw).decode(),
            },
        )
    )
    return attempt


def test_receipt_and_projection(pg_engine, monkeypatch):
    # 会让它失败的错误实现：只信成功状态，不核参数、原包、属主、证照和结束时点。
    with pg_engine.begin() as c:
        pair = prepare(c)
        owner, licence = pair
        foreign = seed_owner(c)
        rows = [
            item(RISK, link="https://example.invalid/file"),
            item(RISK, link="https://example.invalid/file"),
        ]
        attempt = save(c, pair, rows)

        def read():
            return owned.packets(c, owner, CODE, at(DAY), at(DAY))

        assert len(read()) == 1
        assert not owned.packets(c, uuid4(), CODE, at(DAY), at(DAY))
        sp = c.begin_nested()
        c.execute(
            update(raw_payloads).values(
                body={
                    "request": src.identity(owner, licence, CODE, FRI, "20:30", FRI),
                    "request_id": str(attempt),
                }
            )
        )
        assert not read()
        sp.rollback()
        assert not owned.packets(c, foreign[0], CODE, at(DAY), at(DAY))
        assert not owned.packets(
            c, owner, CODE, at(DAY), at(FRI) - dt.timedelta(microseconds=1)
        )
        for table, bad in [
            (raw_payloads, {"params_hash": "wrong"}),
            (raw_payloads, {"body_hash": "wrong"}),
            (raw_payloads, {"request_id": uuid4()}),
            (ingest_request_log, {"licence_id": foreign[1]}),
            (ingest_request_log, {"status": "failed"}),
            (ingest_request_log, {"http_status": 201}),
            (ingest_request_log, {"endpoint_key": "wrong"}),
            (ingest_request_log, {"dataset": "wrong"}),
            (ingest_request_log, {"dedup_key": "wrong"}),
            (ingest_request_log, {"finished_at": at(DAY, 19)}),
            (raw_payloads, {"fetched_at": at(FRI, 17)}),
        ]:
            sp = c.begin_nested()
            c.execute(update(table).values(**bad))
            assert not read()
            sp.rollback()
        for data in [
            [item() | {"zq": "999995"}],
            [item() | {"zt": ""}],
            [item() | {"t": "bad"}],
            {},
        ]:
            sp = c.begin_nested()
            c.execute(delete(raw_payloads).where(raw_payloads.c.request_id == attempt))
            save(c, pair, data)
            assert not read()
            sp.rollback()
    reader = api.get_announcements_reader(pg_engine)
    query = api.AnnouncementsQuery(None, None, (), 10, None)
    response = reader.read(owner, CODE, query)
    assert len(response["items"]) == 1 and "不可外露" not in str(response)
    assert response["items"][0]["category"] == "periodic_report"
    api.AnnouncementsResponse.model_validate(response)
    assert not reader.read(foreign[0], CODE, query)["items"]
    monkeypatch.setattr(
        api, "empty_dataset", lambda *_: {"gaps": [{"reason": "not_applicable"}]}
    )
    assert reader.read(owner, CODE, query)["gaps"][0]["reason"] == "not_applicable"


@pytest.mark.parametrize("title,expected", [(RISK, 1), (SAFE, 0)])
def test_frozen_observation(pg_engine, monkeypatch, title, expected):
    # 会让它失败的错误实现：残窗有命中即返正值，或缺新鲜收据仍补零。
    with pg_engine.begin() as c:
        pair = prepare(c)
        owner = pair[0]
        observe = owned.observation

        def result(when=None):
            when = when or at(DAY)
            return observe(c, owner, CODE, DAY, when)

        assert result(at(DAY, 9, 29))["count"] is None
        assert result()["gap"] == "announcement_fresh_receipt_missing"
        rows = [item(title)]
        sp = c.begin_nested()
        save(c, pair, rows)
        assert result()["gap"] == "announcement_window_incomplete"
        sp.rollback()
        anchor = item(SAFE, DAY - dt.timedelta(days=18))
        sp = c.begin_nested()
        save(c, pair, [anchor] + rows * (src.LIMIT - 1))
        assert result()["gap"] == "announcement_page_truncated"
        sp.rollback()
        old = FRI - dt.timedelta(days=1)
        save(c, pair, [anchor, item(title, old)], at(old))
        assert result()["gap"] == "announcement_fresh_receipt_missing"
        link = "https://example.invalid/a"
        save(
            c, pair, [item(title, old), item(title, FRI, link), item(title, FRI, link)]
        )
        assert result()["count"] == expected * 2
        assert result()["fresh_from"] == at(FRI, 17, 45).isoformat()
        # Friday and Monday receipts are distinct, but a linked revision is one entity.
        save(
            c,
            pair,
            [
                item(title, at(DAY, 8), link),
                item(title, at(DAY, 8), "https://example.invalid/b"),
                item(RISK, DAY),
                item(RISK, at(DAY, 9, 30)),
                item(RISK, at(DAY, 17)),
            ],
            at(DAY, 8, 15),
        )
        assert result()["count"] == expected * 2
        frozen = result()
        save(c, pair, [item(RISK, DAY)], at(DAY))
        assert result() == frozen
        extra = {}
        _, groups, evidence, _ = dimensions.build_with_suspension(
            c, owner, None, CODE, DAY, at(DAY), announcements=extra
        )
        assert extra[CODE] == frozen
        assert next(e for e in evidence if e["key"] == FIELD)["value"] == str(
            expected * 2
        )
        assert (
            next(g for g in groups if g["dimension"] == "news")["feature_refs"][0][
                "status"
            ]
            != "verified_live"
        )

        def broken(*args):
            raise ValueError("synthetic")

        monkeypatch.setattr(owned, "observation", broken)
        _, partial, _ = dimensions.build(c, owner, None, CODE, DAY, at(DAY))
        assert len(partial) == 6
        assert [g for g in partial if g["dimension"] != "news"] == [
            g for g in groups if g["dimension"] != "news"
        ]
        c.execute(
            delete(trading_calendar).where(
                trading_calendar.c.date == DAY - dt.timedelta(days=1)
            )
        )
        assert result()["gap"] == "announcement_calendar_incomplete"
        c.execute(delete(trading_calendar).where(trading_calendar.c.date == DAY))
        assert result()["gap"] == "announcement_calendar_incomplete"


def test_title_boundaries():
    # 会让它失败的错误实现：日期按当天零点生效，或无时区时间静默接纳。
    trading = [str(FRI), str(DAY), str(DAY + dt.timedelta(days=1))]
    assert rules.available_from(FRI, at(FRI), trading) == at(DAY, 9, 30)
    assert rules.available_from(at(DAY, 9, 29), at(FRI), trading) == at(DAY, 9, 30)
    for t in (DAY, at(DAY, 9, 30), at(DAY)):
        assert rules.available_from(t, at(FRI), trading) == at(
            DAY + dt.timedelta(days=1), 9, 30
        )
    for bad in ("bad", str(DAY) + "T09:29:00"):
        with pytest.raises(ValueError):
            src.published(bad)
    with pytest.raises(ValueError, match="announcement_range"):
        src.decode(json.dumps([item(t=DAY)]).encode(), CODE, FRI)


def test_slots_real_egress(pg_engine, tmp_path, monkeypatch):
    # 会让它失败的错误实现：把预约当作已发包，忽略预约后暂停或重放重复发包。
    with pg_engine.begin() as c:
        owner, licence = prepare(c)
    cfg = Settings(_env_file=None, redis_url=None)
    monkeypatch.setattr(egress, "get_settings", lambda: cfg)
    auth = tmp_path / "grant"
    monkeypatch.setattr(src, "AUTHORIZATION", auth)
    monkeypatch.setattr(src, "HALT", tmp_path / "domain")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "shared")
    monkeypatch.setattr(
        src.daily_bars, "_receipt_permission_ok", lambda p: p == auth and p.exists()
    )
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fixture-credential")
    now = at(FRI)
    calls = []
    mode = "pause"
    paused = False

    def check():
        if paused:
            raise egress.EgressDenied("shared_pause")

    def fake(
        path,
        secret,
        query,
        *,
        decimal,
        at_wire,
        on_response,
        on_raw_response,
        before_connect,
    ):
        before_connect()
        at_wire()
        calls.append(now)
        if mode == "lost":
            raise OSError
        data = [item()] if mode == "ok" else [item() | {"zt": ""}]
        on_raw_response(json.dumps(data).encode())
        return 200, data

    monkeypatch.setattr(egress, "_https_get", fake)
    monkeypatch.setitem(egress.mairui_get.__kwdefaults__, "transport", fake)
    monkeypatch.setattr(egress, "check_operator_pause", check)
    real_get = egress.mairui_get

    def intercept(**kw):
        def reserve():
            nonlocal paused
            original()
            paused = mode == "pause"
            if mode == "revoke":
                auth.write_text(json.dumps(grant | {"receipt_id": str(uuid4())}))

        original = kw["before_send"]
        kw["before_send"] = reserve
        return real_get(**kw)

    monkeypatch.setattr(egress, "mairui_get", intercept)

    def run():
        core = IngestCore(cfg=cfg.business.ingest.licences, engine=pg_engine)
        return src.tick(pg_engine, core, clock=lambda: now)

    assert run() == 0
    grant = {
        "kind": src.KIND,
        "user_id": str(owner),
        "licence_id": str(licence),
        "receipt_id": str(uuid4()),
        "start": str(FRI),
        "end": str(DAY),
        "max_calls": 3,
        "codes": [CODE],
        "not_before": at(FRI, 15).isoformat(),
        "expires_at": at(DAY, 23).isoformat(),
    }
    auth.write_text(json.dumps(grant))
    for now in [
        at(FRI, 17, 10),
        at(FRI, 17, 44),
        at(FRI, 17, 45),
        at(FRI + dt.timedelta(days=1)),
    ]:
        assert run() == 0
    now = at(FRI)
    src.HALT.symlink_to(tmp_path / "absent")
    assert run() == 0
    src.HALT.unlink()
    daily_lists.HALT.touch()
    assert run() == 0
    daily_lists.HALT.unlink()
    paused = True
    assert run() == 0 and len(calls) == 0
    paused = False
    assert run() == 0 and len(calls) == 0
    with pg_engine.connect() as c:
        assert list(c.scalars(select(ingest_request_log.c.status))) == ["dropped"]
        from app.db.tables.licences import mairui_egress_limits

        shared = mairui_egress_limits.c
        assert not c.scalar(
            select(shared.http_attempts).where(shared.scope == "provider")
        )
    paused = False
    mode = "revoke"
    assert run() == 0 and len(calls) == 0
    auth.write_text(json.dumps(grant))
    with pg_engine.connect() as c:
        assert list(c.scalars(select(ingest_request_log.c.status))) == ["dropped"] * 2
        assert not c.scalar(
            select(shared.http_attempts).where(shared.scope == "provider")
        )
    mode = "bad"
    assert run() == 0 and run() == 0 and len(calls) == 1
    now = at(FRI, 20, 30)
    assert run() == 0 and run() == 0 and len(calls) == 2
    with pg_engine.connect() as c:
        request = src.identity(owner, licence, CODE, FRI, "20:30", FRI)
        assert not src._eligible(c, src.scope(), request, now)
    now = at(DAY, 8, 15)
    mode = "ok"
    assert run() == 1 and run() == 0 and len(calls) == 3
    with pg_engine.connect() as c:
        assert len(owned.packets(c, owner, CODE, now, now)) == 1
    now = at(DAY)
    assert run() == 0 and len(calls) == 3
    grant["receipt_id"] = str(uuid4())
    auth.write_text(json.dumps(grant))
    mode = "lost"
    with pytest.raises(daily_lists.DailyHaltError):
        run()
    assert src.HALT.stat().st_mode & 0o777 == 0o600
    assert run() == 0 and len(calls) == 4


def test_archive_replay(pg_engine):
    # 会让它失败的错误实现：晚间补采回流、摘要扩展污染旧归档正文。
    from app.db.tables.realtime import daily_reports
    from app.db.tables.research import watchlist_items
    from app.reports import service
    from app.reports.models import ArchivedReport

    with pg_engine.begin() as c:
        pair = prepare(c)
        owner = pair[0]
        c.execute(insert(watchlist_items).values(user_id=owner, security_code=CODE))
        save(c, pair, [item(SAFE, DAY - dt.timedelta(days=20)), item(RISK)])

        def build():
            identifier = service.build(c, owner, DAY, at(DAY))
            return c.execute(
                select(daily_reports).where(daily_reports.c.id == identifier)
            ).one()

        original = build()
        assert original.summary["announcements"][CODE]["count"] == 1
        assert "announcements" not in original.body
        ArchivedReport.model_validate_json(json.dumps(original.body))
        save(c, pair, [item(RISK, DAY)], at(DAY))
        assert build().id == original.id
        old = c.execute(
            insert(daily_reports)
            .values(
                user_id=owner,
                trade_date=DAY,
                revision=original.revision + 1,
                body=original.body,
                summary={},
                status="partial",
            )
            .returning(daily_reports.c.id)
        ).scalar_one()
        previous = c.execute(
            select(daily_reports).where(daily_reports.c.id == old)
        ).one()
        assert "announcements" not in previous.summary
        assert ArchivedReport.model_validate_json(json.dumps(previous.body)).stocks
        assert build().body == original.body
