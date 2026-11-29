"""Read locally saved C10 stock lists without making an HTTP request.

Use ``<root>/sse_list/*.json`` for STOCK_TYPE=1/8 and
``<root>/szse_list/`` for ShowReport 1110 tab1 XLSX. Include both ``1110`` and
``tab1`` as filename tokens (e.g. ``1110-TABKEY=tab1.xlsx``). Retain the download
URL, segment, acquisition time and original hash with the source files.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Final
from urllib.parse import quote, unquote

from app.master.sources import Fetcher, FetchError, ListRow, Part, parse_sse_list, parse_szse_list

_LIST_PARSERS: Final = {"sse_list": parse_sse_list, "szse_list": parse_szse_list}
OFFLINE_SOURCES: Final = (*_LIST_PARSERS, "bse_list")
OFFLINE_URL_PREFIX: Final = "offline:"
_MAX_FILE_BYTES: Final = 32 * 1024 * 1024
_TAB = re.compile(r"(?<![a-z0-9])tab[0-9]+(?![a-z0-9])", re.IGNORECASE)
_CATALOG_1110 = re.compile(r"(?<![a-zA-Z0-9])1110(?![a-zA-Z0-9])")


class UnverifiedOfflineSourceError(FetchError):
    """The source or file identity is outside the verified offline formats."""


def _part_url(source: str, filename: str) -> str | None:
    path = Path(filename)
    if path.name != filename:
        return None
    url = f"{OFFLINE_URL_PREFIX}{source}/{quote(filename, safe='')}"
    if source == "sse_list" and path.suffix.lower() == ".json":
        return url
    if source == "szse_list" and path.suffix.lower() == ".xlsx":
        tabs = {tab.lower() for tab in _TAB.findall(path.stem)}
        if tabs == {"tab1"} and _CATALOG_1110.search(path.stem):
            return f"{url}?CATALOGID=1110&TABKEY=tab1"
    return None


def verified_offline_parts(source: str, parts: Sequence[Part]) -> bool:
    prefix = f"{OFFLINE_URL_PREFIX}{source}/"
    return bool(parts) and all(
        part.url.startswith(prefix)
        and part.url == _part_url(source, unquote(part.url[len(prefix) :].partition("?")[0]))
        for part in parts
    )


def parse_offline_list(source: str, parts: Sequence[Part]) -> list[ListRow]:
    return _LIST_PARSERS[source](parts, offline=True)


def dir_fetcher(root: Path) -> Fetcher:
    def fetch(source: str) -> list[Part]:
        if source not in _LIST_PARSERS:
            raise UnverifiedOfflineSourceError("离线来源未验证")
        folder = root / source
        if root.is_symlink() or folder.is_symlink() or not folder.is_dir():
            raise FetchError("离线目录缺失")

        parts: list[Part] = []
        for path in sorted(folder.iterdir()):
            if path.is_symlink() or not path.is_file():
                continue
            url = _part_url(source, path.name)
            if url is None:
                continue
            with path.open("rb") as handle:
                body = handle.read(_MAX_FILE_BYTES + 1)
            if len(body) > _MAX_FILE_BYTES:
                raise FetchError("离线文件过大")
            parts.append(Part(url, body))
        if not parts:
            raise UnverifiedOfflineSourceError("没有符合已验证格式的离线文件")
        return parts

    return fetch
