"""权息快照离线解码；映射遵循契约 §2.5、§3.4，不访问网络或数据库。"""

from __future__ import annotations

import hashlib
import os
import stat
import struct
from bisect import bisect_left
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from email.parser import BytesParser
from logging import getLogger
from os import fstat
from pathlib import Path
from typing import TypedDict
from zipfile import ZipFile

log = getLogger(__name__)
_PYTDX_PROJECTED_VERSION = "1.72"
_PYTDX_LAYOUT_SHA256 = "2cdbe88a76fd70bdb3338d1cf5e2400e16412994c8cf5e1eafbefe2dcabd2e45"


class GbbqRefused(Exception):  # noqa: N818 - 契约用语「拒绝」
    """快照整包拒绝，不返回部分事件。"""


@dataclass(frozen=True)
class GbbqEvent:
    """每股口径的除权除息事件；六位小数为契约约定（未验证）。"""

    code: str
    ex_date: date
    cash_per_share: Decimal
    rights_price: Decimal
    bonus_ratio: Decimal
    rights_ratio: Decimal
    source: str = "tdx_gbbq"


@dataclass(frozen=True)
class SkippedFrame:
    market: int
    raw_code: bytes = field(repr=False)
    raw_date: int
    category: int
    symbol: str | None
    ex_date: date | None


@dataclass(frozen=True)
class BareGbbqSnapshot:
    sha256: str
    size: int
    declared_records: int
    obtained_at: datetime
    events: tuple[GbbqEvent, ...]
    skipped: tuple[SkippedFrame, ...] | None = field(default=None, repr=False, compare=False)
    observation_only: bool = field(default=False, compare=False)


ZERO_EVENT_SKIP_WHITELIST: frozenset[int] = frozenset()


def _skipped_for_code(snapshot: BareGbbqSnapshot, code: str) -> tuple[SkippedFrame, ...]:
    if snapshot.skipped is None or any(frame.symbol is None for frame in snapshot.skipped):
        raise GbbqRefused("zero_event_skipped_unattributable")
    # Attribute by six digits even when the source market byte was corrupt.
    return tuple(frame for frame in snapshot.skipped if frame.symbol == code[:6])


def check_observation_frames(snapshot: BareGbbqSnapshot, code: str) -> None:
    if any(frame.market not in (0, 1) or frame.ex_date is None
           for frame in _skipped_for_code(snapshot, code)):
        raise GbbqRefused("zero_event_skipped_records")


def check_zero_event_frames(snapshot: BareGbbqSnapshot, code: str, start: date) -> None:
    for frame in _skipped_for_code(snapshot, code):
        if (frame.category == 5 or frame.category not in ZERO_EVENT_SKIP_WHITELIST
                or frame.market not in (0, 1)
                or frame.ex_date is None or frame.ex_date >= start):
            raise GbbqRefused("zero_event_skipped_records")


def read_gbbq_file(
    path: Path, keys: Sequence[int], *, observation_only: bool = False,
) -> BareGbbqSnapshot:
    """Read and hash the same bytes. No bare-file trailer is yet verified."""
    with path.open("rb") as stream:
        before = fstat(stream.fileno())
        content = stream.read()
        obtained_at = datetime.now(UTC)
        after = fstat(stream.fileno())
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
    ) or len(content) != before.st_size:
        raise GbbqRefused("snapshot_changed")
    if len(content) < 4:
        raise GbbqRefused("truncated_file")
    count, = struct.unpack_from("<I", content)
    size = 4 + count * 29
    if len(content) < size:
        raise GbbqRefused("truncated_file")
    if len(content) != size:
        raise GbbqRefused("unproved_frame_count")
    skipped: list[SkippedFrame] = []
    events = _decode_gbbq(content, keys, skipped, observation_only)
    return BareGbbqSnapshot(
        hashlib.sha256(content).hexdigest(), size, count, obtained_at,
        tuple(events), tuple(skipped), observation_only,
    )


