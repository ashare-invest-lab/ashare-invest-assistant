"""Publish a protected daily receipt for the local TDX client cache."""

import fcntl
import hashlib
import json
import os
import stat
import struct
import tempfile
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")
OPEN = time(17)
FINAL_CHECK = time(17, 14)
CUTOFF = time(17, 15)
EXPIRES = time(17, 30)
FRAME_BYTES = 29
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def protected_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("unprotected output directory")


def read_observation(path: Path) -> dict | None:
    try:
        descriptor = os.open(path, READ_FLAGS)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o444:
            raise ValueError("unprotected observation")
        if info.st_size > 8192:
            raise ValueError("oversize observation")
        return json.loads(stream.read(8193))


def publish_json(path: Path, payload: dict) -> None:
    present = read_observation(path)
    if present is not None:
        if present != payload:
            raise ValueError("conflicting publication for trade date")
        return
    with tempfile.NamedTemporaryFile(dir=path.parent) as stream:
        stream.write((json.dumps(payload, sort_keys=True) + "\n").encode())
        stream.flush()
        os.fchmod(stream.fileno(), 0o444)
        os.fsync(stream.fileno())
        os.link(stream.name, path)


def stage_snapshot(source: Path, target) -> dict:
    with os.fdopen(os.open(source, READ_FLAGS), "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("source is not a regular file")
        size = stream.read(4)
        if len(size) != 4:
            raise ValueError("source header incomplete")
        (records,) = struct.unpack("<I", size)
        target.write(size)
        digest = hashlib.sha256(size)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            target.write(chunk)
            digest.update(chunk)
        after = os.fstat(stream.fileno())
    identity = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    if any(getattr(after, name) != getattr(before, name) for name in identity):
        raise ValueError("source changed while reading")
    if records == 0 or target.tell() != before.st_size or before.st_size != 4 + FRAME_BYTES * records:
        raise ValueError("source frame length mismatch")
    return {
        "sha256": digest.hexdigest(),
        "bytes": before.st_size,
        "declared_records": records,
        "file_mtime": datetime.fromtimestamp(before.st_mtime, BEIJING).isoformat(),
    }


def publish(now, source: Path, calendar: Path, receipts: Path, snapshots: Path) -> str:
    started = now()
    today = started.date()
    if not OPEN <= started.time() < CUTOFF:
        return "outside_collection_window"
    dates = json.loads(calendar.read_text(encoding="utf-8"))
    if not date.fromisoformat(dates["coverage_start"]) <= today <= date.fromisoformat(dates["coverage_end"]):
        raise ValueError("calendar has no coverage for today")
    open_dates = sorted(date.fromisoformat(day) for day in dates["open_days"])
    if today not in open_dates:
        return "market_closed"
    i = open_dates.index(today)
    previous = open_dates[i - 1] if i else None

    protected_directory(receipts)
    protected_directory(snapshots)
    with os.fdopen(os.open(receipts / ".publish.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        proof_path = receipts / f"{today}.json"
        if read_observation(proof_path) is not None:
            return "already_published"
        with tempfile.NamedTemporaryFile(dir=snapshots) as staged:
            source_meta = stage_snapshot(source, staged)
            observed = now()
            if observed.date() != today or observed.time() >= CUTOFF:
                return "outside_collection_window"
            current_mtime = datetime.fromisoformat(source_meta["file_mtime"])
            if current_mtime.date() != today or current_mtime > observed:
                return "source_not_updated"
            prior = read_observation(receipts / f"observation-{previous}.json") if previous else None
            prior_mtime = datetime.fromisoformat(prior["file_mtime"]) if prior else None
            changed = (prior_mtime is not None and prior_mtime.date() == previous
                       and current_mtime > prior_mtime and source_meta["sha256"] != prior["sha256"])
            observation_path = receipts / f"observation-{today}.json"
            if not changed:
                if observed.time() >= FINAL_CHECK:
                    publish_json(observation_path, source_meta)
                return "source_not_updated"

            staged.flush()
            os.fchmod(staged.fileno(), 0o444)
            os.fsync(staged.fileno())
            snapshot = snapshots / f"{today}.gbbq"
            try:
                os.link(staged.name, snapshot)
            except FileExistsError:
                with os.fdopen(os.open(snapshot, READ_FLAGS), "rb") as existing:
                    if hashlib.file_digest(existing, "sha256").hexdigest() != source_meta["sha256"]:
                        raise ValueError("conflicting snapshot for trade date")
            publish_json(observation_path, source_meta)
            generated = now()
            if generated.date() != today or generated.time() >= CUTOFF:
                return "outside_collection_window"
            publish_json(proof_path, {
                "kind": "tdx_gbbq.source_attestation",
                "source": "tdx_gbbq",
                "basis": "client_corroboration",
                "trade_date": today.isoformat(),
                **source_meta,
                "changed_since_prior_trading_day": True,
                "generated_at": generated.isoformat(),
                "not_before": datetime.combine(today, CUTOFF, BEIJING).isoformat(),
                "expires_at": datetime.combine(today, EXPIRES, BEIJING).isoformat(),
            })
            return "published"


if __name__ == "__main__":
    try:
        result = publish(
            lambda: datetime.now(BEIJING),
            Path("/input/gbbq"),
            Path("/input/calendar.json"),
            Path("/publish/receipts"),
            Path("/publish/snapshots"),
        )
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit("s2_tdx_client: source_not_updated (source or output validation failed)") from None
    print(f"s2_tdx_client: {result}")
