"""Idempotent shadow/research strategy seeder for 8080-SIG-1212 (zero DDL)."""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import uuid
from typing import Any, cast

from sqlalchemy import Connection, Engine, insert, select, update

from app.config import Settings
from app.db.engine import engine_for
from app.db.tables.accounts import accounts, holdings
from app.db.tables.market import securities
from app.db.tables.strategy import (
    strategies,
    strategy_card_versions,
    strategy_cards,
    strategy_instances,
    strategy_versions,
)
from app.db.tables.users import users
from app.strategy.cards.fixtures import run_fixtures
from app.strategy.cards.persistence import digest
from app.strategy.runtime import (
    SHADOW_BATCH,
    build_shadow_config,
    card_fields,
    expected_shadow_templates,
    is_shadow_marked,
    trusted_shadow_version,
)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _ensure_shadow_version(
    conn: Connection,
    key: str,
    now: dt.datetime,
) -> tuple[uuid.UUID, uuid.UUID, str]:
    """Ensure card_version + simulating version without moving current_version_id."""
    exp_vno, _, pending = expected_shadow_templates()[key]
    fields = card_fields(pending)
    spec = pending.blocks["strategy-spec"]
    fixtures = cast(list[dict[str, Any]], pending.blocks["validation"]["fixtures"])
    if (
        not spec["rules"]
        or not spec["params_schema"]
        or not fixtures
        or not all(
            r.passed
            for r in run_fixtures(
                fields,
                spec,
                fixtures,
                Settings(_env_file=None).business.market_rules,
                {n["feature_key"] for n in fields["data_needs"]},
            )
        )
    ):
        raise ValueError("shadow_fixture_mismatch")
    card = conn.execute(
        select(strategy_cards).where(
            strategy_cards.c.key == key, strategy_cards.c.owner_user_id.is_(None)
        )
    ).first()
    if card is None:
        card_id = uuid.uuid4()
        conn.execute(
            insert(strategy_cards).values(
                id=card_id,
                key=key,
                title=pending.identity.name,
                completeness="draft",
                owner_user_id=None,
                source_kind="builtin",
                created_at=now,
            )
        )
    else:
        card_id = card.id

    cv = conn.execute(
        select(strategy_card_versions).where(
            strategy_card_versions.c.card_id == card_id,
            strategy_card_versions.c.version_no == exp_vno,
        )
    ).first()
    if cv is None:
        cv_id = uuid.uuid4()
        conn.execute(
            insert(strategy_card_versions).values(
                id=cv_id,
                card_id=card_id,
                version_no=exp_vno,
                fields=fields,
                field_epistemic=fields.get("epistemic"),
                references=fields.get("refs", []),
            )
        )
    else:
        existing_fields = cv.fields if isinstance(cv.fields, dict) else {}
        if existing_fields != fields:
            raise ValueError(f"shadow_card_version_hash_conflict:{key}:v{exp_vno}")
        cv_id = cv.id

    strat = conn.execute(
        select(strategies).where(strategies.c.key == key, strategies.c.owner_user_id.is_(None))
    ).first()
    if strat is None:
        strat_id = uuid.uuid4()
        conn.execute(
            insert(strategies).values(
                id=strat_id,
                key=key,
                name=pending.identity.name,
                owner_user_id=None,
                status="active",
                horizons=fields["horizons"],
                created_at=now,
            )
        )
    else:
        strat_id = strat.id

    cfg = build_shadow_config(key, pending, cv_id)
    cfg_hash = digest(cfg)
    ver = conn.execute(
        select(strategy_versions).where(
            strategy_versions.c.strategy_id == strat_id,
            strategy_versions.c.version_no == exp_vno,
        )
    ).first()
    if ver is None:
        ver_id = uuid.uuid4()
        conn.execute(
            insert(strategy_versions).values(
                id=ver_id,
                strategy_id=strat_id,
                version_no=exp_vno,
                kind="rule_template",
                lifecycle="simulating",
                card_version_id=cv_id,
                config=cfg,
                config_hash=cfg_hash,
                params_schema=cfg["params_schema"],
                param_hash=digest({k: v["default"] for k, v in cfg["params_schema"].items()}),
                created_at=now,
            )
        )
    else:
        if (
            ver.lifecycle != "simulating"
            or ver.card_version_id != cv_id
            or ver.config_hash != cfg_hash
            or digest(ver.config) != cfg_hash
        ):
            raise ValueError(f"shadow_version_hash_conflict:{key}:v{exp_vno}")
        ver_id = ver.id
    horizon = "short" if key == "st_pullback_ma" else "swing"
    return strat_id, ver_id, horizon