def decode_gbbq(content: bytes, keys: Sequence[int]) -> list[GbbqEvent]:
    """Decode the existing S1 event stream."""
    return _decode_gbbq(content, keys, [], False)


def _symbol(raw_code: bytes) -> str | None:
    digits = raw_code.rstrip(b"\0")
    return digits.decode("ascii") if len(digits) == 6 and digits.isdigit() else None


def _record_day(raw: int) -> date | None:
    try:
        return date(raw // 10000, raw // 100 % 100, raw % 100)
    except ValueError:
        return None


def _decode_gbbq(
    content: bytes, keys: Sequence[int], skipped: list[SkippedFrame], observation_only: bool,
) -> list[GbbqEvent]:
    if len(content) < 4:
        raise GbbqRefused("truncated_file")
    (count,) = struct.unpack_from("<I", content)
    if len(content) < 4 + count * 29:
        raise GbbqRefused("truncated_file")
    if len(keys) != 1042:
        raise GbbqRefused("invalid_keys")
    result: list[GbbqEvent] = []
    seen: set[tuple[str, date]] = set()
    offset = 4
    mask = 0xFFFFFFFF
    for _ in range(count):
        clear = bytearray()
        for _ in range(3):
            left, right = struct.unpack_from("<II", content, offset)
            left ^= keys[0x44 // 4]
            for j in range(16, 0, -1):
                f = (
                    keys[0x448 // 4 + ((left >> 16) & 255)] + keys[0x48 // 4 + (left >> 24)]
                ) & mask
                f ^= keys[0x848 // 4 + ((left >> 8) & 255)]
                f = (f + keys[0xC48 // 4 + (left & 255)]) & mask
                left, right = (right ^ f ^ keys[j]) & mask, left
            clear.extend(struct.pack("<II", right ^ keys[0], left))
            offset += 8
        clear.extend(content[offset : offset + 5])
        offset += 5
        market, raw_code, exdate, category, cash, pp, bonus, rights = struct.unpack(
            "<B7sIBffff", clear
        )
        symbol = _symbol(raw_code)
        ex_date = _record_day(exdate)
        if category != 1 or market not in (0, 1) or (
            observation_only and (symbol is None or ex_date is None)
        ):
            skipped.append(SkippedFrame(market, raw_code, exdate, category, symbol, ex_date))
            continue
        if symbol is None:
            try:
                raw_code.rstrip(b"\0").decode("gbk")
            except UnicodeDecodeError as exc:
                raise GbbqRefused("invalid_code") from exc
        if ex_date is None:
            raise GbbqRefused("invalid_date")
        if symbol is None:
            raise GbbqRefused("invalid_code")
        code = symbol + (".SH" if market == 1 else ".SZ")
        if (code, ex_date) in seen:
            raise GbbqRefused("duplicate_event")
        seen.add((code, ex_date))
        values: list[Decimal] = []
        for raw, divisor in ((cash, 10), (pp, 1), (bonus, 10), (rights, 10)):
            try:
                value = (Decimal(str(raw)) / divisor).quantize(
                    Decimal("0.000001"), rounding=ROUND_HALF_UP
                )
            except InvalidOperation as exc:
                raise GbbqRefused("out_of_range") from exc
            if not value.is_finite():
                raise GbbqRefused("non_finite")
            if value.adjusted() + 1 > 14:  # 契约 Numeric(20,6) 的整数位限制。
                raise GbbqRefused("out_of_range")
            values.append(value)
        result.append(GbbqEvent(code, ex_date, values[0], values[1], values[2], values[3]))
    return result


def _project_pytdx_table(raw: bytes, package_version: str) -> bytes:
    used = 1042 * 4
    if len(raw) == used:
        if package_version == _PYTDX_PROJECTED_VERSION:
            raise GbbqRefused("pytdx_layout_changed_decide")
        return raw
    if len(raw) != 1044 * 4:
        raise GbbqRefused("invalid_keys")
    # The audited reader only addresses words 0..1041. Never adapt another layout.
    if (package_version != _PYTDX_PROJECTED_VERSION
            or hashlib.sha256(raw).hexdigest() != _PYTDX_LAYOUT_SHA256):
        raise GbbqRefused("pytdx_layout_changed_decide")
    tail = raw[used:]
    log.warning("gbbq_pytdx_projection version=%s omitted_bytes=%d omitted_sha256=%s",
                package_version, len(tail), hashlib.sha256(tail).hexdigest())
    return raw[:used]


def _installed_pytdx_version(module_path: str | None) -> str:
    if module_path is None:
        raise GbbqRefused("pytdx_layout_changed_decide")
    module = Path(module_path).resolve()
    if tuple(module.parts[-3:]) != ("pytdx", "reader", "gbbq_reader.py"):
        raise GbbqRefused("pytdx_layout_changed_decide")
    root = module.parent.parent.parent
    metadata = list(root.glob("pytdx-*.dist-info/METADATA"))
    if len(metadata) != 1:
        raise GbbqRefused("pytdx_layout_changed_decide")
    try:
        record = BytesParser().parsebytes(metadata[0].read_bytes(), headersonly=True)
    except OSError as exc:
        raise GbbqRefused("pytdx_layout_changed_decide") from exc
    installed = record.get("Version")
    if record.get("Name", "").lower() != "pytdx" or not isinstance(installed, str):
        raise GbbqRefused("pytdx_layout_changed_decide")
    return installed


def load_pytdx_keys() -> tuple[int, ...]:
    """Load the public format table at runtime, keeping the decoder shape strict."""
    try:
        from pytdx.reader import gbbq_reader  # type: ignore[import-not-found]
    except ImportError as exc:
        raise GbbqRefused("pytdx_unavailable") from exc
    try:
        raw = bytes.fromhex(gbbq_reader.GbbqReader.hexdump_keys)
    except ValueError as exc:
        raise GbbqRefused("invalid_keys") from exc
    if len(raw) not in (1042 * 4, 1044 * 4):
        raise GbbqRefused("invalid_keys")
    package_version = _installed_pytdx_version(getattr(gbbq_reader, "__file__", None))
    projected = _project_pytdx_table(raw, package_version)
    return struct.unpack("<" + "I" * (len(projected) // 4), projected)


def load_local_key_table(
    path: Path | None = None, *, verify_source: Callable[[bytes], bool] | None = None
) -> tuple[int, ...]:
    """Opt-in reader for a verified raw little-endian table, separate from S1's loader."""
    if path is None:
        configured_path = os.environ.get("TDX_GBBQ_KEY_TABLE_PATH")
        if not configured_path:
            raise GbbqRefused("local_key_table_missing")
        path = Path(configured_path)

    layout = struct.Struct("<1042I")
    safe_flags = getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        with open(path, "rb", opener=lambda name, flags: os.open(name, flags | safe_flags)) as file:
            info = fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise GbbqRefused("local_key_table_unreadable")
            if info.st_size != layout.size:
                raise GbbqRefused("invalid_keys")
            if verify_source is None:
                raise GbbqRefused("local_key_table_unverified")
            raw = file.read(layout.size + 1)
    except FileNotFoundError:
        raise GbbqRefused("local_key_table_missing") from None
    except (OSError, ValueError):
        raise GbbqRefused("local_key_table_unreadable") from None
    if len(raw) != layout.size:
        raise GbbqRefused("invalid_keys")

    # Check independent evidence against the exact bytes just read.
    try:
        verified = verify_source(raw)
    except Exception:  # noqa: BLE001 - verifier diagnostics may contain private data
        verified = False
    if verified is not True:
        raise GbbqRefused("local_key_table_unverified")
    return layout.unpack(raw)


def read_gbbq_zip(
    path: Path, expected_sha256: str, keys: Sequence[int]
) -> tuple[str, list[GbbqEvent]]:
    """先校验完整 zip 的 SHA256，再读取 gbbq 成员；不接受部分结果。"""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
        actual = digest.hexdigest()
        if actual != expected_sha256:
            raise GbbqRefused("sha256_mismatch")
        stream.seek(0)
        with ZipFile(stream) as archive:
            try:
                content = archive.read("gbbq")
            except KeyError as exc:
                raise GbbqRefused("missing_gbbq") from exc
    return actual, decode_gbbq(content, keys)


def ref_price(
    pc_raw: Decimal, cash: Decimal, rights_price: Decimal, bonus: Decimal, rights: Decimal
) -> Decimal:
    """契约 §2.5 的单次除权参考价；调用方负责选择前收和适用事件。"""
    return (pc_raw - cash + rights_price * rights) / (1 + bonus + rights)


class AdjustmentEvent(TypedDict):
    code: str
    ex_date: date
    snapshot_sha256: str
    cash_per_share: Decimal
    rights_price: Decimal
    bonus_ratio: Decimal
    rights_ratio: Decimal


@dataclass(frozen=True)
class AdjustFactorsResult:
    snapshot_sha256: str
    factors: dict[date, Decimal | None]
    issues: tuple[str, ...]


def compute_adjust_factors(
    *,
    code: str,
    trade_dates: Sequence[date],
    raw_closes: Mapping[date, Decimal],
    events: Sequence[AdjustmentEvent],
    snapshot_sha256: str,
) -> AdjustFactorsResult:
    """§2.5：单快照后复权连乘；trade_dates 须包含完整交易日历。

    前收只取事件前一交易日，缺行不退回更早收盘。无效事件不参与乘积，
    但使当日及后续累计因子不可用；继续检查后续事件并逐条报告缺口。
    不读取行情源的 pre_close，不访问网络或数据库。
    """
    if not snapshot_sha256:
        raise ValueError("snapshot_sha256 is required")
    days = sorted(set(trade_dates))
    if code.endswith(".BJ"):
        return AdjustFactorsResult(snapshot_sha256, dict.fromkeys(days), ("adjust_factor_missing",))
    selected = sorted(
        (
            event
            for event in events
            if days
            and event["ex_date"] <= days[-1]
            and event["code"] == code
            and event["snapshot_sha256"] == snapshot_sha256
        ),
        key=lambda event: event["ex_date"],
    )
    if len({event["ex_date"] for event in selected}) != len(selected):
        raise ValueError("duplicate_event")
    factors: dict[date, Decimal | None] = {}
    issues: list[str] = []
    product = Decimal(1)
    event_index = 0
    missing = False
    for day in days:
        while event_index < len(selected) and selected[event_index]["ex_date"] <= day:
            event = selected[event_index]
            event_index += 1
            previous_index = bisect_left(days, event["ex_date"]) - 1
            pc_raw = raw_closes.get(days[previous_index]) if previous_index >= 0 else None
            reference: Decimal | None = None
            values = [
                event["cash_per_share"],
                event["rights_price"],
                event["bonus_ratio"],
                event["rights_ratio"],
            ]
            if (
                pc_raw is not None
                and pc_raw.is_finite()
                and pc_raw > 0
                and all(value.is_finite() for value in values)
                and 1 + event["bonus_ratio"] + event["rights_ratio"] > 0
            ):
                reference = ref_price(pc_raw, *values)
            if pc_raw is None or reference is None or not reference.is_finite() or reference <= 0:
                issues.append(f"adjust_factor_missing:{event['ex_date'].isoformat()}")
                missing = True
            else:
                product *= pc_raw / reference
        factors[day] = None if missing else product
    return AdjustFactorsResult(snapshot_sha256, factors, tuple(issues))
