"""证券主数据离线导入（G-DATA-C10）：从本机目录读取人工下载的交易所公开名单文件。

目录布局 ``<root>/<source>/<任意文件名>``，``source`` 即 :data:`app.master.sources.SOURCES`
的键（``sse_list``、``szse_list`` …）。同一来源多份文件按文件名排序作为多段响应，
内容格式须与在线响应相同（上交所 JSON、深交所 xlsx、北交所 JSON / HTML），解析失败
即整份拒收、沿用上一份成功快照（与在线同步同一套 :func:`app.master.sync.apply_run`）。

本模块**不联网**、不读配置与凭据；只读给定目录下的普通文件（不跟随符号链接）。
人工下载文件的来源条款「未验证」，见 reports/G-DATA-A-架构师.md §②。
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from app.master.sources import SOURCES, Fetcher, FetchError, Part

#: 与在线抓取同一上限，防止误放大文件
MAX_FILE_BYTES: Final = 32 * 1024 * 1024
#: 记录在快照 url 里的前缀，区分在线抓取
OFFLINE_URL_PREFIX: Final = "offline:"


def dir_fetcher(root: Path) -> Fetcher:
    """返回读 ``root/<source>/`` 的 fetcher。缺目录 / 无文件 / 过大均抛 :class:`FetchError`。"""

    def fetch(source: str) -> list[Part]:
        if source not in SOURCES:
            raise FetchError("未知来源")
        folder = root / source
        if folder.is_symlink() or not folder.is_dir():
            raise FetchError("离线目录缺失")
        files = sorted(
            (p for p in folder.iterdir() if p.is_file() and not p.is_symlink()),
            key=lambda p: p.name,
        )
        if not files:
            raise FetchError("离线目录无文件")
        parts: list[Part] = []
        for p in files:
            if p.stat().st_size > MAX_FILE_BYTES:
                raise FetchError("离线文件过大")
            parts.append(Part(f"{OFFLINE_URL_PREFIX}{source}/{p.name}", p.read_bytes()))
        return parts

    return fetch
