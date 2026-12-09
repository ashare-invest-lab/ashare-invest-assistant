"""TB86 直连探针已退役。保留离线账本预检和公告证据核验。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from probes.tb86_offline import (
    COUNTER,
    STOP,
    TEMP_SECRET,
    HaltError,
    validate_state,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE / "results/T-B86"
NOTICES = {
    "cash_600519": (
        "",  # No reviewed official 600519 notice URL; do not substitute another issuer.
        ("600519",),
    ),
    "bonus_301310": (
        "https://disc.static.szse.cn/download/disc/disk03/finalpage/2026-05-13/be86e959-b7d9-4a20-94cb-47d547845a91.PDF",
        ("301310", "2026年5月19"),
    ),
    "suspension_300451": (
        "https://disc.static.szse.cn/disc/disk03/finalpage/2025-11-10/e477880b-8a08-474a-afe6-045b0a0a7fc6.PDF",
        ("300451", "2025年11月10"),
    ),
}


def inspect_counter(path: Path) -> dict[str, Any]:
    if os.name != "posix":
        raise HaltError("posix_lock_unavailable")
    import fcntl

    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            raise HaltError("counter_permissions_invalid")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return validate_state(json.loads(os.read(fd, 131073)))
    finally:
        os.close(fd)


def validate_notices(root: Path) -> None:
    manifest = json.loads((root / "official/manifest.json").read_text())
    if not isinstance(manifest, list) or len(manifest) != len(NOTICES):
        raise HaltError("official_notice_evidence_incomplete")
    rows = {r["id"]: r for r in manifest}
    if set(rows) != set(NOTICES):
        raise HaltError("official_notice_evidence_incomplete")
    for identifier, (url, tokens) in NOTICES.items():
        if not url:
            candidate = urlsplit(rows[identifier]["url"])
            if (
                candidate.scheme != "https"
                or candidate.hostname != "static.sse.com.cn"
                or not candidate.path.startswith("/disclosure/listedinfo/announcement/")
                or "600519" not in candidate.path
                or not candidate.path.lower().endswith(".pdf")
                or candidate.query
                or candidate.fragment
                or candidate.username
            ):
                raise HaltError("cash_official_notice_url_unverified")
            url = rows[identifier]["url"]
        path = root / "official" / (identifier + ".pdf")
        raw = path.read_bytes()
        row = rows[identifier]
        if (
            row["url"] != url
            or row["http_status"] != 200
            or row["sha256"] != hashlib.sha256(raw).hexdigest()
            or not raw.startswith(b"%PDF-")
        ):
            raise HaltError("official_notice_provenance_invalid")
        text = subprocess.run(  # noqa: S603 - fixed executable, fixed public-evidence filename
            ["/usr/bin/pdftotext", str(path), "-"], capture_output=True, check=True, timeout=20
        ).stdout.decode("utf-8")
        compact = "".join(unicodedata.normalize("NFKC", text).split())
        if any(token not in compact for token in tokens):
            raise HaltError("official_notice_facts_unverified")
        if identifier == "cash_600519":
            # Read the announcement's A-share record-date / last-trade / ex-date row;
            # never confuse registration day with ex-date from a search snippet.
            match = re.search(r"A股(2026/6/\d{1,2})[-－](2026/6/\d{1,2})", compact)
            if match is None or match[2] not in {"2026/6/25", "2026/6/26"}:
                raise HaltError("cash_ex_date_not_verified_in_small_window")


class SingleConnection:
    def __init__(self) -> None:
        raise HaltError("retired_use_formal_ingest")

    def connect(self) -> None:
        raise HaltError("retired_use_formal_ingest")


def execute(
    *,
    counter: Path = COUNTER,
    stop: Path = STOP,
    secret_path: Path = TEMP_SECRET,
    root: Path = ROOT,
) -> dict[str, Any]:
    return {
        "task": "T-B86",
        "outcome": "retired_use_formal_ingest",
        "new_reserved_calls": 0,
        "batch_total": None,
        "temporary_secret_created": False,
        "temporary_secret_deleted": None,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="TB86 离线预检（直连入口已退役）"
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--execute-authorized-history", action="store_true")
    modes.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--counter", type=Path, default=COUNTER)
    parser.add_argument("--secret-path", type=Path, default=TEMP_SECRET)
    args = parser.parse_args(argv)
    if args.preflight_only:
        # POSIX permissions/lock/state only. No credential access, files or HTTP requests.
        try:
            if STOP.exists():
                raise HaltError("STOP_present")
            state = inspect_counter(args.counter)
            if state["halted"]:
                raise HaltError("batch_halted")
            if args.secret_path.exists():
                raise HaltError("temporary_secret_already_exists")
            result = {
                "task": "T-B86",
                "outcome": "offline_controls_ready",
                "batch_total": state["total"],
                "new_calls": 0,
                "official_notices_checked": False,
                "credential_read": False,
            }
            code = 0
        except (HaltError, OSError, ValueError):
            result = {"task": "T-B86", "outcome": "offline_controls_not_ready", "new_calls": 0}
            code = 2
        print(json.dumps(result))
        return code
    print(json.dumps({"task": "T-B86", "outcome": "retired_use_formal_ingest", "new_calls": 0}))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
