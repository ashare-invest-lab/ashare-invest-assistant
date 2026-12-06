"""Read a scoped rate-only collection receipt from the protected operator mount."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Grant:
    owner: uuid.UUID
    licence: uuid.UUID
    cap: int
    digest: str
    expires_at: dt.datetime | None = field(default=None, kw_only=True, compare=False)


@dataclass(frozen=True)
class HistoryGrant(Grant):
    trade_date: dt.date
    total_cap: int
    listed_codes_sha256: str
    manual_attempts: frozenset[str]


def read_rate_grant(
    now: dt.datetime, *, receipt: Path, requester: str, endpoint: str, history: bool = False
) -> Grant | None:
    """Use the protected receipts mount. Absence or an unproved quota disables egress."""
    if receipt.parent.resolve() != receipt.parent.absolute():
        return None
    try:
        parent = receipt.parent.stat()
        if parent.st_uid != 0 or parent.st_mode & 0o022:
            return None
        fd = os.open(receipt, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o444
                or info.st_uid != 0
                or info.st_size > 8192
            ):
                return None
            raw = os.read(fd, 8193)
        finally:
            os.close(fd)
        obj = json.loads(raw)
        fields = {
            "kind",
            "endpoint",
            "user_id",
            "licence_id",
            "not_before",
            "expires_at",
            "quota_basis",
            "quota_reference",
            "max_calls_per_licence_day",
        }
        if history:
            fields |= {"trade_date", "max_calls_total", "listed_codes_sha256", "manual_attempts"}
        if not isinstance(obj, dict) or set(obj) != fields:
            return None
        cap = obj["max_calls_per_licence_day"]
        if (
            obj["kind"] != requester
            or obj["endpoint"] != endpoint
            or obj["quota_basis"] != "rate_only"
            or not isinstance(obj["quota_reference"], str)
            or not obj["quota_reference"].strip()
            or type(cap) is not int
            or cap <= 0
        ):
            return None
        start, end = (dt.datetime.fromisoformat(obj[key]) for key in ("not_before", "expires_at"))
        if not start <= now < end:
            return None
        base = (
            uuid.UUID(obj["user_id"]),
            uuid.UUID(obj["licence_id"]),
            cap,
            hashlib.sha256(raw).hexdigest(),
        )
        if history:
            total = obj["max_calls_total"]
            manual = obj["manual_attempts"]
            if (type(total) is not int or total < 1
                    or not re.fullmatch(r"[a-f0-9]{64}", obj["listed_codes_sha256"])
                    or not isinstance(manual, list)
                    or not all(re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code) for code in manual)):
                return None
            return HistoryGrant(*base, dt.date.fromisoformat(obj["trade_date"]), total,
                                obj["listed_codes_sha256"], frozenset(manual), expires_at=end)
        return Grant(*base, expires_at=end)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
