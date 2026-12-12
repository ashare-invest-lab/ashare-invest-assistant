"""3B-B1: isolated PostgreSQL, synthetic licences and transport, no provider traffic."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext, MigrationStep
from sqlalchemy import Connection, Engine, func, select, text
from sqlalchemy.exc import DBAPIError

from app.cli import delete_user_data
from app.db.migration_check import MigrationLineageError, require_safe_downgrade, script_directory
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    financial_capital_versions,
    financial_report_versions,
    reader_ingest_receipts,
    trading_calendar,
)
from app.ingest import daily_lists, egress
from app.marketdata.daily_finality import BEIJING
from app.marketdata.financial_report_receipts import (
    DatasetKind,
    IncomeReceiptError,
    Recorded,
    endpoint_template_for,
    record_financial_receipt,
)
from app.marketdata.owned_readers import (
    FinancialWindow,
    ReadScope,
    select_capital_versions,
    select_financial_versions,
)
from tests.backend.unit.test_financial_report_versions_protection_pg import (
    _owner,
    purge_db,  # noqa: F401 - applies the real service-role SQL blocks
)
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import pg_engine as pg_engine
from tests.backend.unit.test_income_statement_raw_pg import world  # noqa: F401 - fake wire fixture
from tests.backend.unit.test_minute_bars_today_pg import (
    _migration_config,
    isolated_pg,  # noqa: F401
)

CODE = "999991.SH"
OTHER = "999992.SH"
BALANCE = {
    "jzrq": "2026-03-31",
    "plrq": "2026-04-03",
    "gsmgdqsyhj": "10",
    "fzhj": "-",
    "zczj": "30",
}
CASH = {"jzrq": "2026-03-31", "plrq": "2026-04-03", "jyhdcsdxjlxj": "", "jyhdcsdxjlje": "5"}


def at(day: str, time: str = "16:00") -> dt.datetime:
    return dt.datetime.fromisoformat(f"{day}T{time}").replace(tzinfo=BEIJING)


def capital(change: str, announce: str, shares: str = "100") -> dict[str, str]:
    return {"bdrq": change, "plrq": announce, "zgb": shares}


def record(
    conn: Connection,
    licence: uuid.UUID,
    kind: DatasetKind,
    moment: dt.datetime,
    *rows: dict[str, str],
    code: str = CODE,
    endpoint_template: str | None = None,
) -> Recorded:
    return record_financial_receipt(
        conn,
        licence_id=licence,
        dataset_kind=kind,
        code=code,
        requested_at=moment,
        received_at=moment,
        ingested_at=moment,
        body=json.dumps(rows),
        endpoint_template=endpoint_template,
    )


def calendar(conn: Connection) -> None:
    start = dt.date(2026, 3, 25)
    days = [start + dt.timedelta(days=offset) for offset in range(100)]
    conn.execute(
        trading_calendar.insert(), [{"date": day, "is_open": day.weekday() < 5} for day in days]
    )


def test_versions_keep_later_equal_disclosures_and_dataset_receipts(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        owner, licence = _owner(conn)
        calendar(conn)
        first = record(conn, licence, "balance", at("2026-04-03"), BALANCE)
        flow = record(conn, licence, "cashflow", at("2026-04-03"), CASH)
        second = record(
            conn, licence, "balance", at("2026-04-06"), BALANCE | {"plrq": "2026-04-06"}
        )
        third_row = BALANCE | {"plrq": "2026-04-07", "gsmgdqsyhj": "11"}
        third = record(conn, licence, "balance", at("2026-04-07"), third_row)
        replay = record(conn, licence, "balance", at("2026-04-09"), third_row)
        assert (replay.receipt_id, replay.unchanged) == (third.receipt_id, 1)
        assert replay.inserted == replay.revised == 0
        assert first.receipt_id != flow.receipt_id
        with pytest.raises(IncomeReceiptError, match="receipt_request_already_recorded"):
            record(conn, licence, "balance", at("2026-04-07"), third_row | {"gsmgdqsyhj": "12"})
        with pytest.raises(IncomeReceiptError, match="conflicting_rows_for_one_period"):
            record(
                conn,
                licence,
                "balance",
                at("2026-04-08"),
                third_row,
                third_row | {"gsmgdqsyhj": "12"},
            )
        with pytest.raises(IncomeReceiptError, match="endpoint_template_not_balance"):
            record(
                conn,
                licence,
                "balance",
                at("2026-04-08"),
                third_row,
                endpoint_template=endpoint_template_for("cashflow"),
            )
        v = financial_report_versions.c
        versions = (
            conn.execute(
                select(financial_report_versions)
                .where(v.report_type == "balance")
                .order_by(v.revision)
            )
            .mappings()
            .all()
        )
        assert [(r["revision"], r["is_restated"]) for r in versions] == [
            (1, False),
            (2, False),
            (3, True),
        ]
        assert [r["supersedes_id"] for r in versions] == [
            None,
            first.versions[0].version_id,
            second.versions[0].version_id,
        ]
        assert all(
            r["accounting_basis_id"]
            is r["consolidation_scope_basis"]
            is r["restatement_chain_id"]
            is None
            for r in versions
        )
        assert versions[0]["payload"]["fzhj"] is None
        assert conn.scalar(select(func.count()).select_from(reader_ingest_receipts)) == 4
        scope = ReadScope(owner, licence, at("2026-04-08"))

        def read(kind, cutoff):
            return select_financial_versions(
                conn,
                scope,
                [CODE],
                as_of=cutoff,
                window=FinancialWindow(),
                report_type=kind,
            )

        assert str(second.versions[0].version_id) == read("balance", at("2026-04-07"))[0].version_id
        (latest,) = read("balance", at("2026-04-08"))
        assert {key: val.value for key, val in latest.values.items()} == {
            "parent_equity": Decimal("11"),
            "total_liabilities": None,
            "total_assets": Decimal("30"),
        }
        (flow_version,) = read("cashflow", at("2026-04-08"))
        assert {key: val.value for key, val in flow_version.values.items()} == {
            "ocf_subtotal": None,
            "ocf_net": Decimal("5"),
        }
        assert not read("income", at("2026-04-08"))


def test_financial_selected_evidence_does_not_revive_previous_version(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        owner, licence = _owner(conn)
        _, other = _owner(conn)
        calendar(conn)
        record(conn, licence, "balance", at("2026-04-03"), BALANCE)
        updated = record(
            conn, licence, "balance", at("2026-04-06"), BALANCE | {"plrq": "2026-04-06"}
        )
        cutoff = at("2026-04-09")

        def read(lid: uuid.UUID = licence):
            return select_financial_versions(
                conn,
                ReadScope(owner, lid, cutoff),
                [CODE],
                as_of=cutoff,
                window=FinancialWindow(),
                report_type="balance",
            )

        assert not read(other)
        conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        conn.execute(text("ALTER TABLE market.financial_report_versions DISABLE TRIGGER USER"))
        version_id = updated.versions[0].version_id
        table = financial_report_versions
        conn.execute(table.update().where(table.c.id == version_id).values(amount_unit="other"))
        assert read()[0].version_id == str(version_id)
        assert all(value.value is None for value in read()[0].values.values())
        conn.execute(
            table.update()
            .where(table.c.id == version_id)
            .values(amount_unit="yuan", supersedes_id=None)
        )
        assert all(value.value is None for value in read()[0].values.values())
        conn.execute(text("ALTER TABLE market.reader_ingest_receipts DISABLE TRIGGER USER"))
        receipt = reader_ingest_receipts
        row = receipt.update().where(receipt.c.receipt_id == updated.receipt_id)
        conn.execute(row.values(endpoint_template=endpoint_template_for("cashflow")))
        assert not read()
        conn.execute(
            row.values(endpoint_template=endpoint_template_for("balance"), committed_at=None)
        )
        assert not read()


def test_capital_opening_calendar_and_trade_date_boundaries(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        owner, licence = _owner(conn)
        calendar(conn)
        record(conn, licence, "capital", at("2026-04-03"), capital("2026-04-06", "2026-04-03"))

        def read(cutoff: dt.datetime, day: dt.date | None = None):
            return select_capital_versions(
                conn,
                ReadScope(owner, licence, cutoff),
                [CODE],
                trade_date=day or cutoff.date(),
                as_of=cutoff,
            )

        assert read(at("2026-04-03", "09:30")) == {}
        assert read(at("2026-04-04")) == {}
        assert read(at("2026-04-06", "09:29:59")) == {}
        assert read(at("2026-04-06", "09:30"), dt.date(2026, 4, 5)) == {}
        row = read(at("2026-04-06", "09:30"))[CODE]
        assert row.available_at == at("2026-04-06", "09:30")
        assert row.value == Decimal("100")
        conn.execute(
            trading_calendar.delete().where(trading_calendar.c.date == dt.date(2026, 4, 4))
        )
        assert read(at("2026-04-06", "09:30")) == {}


def test_capital_first_batch_and_first_seen_exact_open(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        owner, licence = _owner(conn)
        calendar(conn)
        record(conn, licence, "capital", at("2026-04-02"), capital("2026-03-31", "2026-03-31"))
        # A late quarter-end disclosure in the second batch stays incremental.
        record(
            conn,
            licence,
            "capital",
            at("2026-04-06", "09:30"),
            capital("2026-03-31", "2026-03-31", "200"),
        )
        record(
            conn,
            licence,
            "capital",
            at("2026-04-02"),
            capital("2026-04-01", "2026-04-01"),
            code=OTHER,
        )
        record(
            conn,
            licence,
            "capital",
            at("2026-04-06", "09:30:01"),
            capital("2026-04-03", "2026-04-03", "300"),
            code=OTHER,
        )

        def read(cutoff: dt.datetime):
            return select_capital_versions(
                conn,
                ReadScope(owner, licence, cutoff),
                [CODE, OTHER],
                trade_date=cutoff.date(),
                as_of=cutoff,
            )

        assert CODE not in read(at("2026-04-03", "09:30"))
        at_open = read(at("2026-04-06", "09:30"))
        assert at_open[CODE].value == Decimal("200")
        assert at_open[CODE].pit_basis == ["next_trading_day(plrq) 09:30"]
        assert not at_open[CODE].is_initial_backfill
        assert at_open[OTHER].pit_basis == ["next_trading_day(plrq) 09:30", "plrq_only"]
        assert read(at("2026-04-06", "10:30"))[OTHER].value == Decimal("100")
        assert read(at("2026-04-07", "09:30"))[OTHER].value == Decimal("300")


def test_capital_quarter_backfill_requires_deadline_open_and_both_tags(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        owner, licence = _owner(conn)
        calendar(conn)
        record(conn, licence, "capital", at("2026-04-02"), capital("2026-03-31", "2026-03-31"))

        def read(cutoff: dt.datetime):
            return select_capital_versions(
                conn,
                ReadScope(owner, licence, cutoff),
                [CODE],
                trade_date=cutoff.date(),
                as_of=cutoff,
            )

        assert not read(at("2026-04-30"))
        assert not read(at("2026-05-01", "09:29:59"))
        row = read(at("2026-05-01", "09:30"))[CODE]
        assert row.pit_basis == ["next_trading_day(plrq) 09:30", "plrq_only", "capital_deadline"]
        assert row.is_initial_backfill
        assert row.value == Decimal("100")


def test_capital_broken_latest_evidence_never_falls_back(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        owner, licence = _owner(conn)
        _, other = _owner(conn)
        calendar(conn)
        record(conn, licence, "capital", at("2026-04-03"), capital("2026-04-01", "2026-04-03"))
        first = record(
            conn, licence, "capital", at("2026-04-07"), capital("2026-04-06", "2026-04-07")
        )
        second = record(
            conn, licence, "capital", at("2026-04-08"), capital("2026-04-06", "2026-04-08")
        )
        third = record(
            conn, licence, "capital", at("2026-04-09"), capital("2026-04-06", "2026-04-09", "130")
        )
        cutoff = at("2026-04-13")

        def read(lid: uuid.UUID = licence):
            return select_capital_versions(
                conn,
                ReadScope(owner, lid, cutoff),
                [CODE],
                trade_date=cutoff.date(),
                as_of=cutoff,
            )

        assert read(other) == {}
        assert read()[CODE].value == Decimal("130")
        conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        table = financial_capital_versions
        conn.execute(text("ALTER TABLE market.financial_capital_versions DISABLE TRIGGER USER"))
        row = table.update().where(table.c.id == third.versions[0].version_id)
        conn.execute(row.values(supersedes_id=first.versions[0].version_id))
        assert read()[CODE].revision == 3 and read()[CODE].value is None
        conn.execute(row.values(supersedes_id=second.versions[0].version_id))
        assert read()[CODE].value == Decimal("130")

        conn.execute(
            text("""
            ALTER TABLE market.financial_capital_versions
            DROP CONSTRAINT ck_financial_capital_versions_share_unit
        """)
        )
        conn.execute(row.values(share_unit="other"))
        assert read()[CODE].value is None and read()[CODE].share_unit == "other"
        conn.execute(row.values(share_unit="share"))
        conn.execute(text("ALTER TABLE market.reader_ingest_receipts DISABLE TRIGGER USER"))
        receipts = reader_ingest_receipts
        correction = receipts.update().where(receipts.c.receipt_id == third.receipt_id)
        conn.execute(correction.values(endpoint_template=endpoint_template_for("income")))
        assert read()[CODE].revision == 3 and read()[CODE].value is None
        conn.execute(
            correction.values(endpoint_template=endpoint_template_for("capital"), committed_at=None)
        )
        result = read()[CODE]
        assert result.change_date == dt.date(2026, 4, 6) and result.value is None


def _downgrade_step() -> MigrationStep:
    script = script_directory()
    revision = script.get_revision("0060")
    assert revision is not None
    return MigrationStep.downgrade_from_script(script.revision_map, revision)


def test_downgrade_0060_protects_nonempty_offline_no_transaction_and_rls(purge_db: Engine) -> None:
    with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0060"):
        require_safe_downgrade(None, [_downgrade_step()])
    with purge_db.connect() as conn:
        with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0060"):
            require_safe_downgrade(conn, [_downgrade_step()])
        assert not conn.in_transaction()
    with purge_db.connect() as conn, conn.begin() as tx:
        conn.execute(text("ALTER TABLE market.financial_capital_versions OWNER TO aia_api"))
        conn.execute(
            text("ALTER TABLE market.financial_capital_versions ENABLE ROW LEVEL SECURITY")
        )
        conn.execute(text("ALTER TABLE market.financial_capital_versions FORCE ROW LEVEL SECURITY"))
        conn.execute(text("SET LOCAL ROLE aia_api"))
        with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0060"):
            require_safe_downgrade(conn, [_downgrade_step()])
        tx.rollback()
    with purge_db.begin() as conn:
        _, licence = _owner(conn)
        record(conn, licence, "capital", at("2026-04-03"), capital("2026-04-01", "2026-04-03"))
    with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0060"):
        command.downgrade(_migration_config(purge_db), "0059")
    with purge_db.begin() as conn:
        migration = script_directory().get_revision("0060")
        assert migration is not None
        with pytest.raises(DBAPIError) as refusal, conn.begin_nested():
            with Operations.context(MigrationContext.configure(conn)):
                migration.module.downgrade()
        assert getattr(refusal.value.orig, "sqlstate", None) == "55000"
        assert conn.scalar(select(func.count()).select_from(financial_capital_versions)) == 1


def test_downgrade_empty_restores_purge_owner_function(isolated_pg: Engine) -> None:
    command.downgrade(_migration_config(isolated_pg), "0059")
    with isolated_pg.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0059"
        assert conn.scalar(text("SELECT to_regclass('market.financial_capital_versions')")) is None
        assert conn.scalar(text("SELECT to_regprocedure('app.purge_row_owner(text,jsonb)')"))
        assert (
            conn.scalar(text("SELECT to_regprocedure('app.purge_row_owner_pre0060(text,jsonb)')"))
            is None
        )


def test_real_acl_separates_ingest_api_and_maintenance(purge_db: Engine) -> None:
    with purge_db.begin() as conn:
        target, licence = _owner(conn)
        _, bystander = _owner(conn)
        record(conn, bystander, "capital", at("2026-04-03"), capital("2026-04-01", "2026-04-03"))
        conn.execute(text("SET LOCAL ROLE aia_ingest"))
        record(conn, licence, "capital", at("2026-04-03"), capital("2026-04-01", "2026-04-03"))
        record(conn, licence, "capital", at("2026-04-06"), capital("2026-04-01", "2026-04-06"))
        assert conn.scalar(select(func.count()).select_from(financial_capital_versions)) == 3

    def denied(role: str | None, command_sql: str, sqlstate: str) -> None:
        with pytest.raises(DBAPIError) as refusal, purge_db.begin() as conn:
            if role is not None:
                conn.execute(text(f"SET LOCAL ROLE {role}"))  # noqa: S608 - fixed role names
            conn.execute(text(command_sql))
        assert getattr(refusal.value.orig, "sqlstate", None) == sqlstate

    with purge_db.begin() as conn:
        conn.execute(text("SET LOCAL ROLE aia_api"))
        assert conn.scalar(select(func.count()).select_from(financial_capital_versions)) == 3
    for role in ("aia_api", "aia_ingest"):
        denied(role, "UPDATE market.financial_capital_versions SET share_unit = 'share'", "23001")
        denied(role, "DELETE FROM market.financial_capital_versions", "23001")
        denied(role, "TRUNCATE market.financial_capital_versions", "42501")
    denied(None, "TRUNCATE market.financial_capital_versions", "23001")
    for sql in (
        "SELECT * FROM market.financial_capital_versions",
        "INSERT INTO market.financial_capital_versions DEFAULT VALUES",
        "UPDATE market.financial_capital_versions SET share_unit = 'share'",
        "TRUNCATE market.financial_capital_versions",
        "CREATE TABLE market.capital_acl_probe (id int)",
    ):
        denied("aia_maint", sql, "42501")
    with purge_db.begin() as conn:
        conn.execute(text("SET LOCAL ROLE aia_maint"))
        plan = delete_user_data.build_plan(conn, target)
        assert not plan.blockers and not plan.unknown_triggers
        assert (
            delete_user_data.run_purge(conn, plan)["delete:market.financial_capital_versions"] == 2
        )
    with purge_db.connect() as conn:
        owners = conn.scalars(select(financial_capital_versions.c.source_licence_id)).all()
        assert owners == [bystander]


@pytest.fixture
def financial_wire(
    world: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> SimpleNamespace:
    from app.ingest import income_statement_raw

    monkeypatch.chdir(tmp_path)
    paths = tmp_path / "halt"
    paths.mkdir(exist_ok=True)
    receipts = tmp_path / "receipts"
    receipts.mkdir(exist_ok=True)
    monkeypatch.setattr(
        income_statement_raw, "AUTHORIZATION", receipts / "mairui-financial-income.json"
    )
    monkeypatch.setattr(
        income_statement_raw, "HALT", paths / "mairui-financial-income.HALTED"
    )
    world.now = at(world.now.astimezone(BEIJING).date().isoformat(), "17:00")
    user, licence = world.owner()
    world.licence = licence
    with world.engine.begin() as conn:
        conn.execute(
            user_data_licences.update()
            .where(user_data_licences.c.id == licence)
            .values(last_verified_at=world.now - dt.timedelta(days=1))
        )
    monkeypatch.setattr(income_statement_raw.daily_bars, "_receipt_permission_ok", Path.is_file)
    saved_wire = egress.mairui_get.__kwdefaults__["transport"]
    world.read_deadlines = []

    def wire(*args, read_remaining=None, **kwargs):
        if read_remaining is not None:
            world.read_deadlines.append(world.now + dt.timedelta(seconds=read_remaining()))
        return saved_wire(*args, **kwargs)

    monkeypatch.setattr(egress, "_https_get", wire)
    monkeypatch.setitem(egress.mairui_get.__kwdefaults__, "transport", wire)

    def install(kind: DatasetKind, *, batch: bool = False, max_calls: int = 1, **changes):
        shape = {"codes": [CODE, OTHER]} if batch else {"code": CODE}
        grant = (
            dict(
                kind=f"mairui_financial_{kind}",
                user_id=str(user),
                licence_id=str(licence),
                authorization_id=str(uuid.uuid4()),
                endpoint=endpoint_template_for(kind) + "/",
                not_before=(world.now - dt.timedelta(days=1)).isoformat(),
                expires_at=(world.now + dt.timedelta(days=1)).isoformat(),
                max_calls=max_calls,
            )
            | shape
            | changes
        )
        (receipts / f"mairui-financial-{kind}.json").write_text(json.dumps(grant))
        world.reply = lambda _: (
            "ok",
            json.dumps(
                [
                    {
                        "balance": BALANCE,
                        "cashflow": CASH,
                        "capital": capital("2026-04-01", "2026-04-03"),
                    }[kind]
                ]
            ).encode(),
        )

    world.install = install
    world.paths = paths
    return world


@pytest.mark.parametrize("kind", ["balance", "cashflow", "capital"])
def test_new_cli_captures_only_its_authorised_endpoint(financial_wire: SimpleNamespace, kind: str):
    w = financial_wire
    w.install(kind)
    rc, _, _ = w.run("capture", "--dataset", kind, "--code", CODE)
    assert rc == 0
    assert w.calls == [(f"/hsstock/financial/{kind}/{CODE}/", "")]
    assert w.read_deadlines == [at(w.now.date().isoformat(), "17:09:50")]
    with w.engine.connect() as conn:
        receipts = reader_ingest_receipts.c
        assert (
            conn.scalar(select(receipts.endpoint_template)) == f"/hsstock/financial/{kind}/{{code}}"
        )
        count = conn.scalar(select(func.count()).select_from(financial_capital_versions))
        assert count == (1 if kind == "capital" else 0)
        if kind != "capital":
            assert conn.scalar(select(financial_report_versions.c.report_type)) == kind


@pytest.mark.parametrize(
    ("condition", "reason"),
    [
        ("batch_shape", "income_statement_batch_shape_single_entry"),
        ("stop", "income_statement_halted"),
        ("halt", "income_statement_halted"),
        ("pause", "shared_pause"),
        ("unconfirmed", "income_statement_licence_unconfirmed"),
        ("window", "income_statement_protected_window"),
    ],
)
def test_capture_refusals_leave_wire_and_budget_empty(
    financial_wire: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    condition: str,
    reason: str,
) -> None:
    w = financial_wire
    w.install("balance", batch=condition == "batch_shape")
    if condition == "stop":
        daily_lists.STOP.touch()
    elif condition == "halt":
        (w.paths / "mairui-financial-balance.HALTED").touch()
    elif condition == "pause":

        def paused() -> None:
            raise egress.EgressDenied("shared_pause")

        monkeypatch.setattr(egress, "check_operator_pause", paused)
    elif condition == "unconfirmed":
        with w.engine.begin() as conn:
            conn.execute(user_data_licences.update().values(last_verified_at=None))
    elif condition == "window":
        w.now = at(w.now.date().isoformat(), "17:10")
    rc, fields, _ = w.run("capture", "--dataset", "balance", "--code", CODE)
    assert rc == 1
    assert fields["refused"] == reason
    assert w.calls == []
    assert w.ledger() == (0, 0, 0, 0, 0)


def test_capture_crossing_after_reservation_refunds_before_any_wire(
    financial_wire: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
):
    w = financial_wire
    w.install("capital")
    day = w.now.date().isoformat()
    w.now = at(day, "17:09:49")
    real_get = egress.mairui_get

    def moving_clock(**kwargs):
        observe = kwargs["on_transport"]

        def after_reserve(phase, data):
            observe(phase, data)
            if phase == "wire":
                w.now = at(day, "17:10")

        return real_get(**(kwargs | {"on_transport": after_reserve}))

    monkeypatch.setattr(egress, "mairui_get", moving_clock)
    rc, _, line = w.run("capture", "--dataset", "capital", "--code", CODE)
    assert rc == 1 and "income_statement_protected_window" in line
    assert w.calls == []
    assert w.ledger()[1:] == (0, 0, 0, 0)


def test_batch_budget_is_durable_and_uncertain_result_latches_only_its_dataset(
    financial_wire: SimpleNamespace,
):
    w = financial_wire
    w.install("balance", batch=True)
    rc, lines = w.run_all("capture", "--dataset", "balance", "--codes", f"{CODE},{OTHER}")
    assert rc == 1 and "income_statement_budget_exhausted" in lines[-1]
    assert w.calls == [(f"/hsstock/financial/balance/{CODE}/", "")]
    assert w.ledger()[4] == 1
    rc, _ = w.run_all("capture", "--dataset", "balance", "--codes", f"{CODE},{OTHER}")
    assert rc == 1 and len(w.calls) == 1 and w.ledger()[4] == 1

    w.install("cashflow", batch=True, max_calls=2)
    w.reply = lambda _: ("unknown", b"")
    rc, lines = w.run_all("capture", "--dataset", "cashflow", "--codes", f"{CODE},{OTHER}")
    assert rc == 1 and "uncertain_network_result" in lines[-1]
    assert (w.paths / "mairui-financial-cashflow.HALTED").read_bytes() == b"uncertain_network_result"
    assert not (w.paths / "mairui-financial-balance.HALTED").exists()
    assert not (w.paths / "mairui-financial-capital.HALTED").exists()
    assert w.calls == [
        (f"/hsstock/financial/balance/{CODE}/", ""),
        (f"/hsstock/financial/cashflow/{CODE}/", ""),
    ]
    rc, _ = w.run_all("capture", "--dataset", "cashflow", "--codes", f"{CODE},{OTHER}")
    assert rc == 1 and len(w.calls) == 2


def test_four_datasets_default_authorization_paths_and_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 会让它失败的错误实现：balance/cashflow/capital 仍默认读相对路径 var/<dataset>_raw.auth.json，
    # 或未将四类默认路径统一对齐到 /run/aia/receipts/mairui-financial-<dataset>.json。
    from app.ingest import income_statement_raw

    for kind in ("income", "balance", "cashflow", "capital"):
        assert income_statement_raw.authorization_path(kind) == Path(
            f"/run/aia/receipts/mairui-financial-{kind}.json"
        )
        assert income_statement_raw._halt_path(kind) == Path(
            f"/run/aia/state/halt/mairui-financial-{kind}.HALTED"
        )
    # Legacy relative paths var/<dataset>_raw.{auth.json,HALT} are NOT accepted when mounted files are absent.
    monkeypatch.chdir(tmp_path)
    legacy_dir = tmp_path / "var"
    legacy_dir.mkdir()
    receipts_dir = tmp_path / "receipts"
    receipts_dir.mkdir()
    halt_dir = tmp_path / "halt"
    halt_dir.mkdir()
    monkeypatch.setattr(
        income_statement_raw, "AUTHORIZATION", receipts_dir / "mairui-financial-income.json"
    )
    monkeypatch.setattr(
        income_statement_raw, "HALT", halt_dir / "mairui-financial-income.HALTED"
    )
    monkeypatch.setattr(income_statement_raw.daily_bars, "_receipt_permission_ok", Path.is_file)
    for kind in ("balance", "cashflow", "capital"):
        (legacy_dir / f"{kind}_raw.auth.json").write_text("{}", encoding="utf-8")
        (legacy_dir / f"{kind}_raw.HALT").write_text("legacy", encoding="utf-8")
        assert not income_statement_raw._halt_path(kind).exists()
        with pytest.raises(income_statement_raw.IncomeStatementError) as exc:
            income_statement_raw.scope(kind)
        assert "income_statement_scope_missing" in str(exc.value)