def enable_shadow_strategies(
    conn: Connection,
    user_id: uuid.UUID,
    now: dt.datetime | None = None,
) -> dict[str, int]:
    """Enable 3 shadow/research instances for user's first active account (locked FOR UPDATE)."""
    at = now or _now()
    acct = conn.execute(
        select(accounts)
        .where(accounts.c.user_id == user_id, accounts.c.archived_at.is_(None))
        .order_by(accounts.c.created_at.asc(), accounts.c.id.asc())
        .limit(1)
        .with_for_update()
    ).first()
    if acct is None:
        raise ValueError("active_account_not_found")
    return _attach(conn, user_id, acct.id, at, seed=True)


def sync_holdings(conn: Connection, user_id: uuid.UUID, at: dt.datetime) -> None:
    account_id = conn.scalar(
        select(accounts.c.id)
        .where(accounts.c.user_id == user_id, accounts.c.archived_at.is_(None))
        .order_by(accounts.c.created_at, accounts.c.id)
        .limit(1)
        .with_for_update()
    )
    if account_id is not None:
        _attach(conn, user_id, account_id, at, seed=False)


def _attach(
    conn: Connection, user_id: uuid.UUID, account_id: uuid.UUID, at: dt.datetime, *, seed: bool
) -> dict[str, int]:
    created, reused = 0, 0
    for key in ("st_pullback_ma", "sw_ma_trend_pullback") if seed else ():
        _, ver_id, horizon = _ensure_shadow_version(conn, key, at)
        existing = conn.execute(
            select(strategy_instances).where(
                strategy_instances.c.user_id == user_id,
                strategy_instances.c.account_id == account_id,
                strategy_instances.c.strategy_version_id == ver_id,
                strategy_instances.c.scope == "account",
            )
        ).first()
        if existing is None:
            conn.execute(
                insert(strategy_instances).values(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    account_id=account_id,
                    strategy_version_id=ver_id,
                    origin="user",
                    scope="account",
                    horizon=horizon,
                    status="active",
                    param_overrides={},
                    risk_settings_snapshot={"shadow_batch": SHADOW_BATCH},
                    created_at=at,
                    updated_at=at,
                )
            )
            created += 1
        else:
            if existing.status == "paused" and existing.paused_by == "system":
                conn.execute(
                    update(strategy_instances)
                    .where(strategy_instances.c.id == existing.id)
                    .values(status="active", paused_by=None, paused_until=None, updated_at=at)
                )
            reused += 1

    # H-01 hold_risk_monitor: system_only security-scoped shadow instance per active holding.
    if seed:
        _, h01_ver_id, h01_horizon = _ensure_shadow_version(conn, "hold_risk_monitor", at)
    else:
        v = strategy_versions.c
        row_ver = conn.execute(
            select(strategy_versions)
            .join(strategies, strategies.c.id == v.strategy_id)
            .where(
                strategies.c.key == "hold_risk_monitor",
                strategies.c.owner_user_id.is_(None),
                v.lifecycle == "simulating",
                v.version_no == 5,
            )
        ).first()
        if not row_ver or not trusted_shadow_version(
            conn,
            row_ver,
            conn.execute(select(strategies).where(strategies.c.id == row_ver.strategy_id)).one(),
        ):
            return {}
        h01_ver_id, h01_horizon = row_ver.id, "swing"

    held_codes = set(
        conn.scalars(
            select(holdings.c.security_code)
            .join(securities, securities.c.code == holdings.c.security_code)
            .where(
                holdings.c.account_id == account_id,
                holdings.c.quantity > 0,
                (holdings.c.rebuilt_at.is_(None) | (holdings.c.rebuilt_at <= at)),
                securities.c.type.in_(("stock", "cdr")),
            )
        )
    )
    h01_rows = conn.execute(
        select(strategy_instances).where(
            strategy_instances.c.user_id == user_id,
            strategy_instances.c.account_id == account_id,
            strategy_instances.c.strategy_version_id == h01_ver_id,
            strategy_instances.c.scope == "security",
        )
    ).all()
    by_code = {r.security_code: r for r in h01_rows}
    for code in sorted(held_codes):
        row = by_code.get(code)
        if row is None:
            conn.execute(
                insert(strategy_instances).values(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    account_id=account_id,
                    strategy_version_id=h01_ver_id,
                    origin="system",
                    scope="security",
                    security_code=code,
                    horizon=h01_horizon,
                    status="active",
                    param_overrides={},
                    risk_settings_snapshot={"shadow_batch": SHADOW_BATCH},
                    created_at=at,
                    updated_at=at,
                )
            )
            created += 1
        else:
            if row.status == "paused" and row.paused_by == "system":
                conn.execute(
                    update(strategy_instances)
                    .where(strategy_instances.c.id == row.id)
                    .values(status="active", paused_by=None, paused_until=None, updated_at=at)
                )
            reused += 1
    for code, row in by_code.items():
        if code not in held_codes and row.status == "active":
            conn.execute(
                update(strategy_instances)
                .where(strategy_instances.c.id == row.id)
                .values(status="paused", paused_by="system", paused_until=None, updated_at=at)
            )
    return {"created": created, "reused": reused, "h01_holdings": len(held_codes)}


