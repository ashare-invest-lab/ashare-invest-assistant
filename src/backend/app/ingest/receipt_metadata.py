"""回执到期告警（G12-ALERT-1209）：回执元数据投影到 Redis，供 ``/admin/ingest/status`` 聚合。

ingest 维护轮在主心跳写入成功后调用 :func:`publish`：受限读取六个数据域的回执，
只取时间与额度，写成一份带 TTL 的 JSON 数组。api 在
:func:`app.licences.ingest_status.build` 里调用 :func:`receipt_alerts` 读取该数组，
生成 ``receipt.*`` 告警。两端共用开关 ``Settings.ingest_receipt_alerts_enabled``，默认关闭；
关闭时 ingest 不读回执、不写投影，api 不读投影。

投影、告警和日志里只有数据域、kind、两个时间、额度、观测时刻和状态。回执里的标识与
引用、原文、候选文件名和异常文本都不输出；F7 的文件名绑定只得出布尔结果。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import stat
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import redis

from app.auth.service import now_utc
from app.config import Settings
from app.ingest.benchmark_close import DAILY_CAP, ROOT
from app.ingest.benchmark_close import KIND as BENCHMARK_KIND
from app.ingest.benchmark_close import PREFIX as BENCHMARK_PREFIX
from app.ingest.benchmark_close import SCOPE as BENCHMARK_SCOPE
from app.ingest.daily_bars import AUTHORIZATION as DAILY_BARS_AUTHORIZATION
from app.ingest.daily_bars import KIND as DAILY_BARS_KIND
from app.ingest.personal_minute_close import (
    ENDPOINT,
    LISTED_RECEIPT,
    LISTED_REQUESTER,
    RECEIPT,
    REQUESTER,
)
from app.ingest.sector_close import RECEIPT as SECTOR_RECEIPT
from app.ingest.sector_close import REQUESTER as SECTOR_REQUESTER
from app.ingest.sector_close import SCOPE as SECTOR_SCOPE
from app.marketdata.sector_fund_flows import ENDPOINTS
from app.master.daily_delivery import AUTHORIZATION as MASTER_AUTHORIZATION
from app.master.daily_delivery import KIND as MASTER_KIND
from app.master.daily_delivery import live_budget_issue

logger = logging.getLogger(__name__)

#: Redis 里的投影键；值是完整 JSON 数组，ingest 每个维护轮原子替换一次。
PROJECTION_KEY: Final = "ingest:receipt_metadata:v1"
#: 每行恰有的七个字段，也是输出顺序。
ROW_FIELDS: Final = ("domain", "kind", "not_before", "expires_at", "cap", "observed_at", "state")
STATES: Final = ("ok", "missing", "invalid")
#: 与回执读方相同的文件上限；多读一字节用来发现超限。
MAX_BYTES: Final = 8192
#: 提前量：3 个连续自然日。
WINDOW: Final = dt.timedelta(days=3)
#: 投影写失败时只记这一个固定事件，不带任何取值或异常文本。
PUBLISH_FAILED: Final = "receipt_metadata_publish_failed"

BUDGET_SUFFIX: Final = "。证券主数据名单采集仍受预算闩限制"
ALERT_ORDER: Final[tuple[tuple[str, str, str], ...]] = (
    ("receipt.expiring", "warning", "{domain}回执即将到期"),
    ("receipt.expired", "critical", "{domain}回执已到期"),
    ("receipt.missing", "warning", "{domain}缺少所需回执"),
    ("receipt.metadata_unavailable", "warning", "{domain}回执元数据不可用"),
)
PROJECTION_UNAVAILABLE: Final = {
    "level": "warning",
    "key": "receipt.metadata_unavailable",
    "message": "回执元数据投影不可用",
}

#: F1、F2 的精确键集，同 ``_parse_daily_bars_grant`` 与 ``read_grant``。
_AUTHORIZATION_FIELDS: Final = frozenset(
    {"kind", "user_id", "licence_id", "receipt_id", "not_before", "expires_at"}
)
#: F4、F5、F7、F9 普通分支的精确键集，同 ``read_rate_grant``（没有 receipt_id）。
_GRANT_FIELDS: Final = frozenset(
    {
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
)
_DIRECTORY_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
_ENTRY_FLAGS: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
#: 一份回执读不出来、解析不了或字段取值不成形时的异常；都记 ``invalid``。
_UNREADABLE: Final[tuple[type[BaseException], ...]] = (
    OSError,
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    RecursionError,
)


@dataclass(frozen=True)
class Domain:
    """固定域表的一行。``name`` 是受信目录里的文件名；``enumerated`` 的域（F7）改为逐份枚举候选。"""

    domain: str
    label: str
    kind: str
    name: str
    endpoint: str | None
    fields: frozenset[str]
    uuid_fields: tuple[str, ...]
    exact_cap: int | None
    max_cap: int | None
    enumerated: bool = False


def _authorization(domain: str, label: str, kind: str, name: str) -> Domain:
    """F1、F2：三段 UUID 的授权回执，没有额度和端点。"""
    return Domain(
        domain,
        label,
        kind,
        name,
        None,
        _AUTHORIZATION_FIELDS,
        ("user_id", "licence_id", "receipt_id"),
        None,
        None,
    )


def _grant(domain: str, label: str, kind: str, name: str, endpoint: str) -> Domain:
    """F4、F5、F9：速率回执，额度为正整数，F9 另有上限。"""
    return Domain(
        domain, label, kind, name, endpoint, _GRANT_FIELDS, ("user_id", "licence_id"), None, None
    )


#: 固定顺序 F1、F2、F4、F5、F7、F9；文件、kind、端点和额度规则取各自采集器的常量。
DOMAINS: Final[tuple[Domain, ...]] = (
    _authorization("daily-bars", "日线", DAILY_BARS_KIND, DAILY_BARS_AUTHORIZATION.name),
    _authorization(
        "security-master-list", "证券主数据名单", MASTER_KIND, MASTER_AUTHORIZATION.name
    ),
    _grant("personal-close-minute", "个人收盘分时", REQUESTER, RECEIPT.name, ENDPOINT),
    _grant("listed-close-minute", "名单当日分时", LISTED_REQUESTER, LISTED_RECEIPT.name, ENDPOINT),
    Domain(
        "index-benchmark-close",
        "六指数",
        BENCHMARK_KIND,
        "",
        BENCHMARK_SCOPE,
        _GRANT_FIELDS,
        ("user_id", "licence_id"),
        DAILY_CAP,
        None,
        True,
    ),
    Domain(
        "sector-close",
        "板块资金",
        SECTOR_REQUESTER,
        SECTOR_RECEIPT.name,
        SECTOR_SCOPE,
        _GRANT_FIELDS,
        ("user_id", "licence_id"),
        None,
        len(ENDPOINTS),
    ),
)
DOMAIN_BY_NAME: Final[dict[str, Domain]] = {item.domain: item for item in DOMAINS}


# ---------------------------------------------------------------- ingest 写侧：受限读取与投影


def _enabled(settings: Settings) -> bool:
    """两端共用的开关，默认关闭。没有这个字段的旧设置对象按关闭处理。"""
    return bool(getattr(settings, "ingest_receipt_alerts_enabled", False))


@contextmanager
def _trusted_directory(root: Path) -> Iterator[int]:
    """逐级以描述符钉住路径分量，任何一级是符号链接都拒绝。

    只返回最终目录的描述符；目录校验、枚举和相对打开都用它。最终目录须为 root 属主，
    且组和其他用户不可写。
    """
    if os.name != "posix" or not root.is_absolute() or ".." in root.parts:
        raise OSError
    with ExitStack() as stack:
        directory = os.open("/", _DIRECTORY_FLAGS)
        stack.callback(os.close, directory)
        for name in root.parts[1:]:
            parent = directory
            before = os.stat(name, dir_fd=parent, follow_symlinks=False)
            directory = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)
            stack.callback(os.close, directory)
            if not os.path.samestat(before, os.fstat(directory)):
                raise OSError
        actual = os.fstat(directory)
        if actual.st_uid != 0 or actual.st_mode & 0o022:
            raise OSError
        yield directory


def entry_missing(directory: int, name: str) -> bool:
    """固定文件的初查：确实不存在才是缺件；符号链接等其它状态交给打开一步判定。"""
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return True
    return False


def list_candidates(directory: int) -> list[str]:
    """F7 在受信目录里按采集器同样的通配规则枚举候选，按文件名排序。"""
    return sorted(name for name in os.listdir(directory) if _is_candidate(name))


def _is_candidate(name: str) -> bool:
    return name.startswith(BENCHMARK_PREFIX) and name.endswith(".json")


def open_entry(directory: int, name: str) -> int:
    return os.open(name, _ENTRY_FLAGS, dir_fd=directory)


def verified(fd: int) -> bool:
    """在同一个描述符上核验：root 属主的常规文件、权限恰为 0444、大小不超限。"""
    info = os.fstat(fd)
    return bool(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and stat.S_IMODE(info.st_mode) == 0o444
        and info.st_size <= MAX_BYTES
    )


def read_content(fd: int) -> bytes:
    """最多读到上限加一字节，调用方据此拒绝超限。"""
    chunks: list[bytes] = []
    total = 0
    while total <= MAX_BYTES:
        chunk = os.read(fd, MAX_BYTES + 1 - total)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    object_: dict[str, Any] = {}
    for key, value in pairs:
        if key in object_:
            raise ValueError("duplicate key")
        object_[key] = value
    return object_


def _loads(raw: bytes | str) -> Any:  # noqa: ANN401 - the caller checks the shape
    """回执和投影都拒绝重复的 JSON 键。"""
    return json.loads(raw, object_pairs_hook=_unique_object)


def _moment(value: object) -> dt.datetime | None:
    """带时区的 ISO 8601 时刻；其它一律 None。"""
    if not isinstance(value, str):
        return None
    moment = dt.datetime.fromisoformat(value)
    if moment.tzinfo is None or moment.utcoffset() is None:
        return None
    return moment


def _quota_ok(domain: Domain, quota: object) -> bool:
    """额度须为正整数（拒绝布尔值），并满足域表的额度限制。"""
    if type(quota) is not int or quota <= 0:
        return False
    if domain.exact_cap is not None and quota != domain.exact_cap:
        return False
    return domain.max_cap is None or quota <= domain.max_cap


def _checked(domain: Domain, raw: bytes, name: str) -> dict[str, Any] | None:
    """与各域现有读方同等的内存内校验；合格返回 ``ok`` 行，否则 None。不要求回执此刻生效。"""
    try:
        receipt = _loads(raw)
        if not isinstance(receipt, dict) or set(receipt) != domain.fields:
            return None
        if receipt["kind"] != domain.kind:
            return None
        start, end = (_moment(receipt[key]) for key in ("not_before", "expires_at"))
        if start is None or end is None or not start < end:
            return None
        for field in domain.uuid_fields:
            uuid.UUID(receipt[field])
        cap = None
        if domain.endpoint is not None:
            reference = receipt["quota_reference"]
            if (
                receipt["endpoint"] != domain.endpoint
                or receipt["quota_basis"] != "rate_only"
                or not isinstance(reference, str)
                or not reference.strip()
                or not _quota_ok(domain, receipt["max_calls_per_licence_day"])
            ):
                return None
            cap = receipt["max_calls_per_licence_day"]
        if domain.enumerated and not _bound(receipt, name):
            return None
    except _UNREADABLE:
        return None
    return {
        "domain": domain.domain,
        "kind": domain.kind,
        "not_before": start,
        "expires_at": end,
        "cap": cap,
        "state": "ok",
    }


def _bound(receipt: dict[str, Any], name: str) -> bool:
    """F7：按采集器的 UUID 解析和格式化语义比对文件名。只返回布尔结果。"""
    licence = uuid.UUID(receipt["licence_id"])
    return name == f"{BENCHMARK_PREFIX}{licence}.json"


def _blank(domain: Domain, state: str) -> dict[str, Any]:
    return {
        "domain": domain.domain,
        "kind": domain.kind,
        "not_before": None,
        "expires_at": None,
        "cap": None,
        "state": state,
    }


def _entry(directory: int, domain: Domain, name: str) -> dict[str, Any]:
    """读一份候选。打开前消失、不安全、超限或校验不合格都记 ``invalid``。"""
    try:
        fd = open_entry(directory, name)
    except OSError:
        return _blank(domain, "invalid")
    try:
        safe = verified(fd)
        raw = read_content(fd) if safe else b""
    except OSError:
        # 读这一份时出错只影响这一行，不牵连其它域。
        return _blank(domain, "invalid")
    finally:
        os.close(fd)
    if not safe or len(raw) > MAX_BYTES:
        return _blank(domain, "invalid")
    checked = _checked(domain, raw, name)
    return checked if checked is not None else _blank(domain, "invalid")


def _domain_rows(directory: int, domain: Domain) -> list[dict[str, Any]]:
    if domain.enumerated:
        try:
            names = list_candidates(directory)
        except OSError:
            return [_blank(domain, "invalid")]
        if not names:
            return [_blank(domain, "missing")]
        return [_entry(directory, domain, name) for name in names]
    try:
        missing = entry_missing(directory, domain.name)
    except OSError:
        return [_blank(domain, "invalid")]
    if missing:
        return [_blank(domain, "missing")]
    return [_entry(directory, domain, domain.name)]


def observe() -> list[dict[str, Any]]:
    """读取六个数据域的回执，按固定域表产出行。目录不可读或不安全时每域各记一行 ``invalid``。"""
    try:
        with _trusted_directory(ROOT) as directory:
            return [row for domain in DOMAINS for row in _domain_rows(directory, domain)]
    except OSError:
        return [_blank(domain, "invalid") for domain in DOMAINS]


def _text(moment: dt.datetime | None) -> str | None:
    return None if moment is None else moment.astimezone(dt.UTC).isoformat()


def _wire(row: dict[str, Any], observed_at: dt.datetime) -> dict[str, Any]:
    return {
        "domain": row["domain"],
        "kind": row["kind"],
        "not_before": _text(row["not_before"]),
        "expires_at": _text(row["expires_at"]),
        "cap": row["cap"],
        "observed_at": _text(observed_at),
        "state": row["state"],
    }


def publish(client: redis.Redis, settings: Settings) -> None:
    """维护轮主心跳写入成功后调用一次；只做一次带 TTL 的 ``SET``。

    开关关闭时直接返回：不读回执、不写投影。任何失败只记固定事件，旧键保留到自然过期，
    不删键也不补写，原维护轮照常。
    """
    if not _enabled(settings):
        return
    try:
        rows = observe()
        # 收齐各行后、发布前只取一次，作为全批的观测时刻。
        observed_at = now_utc()
        value = json.dumps([_wire(row, observed_at) for row in rows], separators=(",", ":"))
        client.set(PROJECTION_KEY, value, ex=settings.business.ingest.heartbeat.ttl_s)
    except Exception:  # noqa: BLE001 - 观察失败不得打断采集维护轮，也不输出异常文本
        logger.warning(PUBLISH_FAILED)


# ---------------------------------------------------------------- api 读侧：投影校验与告警聚合


def _valid_row(row: object) -> bool:
    """七字段及类型、状态与空值、域与 kind、时间与额度。"""
    try:
        if not isinstance(row, dict) or set(row) != set(ROW_FIELDS):
            return False
        domain = DOMAIN_BY_NAME.get(row["domain"]) if isinstance(row["domain"], str) else None
        if domain is None or row["kind"] != domain.kind or row["state"] not in STATES:
            return False
        if _moment(row["observed_at"]) is None:
            return False
        if row["state"] != "ok":
            return row["not_before"] is None and row["expires_at"] is None and row["cap"] is None
        start, end = _moment(row["not_before"]), _moment(row["expires_at"])
        if start is None or end is None or not start < end:
            return False
        cap = row["cap"]
        if domain.endpoint is None:
            return cap is None
        return _quota_ok(domain, cap)
    except _UNREADABLE:
        return False


def _projection(raw: object) -> list[dict[str, Any]] | None:
    """校验整份投影：六域齐全、各域行数、全批观测时刻一致。任何不合格都返回 None。"""
    if not isinstance(raw, (bytes, str)):
        return None
    try:
        rows = _loads(raw)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(rows, list) or not rows:
        return None
    grouped: dict[str, list[dict[str, Any]]] = {item.domain: [] for item in DOMAINS}
    observed: set[dt.datetime] = set()
    for row in rows:
        if not _valid_row(row):
            return None
        grouped[row["domain"]].append(row)
        observed.add(dt.datetime.fromisoformat(row["observed_at"]))
    for item in DOMAINS:
        group = grouped[item.domain]
        if item.enumerated:
            # 要么只有一行 missing，要么至少一行且没有 missing；二者不得并存。
            missing = [row for row in group if row["state"] == "missing"]
            if not group or (missing and len(group) != 1):
                return None
        elif len(group) != 1:
            return None
    if len(observed) != 1:
        return None
    return [dict(row) for row in rows]


def _fresh(rows: list[dict[str, Any]], now: dt.datetime, ttl_s: int) -> bool:
    """``age < 0`` 按新鲜处理；``age >= TTL`` 整份不可用。"""
    observed = dt.datetime.fromisoformat(rows[0]["observed_at"])
    return max(0.0, (now - observed).total_seconds()) < ttl_s


def _alert_list(rows: list[dict[str, Any]], now: dt.datetime) -> list[dict[str, str]]:
    """每键最多一条；域按固定表序去重；F7 的不同候选可以落在不同键。"""
    hit: dict[str, list[str]] = {key: [] for key, _, _ in ALERT_ORDER}
    for item in DOMAINS:
        for row in rows:
            if row["domain"] != item.domain:
                continue
            if row["state"] == "invalid":
                key = "receipt.metadata_unavailable"
            elif row["state"] == "missing":
                key = "receipt.missing"
            else:
                expires = dt.datetime.fromisoformat(row["expires_at"])
                if now >= expires:
                    key = "receipt.expired"
                elif expires - now <= WINDOW:
                    key = "receipt.expiring"
                else:
                    continue
            if item.domain not in hit[key]:
                hit[key].append(item.domain)
    budget = bool(live_budget_issue())
    alerts: list[dict[str, str]] = []
    for key, level, template in ALERT_ORDER:
        domains = hit[key]
        if not domains:
            continue
        message = template.format(domain="、".join(DOMAIN_BY_NAME[name].label for name in domains))
        # 只有涉及证券主数据名单的逐域文案才提预算闩；预算闩单独存在时不出回执告警。
        if budget and "security-master-list" in domains:
            message += BUDGET_SUFFIX
        alerts.append({"level": level, "key": key, "message": message})
    return alerts


def receipt_alerts(
    rds: redis.Redis, settings: Settings, *, clock: Callable[[], dt.datetime]
) -> list[dict[str, str]]:
    """开关开启时读一次投影并生成回执告警；关闭时返回空列表，不碰 Redis。

    投影不可用（缺键、空、结构不合格、已过 TTL 或读取失败）只出一条整体不可用。
    """
    if not _enabled(settings):
        return []
    try:
        raw = rds.get(PROJECTION_KEY)
    except redis.RedisError:
        return [dict(PROJECTION_UNAVAILABLE)]
    # 读侧的时点在取到投影之后另取一次，只供本次回执告警。
    now = clock()
    rows = _projection(raw)
    if rows is None or not _fresh(rows, now, settings.business.ingest.heartbeat.ttl_s):
        return [dict(PROJECTION_UNAVAILABLE)]
    return _alert_list(rows, now)


__all__ = ["DOMAINS", "PROJECTION_KEY", "ROW_FIELDS", "publish", "receipt_alerts"]
