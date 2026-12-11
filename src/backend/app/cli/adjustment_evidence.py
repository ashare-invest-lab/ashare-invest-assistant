"""Capture one authorized Mairui adjustment sample set under the ingest identity."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import stat
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import NoReturn
from uuid import UUID

from sqlalchemy import Engine

from app.config import Settings
from app.db.engine import engine_for
from app.ingest import adjustment_sources as sources
from app.ingest import egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import _approved_owners, daily_universe
from app.workers import ingest

RECEIPT_DIR = Path("/run/aia/receipts")
CAPTURE_DIR = Path("/run/aia/state/s2-mairui-evidence-1210")
MAX_CALLS = 3
START = dt.date(2019, 1, 1)
END = dt.date(2026, 12, 10)
ROLES = {"dividend": "jnfh", "zero_dividend": "jnfh", "history": "d/b"}
JNFH_DATES = frozenset({"sdate", "cdate", "rdate", "edate", "hdate"})
JNFH_NUMBERS = frozenset({"give", "change", "send"})
HISTORY_NUMBERS = frozenset({"o", "h", "l", "c", "pc", "v", "a", "sf", "zf", "zd", "zde", "hs"})
JNFH_FIELDS = JNFH_DATES | JNFH_NUMBERS | {"dm", "code", "mc", "name", "line"}
HISTORY_FIELDS = HISTORY_NUMBERS | {"dm", "code", "t"}
NULLS = {
    None: "null",
    "": "empty_string",
    "--": "double_dash",
    "-": "dash",
    "null": "null_string",
    "None": "none_string",
    "N/A": "na_string",
}
NUMBER = re.compile(r"[-+]?[0-9]+(?:\.[0-9]+)?")
DATE = re.compile(r"(?:[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2})")


class CaptureRefusedError(ValueError):
    """Fixed diagnostic token safe for stdout."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse diagnostics can include raw values and unrecognized arguments.
        self.exit(2, "refused=cli_arguments_invalid\n")


@dataclass(frozen=True)
class Scope:
    owner: UUID
    licence: UUID
    not_before: dt.datetime
    expires_at: dt.datetime
    samples: tuple[tuple[str, str], ...]


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _scope(path: Path, limit: int) -> Scope:
    if not 1 <= limit <= MAX_CALLS:
        raise CaptureRefusedError("call_cap_exceeded")
    try:
        if path.parent != RECEIPT_DIR or path.parent.resolve() != path.parent:
            raise ValueError
        parent = path.parent.stat()
        if parent.st_uid not in {0, os.geteuid()} or parent.st_mode & 0o022:
            raise ValueError
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid not in {0, os.geteuid()}
                or stat.S_IMODE(info.st_mode) != 0o400
                or not 0 < info.st_size <= 4096
            ):
                raise ValueError
            content = stream.read(4097)
        if len(content) > 4096:
            raise ValueError
        doc = json.loads(content, object_pairs_hook=_unique_object)
        if set(doc) != {"kind", "owner", "licence", "not_before", "expires_at", "samples"}:
            raise ValueError
        if doc["kind"] != "s2_mairui_evidence_1210":
            raise ValueError
        samples = doc["samples"]
        if not isinstance(samples, dict) or not samples.keys() <= ROLES.keys() or not samples:
            raise ValueError
        if len(samples) > limit:
            raise CaptureRefusedError("call_cap_exceeded")
        if not all(
            isinstance(code, str) and sources.SH_SZ_CODE.fullmatch(code)
            for code in samples.values()
        ):
            raise ValueError
        if len({code[:6] for code in samples.values()}) != len(samples):
            raise CaptureRefusedError("duplicate_sample")
        scope = Scope(
            UUID(doc["owner"]),
            UUID(doc["licence"]),
            dt.datetime.fromisoformat(doc["not_before"]),
            dt.datetime.fromisoformat(doc["expires_at"]),
            tuple((role, samples[role]) for role in ROLES if role in samples),
        )
        if (
            scope.not_before.utcoffset() is None
            or scope.expires_at.utcoffset() is None
            or scope.not_before >= scope.expires_at
        ):
            raise ValueError
        return scope
    except CaptureRefusedError:
        raise
    except (OSError, RuntimeError, TypeError, ValueError, AttributeError):
        raise CaptureRefusedError("sample_file_invalid") from None


