"""Idempotent shadow/research strategy seeder for 8080-SIG-1212 (zero DDL)."""

from __future__ import annotations

import argparse
import datetime as dt
import uuid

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
from app.strategy.cards.persistence import digest
from app.strategy.runtime import (
    SHADOW_BATCH,
    build_shadow_config,
    expected_shadow_templates,
)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _ensure_shadow_version(
    conn: Connection, key: str, now: dt.datetime,
) -> tuple[uuid.UUID, uuid.UUID, str]:
    """Ensure card_version + simulating version without moving current_version_id."""
    exp_vno, exp_src, pending = expected_shadow_templates()[key]
    card = conn.execute(select(strategy_cards).where(strategy_cards.c.key == key)).first()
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
        fields = dict(pending.blocks.get("card") or {})
        fields["source_hash"] = exp_src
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
        if existing_fields.get("source_hash") not in (None, exp_src):
            raise ValueError(f"shadow_card_version_hash_conflict:{key}:v{exp_vno}")
        cv_id = cv.id

    strat = conn.execute(
        select(strategies).where(
            strategies.c.key == key, strategies.c.owner_user_id.is_(None)
        )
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
                created_at=now,
            )
        )
    else:
        if ver.config_hash != cfg_hash or digest(ver.config) != cfg_hash:
            raise ValueError(f"shadow_version_hash_conflict:{key}:v{exp_vno}")
        ver_id = ver.id
    horizon = "short" if key == "st_pullback_ma" else "swing"
    return strat_id, ver_id, horizon


def enable_shadow_strategies(
    conn: Connection, user_id: uuid.UUID, now: dt.datetime | None = None,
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
    created, reused = 0, 0
    for key in ("st_pullback_ma", "sw_ma_trend_pullback"):
        _, ver_id, horizon = _ensure_shadow_version(conn, key, at)
        existing = conn.execute(
            select(strategy_instances).where(
                strategy_instances.c.user_id == user_id,
                strategy_instances.c.account_id == acct.id,
                strategy_instances.c.strategy_version_id == ver_id,
                strategy_instances.c.scope == "account",
            )
        ).first()
        if existing is None:
            conn.execute(
                insert(strategy_instances).values(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    account_id=acct.id,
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
            if existing.status != "active":
                conn.execute(
                    update(strategy_instances)
                    .where(strategy_instances.c.id == existing.id)
                    .values(status="active", paused_by=None, paused_until=None, updated_at=at)
                )
            reused += 1

    # H-01 hold_risk_monitor: system_only security-scoped shadow instance per active holding.
    _, h01_ver_id, h01_horizon = _ensure_shadow_version(conn, "hold_risk_monitor", at)
    held_codes = set(
        conn.scalars(
            select(holdings.c.security_code)
            .join(securities, securities.c.code == holdings.c.security_code)
            .where(
                holdings.c.account_id == acct.id,
                holdings.c.quantity > 0,
                securities.c.type.in_(("stock", "cdr")),
            )
        )
    )
    h01_rows = conn.execute(
        select(strategy_instances).where(
            strategy_instances.c.user_id == user_id,
            strategy_instances.c.account_id == acct.id,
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
                    account_id=acct.id,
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
            if row.status != "active" and row.paused_by != "user":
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
    conn: Connection, user_id: uuid.UUID, now: dt.datetime | None = None,
) -> int:
    """Pause only shadow instances for user without touching user-paused or formal instances."""
    at = now or _now()
    rows = conn.execute(
        select(strategy_instances).where(strategy_instances.c.user_id == user_id)
    ).all()
    paused = 0
    for row in rows:
        snap = row.risk_settings_snapshot or {}
        if snap.get("shadow_batch") != SHADOW_BATCH:
            continue
        if row.paused_by == "user":
            continue
        if row.status != "paused" or row.paused_by != "system":
            conn.execute(
                update(strategy_instances)
                .where(strategy_instances.c.id == row.id)
                .values(status="paused", paused_by="system", paused_until=None, updated_at=at)
            )
            paused += 1
    return paused


def main(
    argv: list[str], *, engine: Engine | None = None, settings: Settings | None = None,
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