def disable_shadow_strategies(
    conn: Connection,
    user_id: uuid.UUID,
    now: dt.datetime | None = None,
) -> int:
    """Pause only shadow instances for user without touching user-paused or formal instances."""
    at = now or _now()
    rows = conn.execute(
        select(strategy_instances).where(strategy_instances.c.user_id == user_id).with_for_update()
    ).all()
    paused = 0
    for row in rows:
        snap = row.risk_settings_snapshot or {}
        if snap.get("shadow_batch") != SHADOW_BATCH:
            continue
        version = conn.execute(
            select(strategy_versions).where(
                strategy_versions.c.id
                == (row.derived_strategy_version_id or row.strategy_version_id)
            )
        ).first()
        if (
            not is_shadow_marked(version)
            or version is None
            or not isinstance(version.config.get("shadow_research"), dict)
            or version.config["shadow_research"].get("batch") != SHADOW_BATCH
            or row.status not in {"active", "paused"}
            or row.paused_by == "user"
        ):
            continue
        if row.status != "paused" or row.paused_by != "system" or row.paused_until is not None:
            conn.execute(
                update(strategy_instances)
                .where(strategy_instances.c.id == row.id)
                .values(status="paused", paused_by="system", paused_until=None, updated_at=at)
            )
            paused += 1
    return paused


def main(
    argv: list[str],
    *,
    engine: Engine | None = None,
    settings: Settings | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="seed-shadow-strategies", allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--enable", action="store_true")
    group.add_argument("--disable", action="store_true")
    parser.add_argument("--username", required=True)
    args = parser.parse_args(argv)
    cfg = settings if settings is not None else Settings(_env_file=None)
    if engine is None:
        if cfg.database_url is None:
            print("refused=database_url_missing")
            return 1
        engine = engine_for(cfg.database_url.get_secret_value(), profile="app")
    with engine.begin() as conn:
        user_id = conn.scalar(select(users.c.id).where(users.c.username == args.username))
        if user_id is None:
            print("refused=user_not_found")
            return 1
        if args.enable:
            stats = enable_shadow_strategies(conn, user_id)
            print(
                f"mode=enable created={stats['created']} "
                f"reused={stats['reused']} h01_holdings={stats['h01_holdings']}"
            )
        else:
            cnt = disable_shadow_strategies(conn, user_id)
            print(f"mode=disable paused={cnt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
