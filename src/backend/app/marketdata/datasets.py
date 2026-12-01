"""Public identity and structural applicability for owner-scoped datasets."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from sqlalchemy import Connection, select

from app.common.errors import AppError, ErrorCode
from app.db.tables.market import securities, security_code_history
from app.marketdata.security_types import dataset_gap_reason
from app.marketdata.subresource_read import SecurityIdentity
from app.master.search import _MASTER_DATE
from app.schemas.enums import GapReason

Dataset = Literal["financials", "fund-flows", "factors", "announcements"]


def dataset_identities(
    conn: Connection, codes: Sequence[str]
) -> tuple[dict[str, SecurityIdentity], dict[str, str]]:
    """Resolve current public master identities and old-code redirects in one batch."""
    if not codes:
        return {}, {}
    successors = {
        row.old_code: row.code
        for row in conn.execute(
            select(security_code_history.c.old_code, security_code_history.c.code).where(
                security_code_history.c.old_code.in_(codes)
            )
        )
    }
    current = [code for code in codes if code not in successors]
    if not current:
        return {}, successors
    s = securities.c
    rows = conn.execute(
        select(s.code, s.name, s.type, s.listing_status, s.master_as_of).where(s.code.in_(current))
    ).all()
    # Keep the master bootstrap checks used by profile().
    if any(row.listing_status is None for row in rows) or (
        any(row.master_as_of is None for row in rows) and len(conn.execute(_MASTER_DATE).all()) != 3
    ):
        raise AppError(
            ErrorCode.INTERNAL_ERROR, details={"issue": "security_master_bootstrap_required"}
        )
    return {row.code: SecurityIdentity(row.code, row.name, row.type) for row in rows}, successors


def unavailable_reason(
    identity: SecurityIdentity | None, dataset: Dataset, *, has_licence: bool
) -> tuple[GapReason, str]:
    if identity is None:
        return GapReason.NO_SOURCE, "未找到当前证券"
    structural = dataset_gap_reason(identity.kind, dataset)
    if structural is not None:
        message = (
            "该证券类型不适用此数据集"
            if structural == GapReason.NOT_APPLICABLE
            else "该证券类型无此数据源"
        )
        return structural, message
    if not has_licence:
        return GapReason.DATA_LICENCE_UNAVAILABLE, "本人数据证书不可用"
    return GapReason.NO_SOURCE, "本人证书下此数据集尚无可用来源"
