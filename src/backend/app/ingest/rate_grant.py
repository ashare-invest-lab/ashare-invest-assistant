"""Read a scoped rate-only collection receipt from the protected operator mount."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Grant:
    owner: uuid.UUID
    licence: uuid.UUID
    cap: int
    digest: str


def read_rate_grant(
    now: dt.datetime, *, receipt: Path, requester: str, endpoint: str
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
        if set(obj) != {
            "kind",
            "endpoint",
            "user_id",
            "licence_id",
            "not_before",
            "expires_at",
            "quota_basis",
            "quota_reference",
            "max_calls_per_licence_day",
        }:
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
        return Grant(
            uuid.UUID(obj["user_id"]),
            uuid.UUID(obj["licence_id"]),
            cap,
            hashlib.sha256(raw).hexdigest(),
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return None