@contextmanager
def _capture_directory() -> Iterator[int]:
    if CAPTURE_DIR.resolve() != CAPTURE_DIR:
        raise CaptureRefusedError("capture_directory_unavailable")
    directory = os.open(CAPTURE_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise CaptureRefusedError("capture_directory_unavailable")
        yield directory
    finally:
        os.close(directory)


def _write_once(directory: int, name: str, content: bytes) -> None:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(directory)


def _date(value: object) -> dt.date | None:
    text = str(value) if type(value) is int else value
    if not isinstance(text, str) or DATE.fullmatch(text) is None:
        return None
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        return None


def _places(value: object) -> int | None:
    if isinstance(value, str) and NUMBER.fullmatch(value):
        return len(value.partition(".")[2])
    if isinstance(value, Decimal) and value.is_finite():
        return max(0, -int(value.as_tuple().exponent))
    return 0 if type(value) is int else None


def _summary(reply: egress.EgressResult, role: str, preserved: bool) -> dict[str, object]:
    kind = ROLES[role]
    allowed = JNFH_FIELDS if kind == "jnfh" else HISTORY_FIELDS
    dates = JNFH_DATES if kind == "jnfh" else {"t"}
    numerics = JNFH_NUMBERS if kind == "jnfh" else HISTORY_NUMBERS
    body = reply.body
    summary: dict[str, object] = {
        "sample": role,
        "http_status": reply.status or None,
        "raw_preserved": preserved,
    }
    if reply.status != 200 or reply.signal != Signal.OK:
        return summary | {"result": "upstream_failed"}
    if not isinstance(body, list) or not all(isinstance(row, dict) for row in body):
        return summary | {"result": "invalid_payload"}
    fields: set[str] = set()
    observed: list[dt.date] = []
    nulls: Counter[str] = Counter()
    places: dict[str, Counter[int]] = {}
    for row in body:
        fields.update(row)
        for name in allowed & row.keys():
            value = row[name]
            if (value is None or isinstance(value, str)) and value in NULLS:
                nulls[NULLS[value]] += 1
            elif name in dates and (day := _date(value)) is not None:
                observed.append(day)
            elif name in numerics and (count := _places(value)) is not None:
                places.setdefault(name, Counter())[count] += 1
    return summary | {
        "result": "sampled",
        "fields": sorted(fields & allowed),
        "unlisted_field_count": len(fields - allowed),
        "row_count": len(body),
        "date_span": [min(observed).isoformat(), max(observed).isoformat()] if observed else None,
        "null_spellings": dict(nulls),
        "decimal_places": {field: dict(counts) for field, counts in places.items()},
    }


def _capture(
    engine: Engine,
    core: IngestCore,
    path: Path,
    limit: int,
    scope: Scope,
    directory: int,
    clock: Callable[[], dt.datetime],
) -> int:
    def authorize() -> None:
        now = clock()
        if not scope.not_before <= now < scope.expires_at or _scope(path, limit) != scope:
            raise CaptureRefusedError("sample_authorization_unavailable")
        with engine.connect() as conn:
            if scope.owner not in _approved_owners(conn) or not wanted <= set(
                daily_universe(conn, scope.owner, now.astimezone(BEIJING).date())
            ):
                raise CaptureRefusedError("sample_scope_mismatch")

    wanted = {code for _, code in scope.samples}
    authorize()
    attempts = 0

    def begin_attempt() -> None:
        nonlocal attempts
        if attempts == 0:
            try:
                _write_once(directory, "attempted", b"one-shot sample set reserved\n")
            except FileExistsError:
                raise CaptureRefusedError("already_attempted") from None
            except OSError:
                raise CaptureRefusedError("attempt_record_unavailable") from None
        attempts += 1

    failed = False
    for role, code in scope.samples:
        raw: bytes | None = None

        def receive(body: bytes) -> None:
            nonlocal raw
            raw = body

        source = sources.MairuiAdjustmentSource(
            engine,
            core,
            scope.owner,
            scope.licence,
            clock,
            authorize,
            begin_attempt,
            receive,
            scope.expires_at,
        )
        try:
            reply = (
                source.jnfh(code)
                if ROLES[role] == "jnfh"
                else source.hs_history_db(code, START, END)
            )
        except Exception as exc:
            if raw is not None:
                _write_once(directory, f"{role}.body", raw)
            status = getattr(exc, "http_status", None)
            print(
                json.dumps(
                    {
                        "sample": role,
                        "attempts": attempts,
                        "http_status": status
                        if type(status) is int and 100 <= status <= 599
                        else None,
                        "raw_preserved": raw is not None,
                    }
                )
            )
            raise
        if raw is not None:
            _write_once(directory, f"{role}.body", raw)
        summary = _summary(reply, role, raw is not None) | {"attempts": attempts}
        print(json.dumps(summary, sort_keys=True))
        if summary["result"] != "sampled" or raw is None:
            failed = True
    return int(failed)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def main(argv: list[str] | None = None) -> int:
    parser = _ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--samples", type=Path, required=True)
    parser.add_argument("--max-calls", type=int, default=MAX_CALLS)
    args = parser.parse_args(argv)
    try:
        scope = _scope(args.samples, args.max_calls)
        sources.check_stop()
        config = Settings(_env_file=None)
        if (
            config.database_url is None
            or config.daily_bars_source != "mairui"
            or ingest.legacy_licence_present()
            or ingest.master_key_present()
        ):
            raise CaptureRefusedError("ingest_environment_unavailable")
        with _capture_directory() as directory:
            egress.install_guard()
            engine = engine_for(config.database_url.get_secret_value(), profile="ingest")
            core = IngestCore(cfg=config.business.ingest.licences, engine=engine)
            return _capture(
                engine,
                core,
                args.samples,
                args.max_calls,
                scope,
                directory,
                _now,
            )
    except CaptureRefusedError as exc:
        print(f"refused={exc}")
    except egress.EgressDenied as exc:
        print(f"refused={exc.code}")
    except Exception:  # noqa: BLE001 - never print vault, SQL, file or upstream exception details
        print("refused=adjustment_evidence_failed")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
