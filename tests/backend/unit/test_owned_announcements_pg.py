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


def save(c, pair, rows, stamp=None, *, target=None):
    stamp = stamp or at(FRI)
    owner, licence = pair
    day = stamp.date()
    slot = stamp.strftime("%H:%M")
    req = src.identity(owner, licence, CODE, target or (FRI if slot == "08:15" else day), slot, day)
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


def history(c, pair, *, omit=()):
    # Ten effective opens ending on Monday need the preceding ten close slots.
    for n in range(14, 3, -1):
        d = DAY - dt.timedelta(days=n)
        if d.weekday() < 5 and d not in omit:
            save(c, pair, [], at(d))


def test_announcement_empty_evidence_and_filters(pg_engine):
    # 会让它失败的错误实现：用他人空包证明本人采集过，或将无回执、成功空包、筛选无匹配混为一谈。
    with pg_engine.begin() as c:
        pair = prepare(c)
        foreign = seed_owner(c)
        save(c, foreign, [])
    reader = api.get_announcements_reader(pg_engine)
    settings = Settings(_env_file=None, redis_url=None)

    def page(categories=()):
        query = api.AnnouncementsQuery(None, None, categories, 10, None)
        body = reader.read(pair[0], CODE, query)
        result = api.window(body, query, pair[0], CODE, settings)
        api.AnnouncementsResponse.model_validate(result)
        return result

    def check_empty(result, message):
        assert result["items"] == [] and result["next_cursor"] is None
        assert result["data_status"] == "unavailable" and result["data_as_of"] is None
        assert result["sources"] == []
        assert result["gaps"] == [{"key": "announcements", "reason": "no_source", "message": message}]

    missing = "尚无可核验的公告采集记录，无法判断是否有公告。"
    check_empty(page(), missing)
    with pg_engine.begin() as c:
        attempt = save(c, pair, [])
        c.execute(
            update(raw_payloads).where(raw_payloads.c.request_id == attempt).values(body_hash="bad")
        )
    check_empty(page(), missing)
    with pg_engine.begin() as c:
        save(c, pair, [], at(DAY))
    check_empty(page(), "已核验的采集结果未返回公告标题，不能据此判断是否有其他公告。")
    with pg_engine.begin() as c:
        save(c, pair, [item()], at(DAY + dt.timedelta(days=1)))
    check_empty(page(("other",)), "已采集的公告中没有符合本次查询条件的记录。")
    result = page()
    assert [row["title"] for row in result["items"]] == [SAFE]
    assert result["data_status"] == "fresh" and result["gaps"] == []
    assert result["sources"] and result["data_as_of"] is not None

    # 会让它失败的错误实现：筛选无匹配时覆盖原有的历史截断提示。
    cap = {"key": "announcements", "reason": "no_source", "message": "公告单页触顶，历史覆盖未核实"}
    partial = result | {"data_status": "partial", "gaps": [cap]}
    query = api.AnnouncementsQuery(None, None, ("other",), 10, None)
    filtered = api.window(partial, query, pair[0], CODE, settings)
    assert filtered["items"] == [] and cap in filtered["gaps"]
    assert partial["gaps"] == [cap] and partial["items"]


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
            [item() | {"t": "9999-12-31T23:59:59-12:00"}],
            [item() | {"zt": "\ud800"}],
            [item() | {"lx": {}}],
            [item() | {"jb": False}],
            [item() | {"nr": []}],
            [item() | {"gs": 1}],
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
        history(c, pair, omit=(old,))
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
        data = {
            "bad": [item() | {"t": "9999-12-31T23:59:59-12:00"}],
            "surrogate": [item() | {"zt": "\ud800"}],
            "ok": [item()],
        }[mode]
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
    for now in (at(FRI, 20, 30), at(DAY, 8, 15)):
        assert run() == 0 and not calls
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
    for now in (at(FRI, 20, 30), at(DAY, 8, 15)):
        assert run() == 0 and not calls
    now = at(FRI)
    mode = "bad"
    assert run() == 0 and run() == 0 and len(calls) == 1
    mode = "surrogate"
    now = at(FRI, 20, 30)
    assert run() == 0 and run() == 0 and len(calls) == 2
    with pg_engine.connect() as c:
        assert list(c.scalars(select(ingest_request_log.c.status).where(
            ingest_request_log.c.status != "dropped"
        ))) == ["failed", "failed"]
        assert not src.HALT.exists()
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
    with pg_engine.connect() as c:
        assert c.scalar(select(ingest_request_log.c.status).where(
            ingest_request_log.c.requested_at == now
        )) == "failed"
        assert c.scalar(select(raw_payloads.c.status).where(
            raw_payloads.c.fetched_at == now
        )) == "uncertain"
        assert not c.scalar(select(ingest_request_log.c.id).where(
            ingest_request_log.c.status == "queued"
        ))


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
        history(c, pair)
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


