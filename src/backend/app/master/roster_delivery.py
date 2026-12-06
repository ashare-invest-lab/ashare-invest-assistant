"""Read staged public exchange files without granting network access to the worker."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import html
import json
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final

from app.master import sources, sync
from app.master.public_sources import snapshot_time
from app.master.sources import DelistRow, ListRow, Part

DAILY: Final = ("sse_list", "sse_delist", "szse_list", "szse_delist", "bse_list")
SSE_STATS_SQL: Final = "COMMON_SSE_SJ_GPSJ_GPSJZM_TJSJ_L"
SZ_STATS: Final = f"{sources.SZSE_REPORT}/data?SHOWTYPE=JSON&CATALOGID=1803_sczm&TABKEY=tab1"
BJ_STATS: Final = "https://www.bse.cn/marketStatController/dailyReport.do"
MAX_DELIVERY_BYTES: Final = 64 * 1024 * 1024


def inbox(root: Path, day: dt.date) -> Path:
    return root / "official-inbox" / day.isoformat()


def sse_stats_url(day: dt.date) -> str:
    return (
        f"{sources.SSE_QUERY}?sqlId={SSE_STATS_SQL}"
        f"&PRODUCT_NAME=股票,主板,科创板&TRADE_DATE={day:%Y%m%d}"
    )


def sz_stats_url(day: dt.date) -> str:
    return f"{SZ_STATS}&txtQueryDate={day}"


def bj_stats_url(day: dt.date) -> str:
    return f"{BJ_STATS}#HQJSRQ={day:%Y%m%d}"


def _count(value: object) -> int:
    n = str(value)
    if not n.isascii() or not n.isdecimal():
        raise ValueError("invalid official count")
    return int(n)


def _parts(entries: list[dict[str, str]]) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    for p in entries:
        raw = base64.b64decode(p["b64"], validate=True)
        if p["url"] in result or hashlib.sha256(raw).hexdigest() != p["sha256"]:
            raise ValueError("invalid delivered response")
        result[p["url"]] = raw
    return result


def _only(parts: Mapping[str, bytes], urls: tuple[str, ...]) -> None:
    if set(parts) != set(urls):
        raise ValueError("unexpected official response set")


def _sse_rows(body: bytes) -> list[dict[str, Any]]:
    doc = json.loads(body)
    rows = sources._sse_result(body)
    page = doc["pageHelp"]
    if (
        doc["sqlId"] != "COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L"
        or doc.get("actionErrors")
        or doc.get("fieldErrors")
        or _count(page["pageNo"]) != 1
        or _count(page["pageCount"]) != 1
        or _count(page["total"]) != len(rows)
    ):
        raise ValueError("incomplete SSE page")
    return rows


def _sse_list(raw: Mapping[str, bytes], proof: Mapping[str, bytes], day: dt.date) -> None:
    a, b, star = (sources.sse_list_url(k) for k in ("1", "2", "8"))
    dated = sse_stats_url(day)
    _only(raw, (a, star))
    _only(proof, (b, dated))
    expected = {}
    for key, body in [("1", raw[a]), ("2", proof[b]), ("8", raw[star])]:
        rows = _sse_rows(body)
        if any(str(r.get("STOCK_TYPE")) != key for r in rows):
            raise ValueError("wrong SSE segment")
        expected[key] = len(rows)
    stats = json.loads(proof[dated])
    rows = sources._sse_result(proof[dated])
    counts = {r["PRODUCT_NAME"]: _count(r["SECURITY_NUM"]) for r in rows}
    if (
        stats["sqlId"] != SSE_STATS_SQL
        or stats.get("actionErrors")
        or stats.get("fieldErrors")
        or len(rows) != 3
        or any(r["TRADE_DATE"] != day.strftime("%Y%m%d") for r in rows)
        or counts != {
            "股票": sum(expected.values()),
            "主板": expected["1"] + expected["2"],
            "科创板": expected["8"],
        }
    ):
        raise ValueError("SSE dated totals differ")


def _szse_list(
    raw: Mapping[str, bytes], proof: Mapping[str, bytes], day: dt.date, rows: list[ListRow],
) -> None:
    dated = sz_stats_url(day)
    _only(raw, tuple(sources.szse_url("1110", t) for t in sources.SZSE_LIST_TABS))
    _only(proof, (dated,))
    sheet, = [
        sheet for sheet in json.loads(proof[dated])
        if (meta := sheet["metadata"])["catalogid"] == "1803_sczm"
        and meta["tabkey"] == "tab1"
        and meta["subname"] == day.isoformat()
    ]
    if sheet["error"]:
        raise ValueError("SZSE statistics error")
    labels = {"主板A股": "main", "创业板A股": "chinext"}
    counts = {}
    for row in sheet["data"]:
        label = html.unescape(row["lbmc"]).strip()
        if label not in labels:
            continue
        board = labels[label]
        if board in counts:
            raise ValueError("duplicate SZSE statistics row")
        counts[board] = _count(row["zqsl"])
    boards = Counter(r.board for r in rows if r.type == "stock")
    if set(counts) != set(labels.values()):
        raise ValueError("SZSE statistics rows absent")
    if boards != Counter(counts):
        raise ValueError("SZSE dated totals differ")


def _json_payload(body: bytes) -> Any:  # noqa: ANN401
    text = body.decode().strip()
    return json.loads(text[text.index("(") + 1:text.rindex(")")])


def _bse_list(raw: Mapping[str, bytes], proof: Mapping[str, bytes], day: dt.date) -> None:
    dated = bj_stats_url(day)
    _only(proof, (dated,))
    stats, = [r for r in _json_payload(proof[dated]) if str(r["xxzrlx"]) == "2"]
    total = _count(stats["gpgsjs"])
    if stats["rq"] != day.strftime("%Y%m%d") or not 0 <= _count(stats["drxzjs"]) <= total:
        raise ValueError("wrong BSE statistics day")
    first = sources._bse_page(raw[sources.bse_page_url(0)])
    size = _count(first["size"])
    pages = _count(first["totalPages"])
    if not size or not 1 <= pages <= sources.BSE_MAX_PAGES or pages != (total + size - 1) // size:
        raise ValueError("incomplete BSE pagination")
    urls = tuple(sources.bse_page_url(i) for i in range(pages))
    _only(raw, urls)
    for i, url in enumerate(urls):
        page = sources._bse_page(raw[url])
        count = min(size, total - size * i)
        if (
            _count(page["number"]) != i
            or _count(page["totalElements"]) != total
            or _count(page["totalPages"]) != pages
            or _count(page["size"]) != size
            or _count(page["numberOfElements"]) != count
            or len(page["content"]) != count
        ):
            raise ValueError("incomplete BSE page")


def _verify(
    source: str, raw: dict[str, bytes], proof: dict[str, bytes], day: dt.date,
) -> list[Part]:
    source_def = sources.SOURCES[source]
    parts = [Part(url, body) for url, body in sorted(raw.items())]
    rows = source_def.parse(parts)
    if source_def.kind == "list":
        listed = [r for r in rows if isinstance(r, ListRow)]
        # A current file with a future listing cannot establish the target day's roster.
        if (
            not listed
            or len(listed) != len(rows)
            or len({r.code for r in listed}) != len(rows)
            or any(not r.code or not r.name or not r.list_date or r.list_date > day for r in listed)
        ):
            raise ValueError("invalid listing rows")
        if source == "sse_list":
            _sse_list(raw, proof, day)
        elif source == "szse_list":
            _szse_list(raw, proof, day, listed)
        else:
            _bse_list(raw, proof, day)
    else:
        # Delisting lists provide explicit dated events, never absence evidence.
        _only(proof, ())
        url = sources.sse_delist_url() if source == "sse_delist" else source_def.url
        _only(raw, (url,))
        if source == "sse_delist":
            _sse_rows(raw[url])
        if any(isinstance(r, DelistRow) and (not r.code or not r.delist_date) for r in rows):
            raise ValueError("invalid delisting rows")
    return parts


def fetcher(root: Path, day: dt.date, now: dt.datetime) -> Callable[[str], sync.Fetched]:
    def fetch(source: str) -> sync.Fetched:
        if source not in DAILY:
            return sync.Fetched(source, None, "official_roster_source_unverified")
        path = inbox(root, day) / f"{source}.json"
        try:
            with path.open("rb") as stream:
                data = stream.read(MAX_DELIVERY_BYTES + 1)
            if len(data) > MAX_DELIVERY_BYTES:
                raise ValueError("oversized official delivery")
            doc = json.loads(data)
            stamp = dt.datetime.fromisoformat(doc["received_at"])
            if (
                doc["format"] != "aia-exchange-roster/1"
                or doc["source"] != source
                or doc["trade_date"] != day.isoformat()
                or stamp.utcoffset() is None
                or not snapshot_time(day) <= stamp <= now
            ):
                raise ValueError("invalid official delivery metadata")
            parts = _verify(source, _parts(doc["parts"]), _parts(doc["proof"]), day)
        except FileNotFoundError:
            return sync.Fetched(source, None, "official_roster_not_received")
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            return sync.Fetched(source, None, "official_roster_unverified")
        return sync.Fetched(
            source, parts, observed_at=stamp, receipt_sha256=hashlib.sha256(data).hexdigest(),
        )
    return fetch
