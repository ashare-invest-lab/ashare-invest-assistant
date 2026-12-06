"""Validate, then publish complete public exchange responses to the worker inbox."""

from __future__ import annotations

import base64
import datetime as dt
import fcntl
import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path

from app.master import roster_delivery as delivery
from app.master import sources
from app.master.public_sources import snapshot_time

Clock = Callable[[], dt.datetime]


def _download(
    source: str, day: dt.date, get: sources.PublicGet,
) -> tuple[dict[str, bytes], dict[str, bytes]]:
    budget = delivery.MAX_DELIVERY_BYTES * 3 // 4

    def read(url: str, *, data: dict[str, str] | None = None, referer: str = "") -> bytes:
        nonlocal budget
        # Request the reviewed single-page SSE size; the receipt keeps the consumer's IDs.
        if url.startswith(sources.SSE_QUERY + "?"):
            url = url.replace("pageHelp.pageSize=10000", "pageHelp.pageSize=2000")
        if url in {sources.BSE_LIST_URL, delivery.BJ_STATS}:
            referer = "https://www.bse.cn/index.html"
        raw = get(url, data=data, referer=referer)
        budget -= len(raw)
        if budget < 0:
            raise sources.FetchError("oversized official delivery")
        return raw

    parts = {p.url: p.body for p in sources.source_parts(source, read)}
    proof: dict[str, bytes] = {}
    if source == "sse_list":
        b = sources.sse_list_url("2")
        stats = delivery.sse_stats_url(day)
        proof[b] = read(b, referer=sources.SSE_REFERER)
        proof[stats] = read(stats + "&type=inParams", referer=sources.SSE_REFERER)
    elif source == "szse_list":
        stats = delivery.sz_stats_url(day)
        proof[stats] = read(stats)
    elif source == "bse_list":
        proof[delivery.bj_stats_url(day)] = read(
            delivery.BJ_STATS, data={"HQJSRQ": day.strftime("%Y%m%d")},
        )
    return parts, proof


def _entries(parts: dict[str, bytes]) -> list[dict[str, str]]:
    return [
        {"url": url, "b64": base64.b64encode(raw).decode("ascii"),
         "sha256": hashlib.sha256(raw).hexdigest()}
        for url, raw in sorted(parts.items())
    ]


def _write(path: Path, body: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as temp:
        staging = Path(temp.name)
        try:
            temp.write(body)
            temp.flush()
            os.fchmod(temp.fileno(), 0o640)
            os.fsync(temp.fileno())
            # All publishers hold the date-directory lock. The worker only opens final names.
            os.replace(staging, path)
        finally:
            staging.unlink(missing_ok=True)


def _publish(
    directory: Path, source: str, day: dt.date,
    now: Clock, get: Callable[[], sources.PublicGet],
) -> str:
    path = directory / f"{source}.json"
    if os.path.lexists(path):
        old = delivery.fetcher(directory.parent.parent, day, now())(source)
        return "existing" if old.parts is not None else "existing_unverified"
    try:
        parts, proof = _download(source, day, get())
        received = now()
    except Exception as exc:  # noqa: BLE001  Isolate one exchange's HTTP failure.
        return f"fetch_failed:{type(exc).__name__}"
    if received.utcoffset() is None or received < snapshot_time(day):
        return "invalid_receipt_time"
    try:
        delivery._verify(source, parts, proof, day)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return "unverified"
    body = json.dumps({
        "format": "aia-exchange-roster/1", "source": source,
        "trade_date": day.isoformat(), "received_at": received.isoformat(),
        "parts": _entries(parts), "proof": _entries(proof),
    }, separators=(",", ":")).encode()
    if len(body) > delivery.MAX_DELIVERY_BYTES:
        return "unverified"
    try:
        _write(path, body)
    except OSError:
        return "write_failed"
    return "published"


def publish(
    root: Path, day: dt.date, *, now: Clock, get: Callable[[], sources.PublicGet],
) -> dict[str, str]:
    directory = delivery.inbox(root, day)
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        result = {source: _publish(directory, source, day, now, get) for source in delivery.DAILY}
        os.fsync(fd)
        return result
    finally:
        os.close(fd)