@pytest.mark.parametrize("title", [SAFE, RISK])
def test_effective_left_edge_and_holes(pg_engine, title):
    # 会让它失败的错误实现：把远期空包或一条旧标题当作整窗首见证据。
    with pg_engine.begin() as c:
        pair = prepare(c)

        def result():
            return owned.observation(c, pair[0], CODE, DAY, at(DAY))

        left = DAY - dt.timedelta(days=14)
        middle = DAY - dt.timedelta(days=7)
        save(c, pair, [], at(DAY - dt.timedelta(days=42)))
        save(c, pair, [item(title), item(SAFE, left)])
        assert result()["count"] is None
        assert result()["missing_open"] == str(left + dt.timedelta(days=1))
        history(c, pair, omit=(left, middle))
        with c.begin_nested() as sp:
            save(c, pair, [item(SAFE, left)] * src.LIMIT, at(left))
            save(c, pair, [], at(middle))
            assert result()["gap"] == "announcement_page_truncated"
            assert result()["count"] is None
            sp.rollback()
        save(c, pair, [], at(left))
        assert result()["missing_open"] == str(middle + dt.timedelta(days=1))
        assert result()["count"] is None
        morning = middle + dt.timedelta(days=1)
        save(c, pair, [], at(morning, 8, 15), target=middle)
        assert result()["count"] == int(title == RISK)


def test_replay_recomputes_slot_and_calendar(pg_engine):
    # 会让它失败的错误实现：从包内 day 反求摘要，错绑目标与周末包都能通过。
    with pg_engine.begin() as c:
        pair = prepare(c)

        def read():
            return owned.packets(c, pair[0], CODE, at(DAY), at(DAY))

        save(c, pair, [item()], at(FRI + dt.timedelta(days=1)))
        save(c, pair, [item()], at(DAY, 8, 15), target=DAY)
        save(c, pair, [item()], at(FRI, 18, 6))
        assert not read()
        save(c, pair, [item()], at(DAY, 8, 15))
        assert [p.target for p in read()] == [FRI]
        c.execute(delete(trading_calendar).where(
            trading_calendar.c.date == DAY - dt.timedelta(days=1)
        ))
        assert not read()


