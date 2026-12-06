"""Security dataset applicability views; public identity, no unscoped vendor data.

The four legacy market tables do not identify the fetching licence. They cannot
prove ownership and are deliberately not a source for these per-user responses.
No owned provider/cache has been wired for applicable datasets yet; expose that
source gap without fabricating a fetch, a pending job, a timestamp or market rows.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any, Literal

from sqlalchemy import Connection, select

from app.common.errors import AppError, ErrorCode
from app.db.tables.market import securities, security_code_history
from app.marketdata.security_types import GAP_KEYS, dataset_gap, dataset_gap_reason
from app.marketdata.subresource_read import SecurityIdentity
from app.master.profile import profile
from app.master.search import _MASTER_DATE
from app.schemas.enums import GapReason

Dataset = Literal["financials", "fund-flows", "factors", "announcements"]
ANNOUNCEMENT_DISCLAIMER = "公告内容以交易所及上市公司披露原文为准，本系统仅提供标题与原文链接。"


def empty_dataset(
    conn: Connection, owner: uuid.UUID, code: str, dataset: Dataset
) -> dict[str, Any]:
    """Check canonical public identity and choose the actual applicability state."""
    security = profile(conn, owner, code)
    gap = dataset_gap(security["type"], dataset)
    if gap is not None:
        message = (
            "该证券类型不适用此数据集"
            if gap["reason"] == "not_applicable"
            else "该证券类型无此数据源"
        )
    else:
        # profile checks only the caller's licence status, never another owner's.
        unavailable = any(item["reason"] == "data_licence_unavailable" for item in security["gaps"])
        gap = {
            "key": GAP_KEYS[dataset],
            "reason": "data_licence_unavailable" if unavailable else "no_source",
        }
        message = "本人数据证书不可用" if unavailable else "本人证书下此数据集尚无可用来源"
    content: dict[str, Any] = {
        "security_code": security["security_code"],
        "name": security["name"],
        "items": [],
        "sources": [],
        "data_status": "unavailable",
        "data_as_of": None,
        "gaps": [{**gap, "message": message}],
    }
    if dataset == "factors":
        # No applicable, owned factor set exists for this empty unavailable view.
        # A real set must supply its actual string version together with its items.
        content.update(
            trade_date=None, factor_set_version=None, counts={"total": 0, "by_category": {}}
        )
    elif dataset == "announcements":
        content.update(next_cursor=None, disclaimer=ANNOUNCEMENT_DISCLAIMER)
    return content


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
