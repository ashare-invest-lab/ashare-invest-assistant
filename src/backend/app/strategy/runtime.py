"""T-A14 runtime boundary and 8080-SIG-1212 shadow/research isolation predicates."""

from __future__ import annotations

import copy
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.strategy.cards.importing import prepare_document
from app.strategy.cards.models import PendingImport
from app.strategy.cards.persistence import digest, generated_payload

SHADOW_BATCH = "8080-SIG-1212"
SHADOW_CARD_FILES: dict[str, str] = {
    "st_pullback_ma": "st_pullback_ma.md",
    "sw_ma_trend_pullback": "sw_ma_trend_pullback.md",
    "hold_risk_monitor": "hold_risk_monitor.md",
}
_CARDS_DIR = Path(__file__).resolve().parents[4] / "docs" / "strategies" / "cards"


def _field(obj: object, name: str, default: object = None) -> Any:  # noqa: ANN401
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def runnable(lifecycle: str, role: str) -> bool:
    return lifecycle in {"published", "observing"} or (
        lifecycle == "simulating" and role == "admin"
    )


def is_shadow_marked(version: object, instance: object = None) -> bool:
    """Return True if version or instance carries any shadow/research marker."""
    cfg = _field(version, "config")
    if isinstance(cfg, dict) and cfg.get("shadow_research"):
        return True
    snap = _field(instance, "risk_settings_snapshot")
    return bool(isinstance(snap, dict) and snap.get("shadow_batch"))


def build_shadow_config(
    key: str, pending: PendingImport, card_version_id: uuid.UUID,
) -> dict[str, Any]:
    """Deterministically instantiate a trusted shadow version config from a repo formal card."""
    cfg = copy.deepcopy(generated_payload(pending))
    if key == "hold_risk_monitor":
        cfg["origin"] = "system"
    cfg["source_hash"] = pending.source_hash
    cfg["shadow_research"] = {
        "enabled": True,
        "batch": SHADOW_BATCH,
        "card_version_id": str(card_version_id),
        "source_hash": pending.source_hash,
    }
    return cfg


@lru_cache(maxsize=1)
def expected_shadow_templates() -> dict[str, tuple[int, str, PendingImport]]:
    """Return frozen {strategy_key: (version_no, source_hash, PendingImport)} from repo cards."""
    out: dict[str, tuple[int, str, PendingImport]] = {}
    for key, filename in SHADOW_CARD_FILES.items():
        path = _CARDS_DIR / filename
        pending = prepare_document(path.read_text(encoding="utf-8"))
        if pending is None or pending.identity.key != key:
            raise RuntimeError(f"shadow_card_invalid:{key}")
        out[key] = (pending.identity.version_no, pending.source_hash, pending)
    return out


def is_authorized_shadow(
    settings: object,
    user_id: uuid.UUID | None,
    instance: object,
    version: object,
    strategy: object,
    *,
    card_version: object = None,
    templates: dict[str, tuple[int, str, PendingImport]] | None = None,
) -> bool:
    """Strict 6-clause authorization predicate with 3-way digest equality (mistake #55)."""
    if not getattr(settings, "post_close_strategy_eval_enabled", False):
        return False
    allowed_users = getattr(settings, "shadow_eval_user_ids", ()) or ()
    if user_id is None or user_id not in allowed_users:
        return False
    if instance is None or version is None or strategy is None:
        return False
    if _field(instance, "user_id") != user_id:
        return False
    if _field(instance, "status") != "active":
        return False
    if _field(instance, "param_overrides"):
        return False
    if _field(strategy, "owner_user_id") is not None:
        return False
    if _field(strategy, "id") != _field(version, "strategy_id"):
        return False
    key = _field(strategy, "key")
    trusted = templates if templates is not None else expected_shadow_templates()
    if key not in trusted:
        return False
    effective_vid = _field(instance, "derived_strategy_version_id") or _field(
        instance, "strategy_version_id"
    )
    if effective_vid != _field(version, "id"):
        return False
    if _field(version, "lifecycle") != "simulating":
        return False
    actual_cfg = _field(version, "config")
    if not isinstance(actual_cfg, dict):
        return False
    exp_vno, exp_src, pending = trusted[key]
    if _field(version, "version_no") != exp_vno or actual_cfg.get("source_hash") != exp_src:
        return False
    cv_id = _field(version, "card_version_id")
    if cv_id is None:
        return False
    if card_version is not None:
        cv_fields = _field(card_version, "fields")
        cv_src = (
            cv_fields.get("source_hash")
            if isinstance(cv_fields, dict)
            else _field(card_version, "source_hash")
        )
        if (
            _field(card_version, "id") != cv_id
            or _field(card_version, "version_no") != exp_vno
            or (cv_src is not None and cv_src != exp_src)
        ):
            return False
    expected_cfg = build_shadow_config(key, pending, cv_id)
    expected_digest = digest(expected_cfg)
    actual_digest = digest(actual_cfg)
    stored_digest = _field(version, "config_hash")
    if not (actual_digest == stored_digest == expected_digest):
        return False
    snap = _field(instance, "risk_settings_snapshot")
    return isinstance(snap, dict) and snap.get("shadow_batch") == SHADOW_BATCH