def test_retry_needs_confirmed_prior_failure(pg_engine):
    # 会让它失败的错误实现：无前序、未知、逆序或异证失败均授权补采。
    with pg_engine.begin() as c:
        pair = prepare(c)
        grant = src.Scope(*pair, uuid4(), FRI, DAY, at(FRI, 15), at(DAY, 23), (CODE,), 9)

        def eligible(target, when):
            req = src.identity(*pair, CODE, target, when.strftime("%H:%M"), when.date())
            return src._eligible(c, grant, req, when)

        evening, morning = at(FRI, 20, 30), at(DAY, 8, 15)
        assert eligible(FRI, at(FRI))
        assert not eligible(FRI, evening) and not eligible(FRI, morning)
        q = ingest_request_log
        r = raw_payloads

        def fail(attempt):
            c.execute(update(q).where(q.c.id == attempt).values(status="failed"))
            c.execute(update(r).where(r.c.request_id == attempt).values(status="failed"))

        fail(save(c, seed_owner(c), []))
        assert not eligible(FRI, evening)
        with c.begin_nested() as sp:
            fail(save(c, pair, [], morning))
            assert not eligible(FRI, evening) and not eligible(FRI, at(FRI))
            sp.rollback()
        with c.begin_nested() as sp:
            fail(save(c, pair, [], at(FRI, 18, 6)))
            assert not eligible(FRI, evening)
            sp.rollback()
        first = save(c, pair, [])
        assert not eligible(FRI, evening) and not eligible(FRI, morning)
        for state in ("dropped", "queued"):
            c.execute(update(q).where(q.c.id == first).values(status=state))
            assert not eligible(FRI, evening) and not eligible(FRI, morning)
        fail(first)
        c.execute(update(r).where(r.c.request_id == first).values(status="uncertain"))
        assert not eligible(FRI, evening)
        fail(first)
        assert eligible(FRI, evening) and eligible(FRI, morning)
        with c.begin_nested() as sp:
            c.execute(update(q).where(q.c.id == first).values(dedup_key="not-the-request"))
            assert not eligible(FRI, evening)
            sp.rollback()
        fail(save(c, pair, [], evening))
        assert eligible(FRI, morning)
        fail(save(c, pair, [], morning))
        assert eligible(DAY, at(DAY))
        fail(save(c, pair, [], at(DAY)))
        assert not eligible(DAY, at(DAY, 20, 30))


def test_worker_keeps_next_tick_on_announcement_failure(monkeypatch, caplog):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.ingest import runtime, sector_close
    from app.workers import ingest

    client = Mock()
    client.exists.return_value = False
    monkeypatch.setattr(ingest.redis.Redis, "from_url", Mock(return_value=client))
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: SimpleNamespace(engine=object()))
    monkeypatch.setattr(runtime, "tick_ingest_core", Mock())
    monkeypatch.setattr(ingest, "tick_realtime_quotes", Mock())
    monkeypatch.setattr(daily_lists, "tick", Mock())
    for path in ("verify_licence.tick", "bj_market_close.advance", "benchmark_close.tick",
                 "personal_minute_close.tick"):
        monkeypatch.setattr(f"app.ingest.{path}", Mock())
    monkeypatch.setattr(src, "tick", Mock(side_effect=ValueError("synthetic")))
    after = Mock()
    monkeypatch.setattr(sector_close, "tick", after)
    ingest.write_heartbeat(Settings(_env_file=None, redis_url="redis://localhost", daily_bars_source="off"))
    assert "announcement tick failed: ValueError" in caplog.text
    after.assert_called_once()
    client.close.assert_called_once()


def test_wire_without_verdict_and_received_error(pg_engine, monkeypatch, tmp_path):
    # 会让它失败的错误实现：已发结果未知仍退额，收到坏包后异常退出留下 queued。
    from types import SimpleNamespace

    with pg_engine.begin() as c:
        pair = prepare(c)
    grant = src.Scope(*pair, uuid4(), FRI, DAY, at(FRI, 15), at(DAY, 23), (CODE,), 3)
    monkeypatch.setattr(src, "scope", lambda: grant)
    monkeypatch.setattr(src, "HALT", tmp_path / "domain")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "shared")
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "stop")
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fixture-credential")
    monkeypatch.setattr(egress, "check_operator_pause", lambda: None)

    def transport(**kw):
        kw["before_send"]()
        assert kw["wire_allowed"]()
        if now == at(FRI):
            kw["on_raw_response"](b"[")
            raise ValueError("invalid response")
        return SimpleNamespace(status=0)

    monkeypatch.setattr(egress, "mairui_get", transport)
    now = at(FRI)
    assert src.tick(pg_engine, None, clock=lambda: now) == 0
    assert not src.HALT.exists()
    now = at(FRI, 20, 30)
    with pytest.raises(daily_lists.DailyHaltError, match="announcement_unanswered"):
        src.tick(pg_engine, None, clock=lambda: now)
    assert src.HALT.is_file()
    with pg_engine.connect() as c:
        assert list(c.scalars(select(ingest_request_log.c.status))) == ["failed"] * 2
        assert sorted(c.scalars(select(raw_payloads.c.status))) == ["failed", "uncertain"]
