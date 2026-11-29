"""证券主数据首次导入：``python -m app.cli.master_bootstrap``（plan 4.6.5，T-B52）。

拉三所当前名单、终止上市名单、深交所简称变更表与北交所代码对照，写 ``master_runs``
（``trigger='bootstrap'``）并合并。与每日同步的区别：

- 不做"行数比上一份成功快照少 N%"校验（首次没有基线）；其余整份拒收规则照常；
- 深交所简称历史强制按变更表重建；
- **不触发 vendor 对账（reconcile_vendor），也不排任何 worker 任务**（运维补充 ①）。

以 worker 同一数据库角色运行（``DATABASE_URL``）；原始快照写 ``MASTER_SNAPSHOT_PATH``。
输出来源、状态、行数与 sha256 前缀，离线运行另列跳过的冲突代码。

``--from-dir DIR`` 读取本地公开名单，详见 :mod:`app.master.offline`。
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import Connection

from app.config import Settings, get_settings
from app.db.engine import engine_for
from app.master import sync
from app.master.offline import OFFLINE_SOURCES, dir_fetcher
from app.master.sources import DAILY_SOURCES, Fetcher, http_fetcher

BOOTSTRAP_SOURCES: tuple[str, ...] = (*DAILY_SOURCES, "bse_code_map")


def run(
    conn: Connection,
    settings: Settings,
    fetcher: Fetcher | None = None,
    *,
    sources: Sequence[str] | None = None,
    now: dt.datetime | None = None,
    rebuild_search_terms: bool = False,
    from_dir: Path | None = None,
) -> sync.RunResult:
    now = now or dt.datetime.now(dt.UTC)
    root = sync.resolve_master_root(settings.master_snapshot_path, settings.app_env)
    if root is None:
        raise RuntimeError("MASTER_SNAPSHOT_PATH 未设置")
    defaults: Sequence[str] = OFFLINE_SOURCES if from_dir is not None else BOOTSTRAP_SOURCES
    resolved_fetcher = (
        dir_fetcher(from_dir) if from_dir is not None else (fetcher or http_fetcher())
    )
    fetched = sync.collect(resolved_fetcher, defaults if sources is None else sources)
    return sync.apply_run(
        conn,
        fetched,
        settings.business.securities.master,
        trigger="bootstrap",
        trade_date=sync.snapshot_trade_date(now),
        now=now,
        raw_root=root,
        force_rebuild=True,
        rebuild_search_terms=rebuild_search_terms,
        initials_max_variants=settings.business.securities.search.initials_max_variants,
        offline=from_dir is not None,
    )


def main(argv: list[str] | None = None, *, fetcher: Fetcher | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.cli.master_bootstrap")
    ap.add_argument(
        "--sources",
        help="逗号分隔的来源（在线默认全部，离线默认沪、深、北当前名单）",
    )
    ap.add_argument(
        "--from-dir",
        type=Path,
        help="读取 DIR/<source>/ 的离线名单（深市 XLSX 文件名含 1110 和 tab1）",
    )
    ap.add_argument(
        "--rebuild-search-terms",
        action="store_true",
        help="explicitly rebuild public search terms after merging sources",
    )
    args = ap.parse_args(argv)
    from_dir = args.from_dir
    defaults = OFFLINE_SOURCES if from_dir is not None else BOOTSTRAP_SOURCES
    sources = list(defaults) if args.sources is None else [s for s in args.sources.split(",") if s]
    unknown = [s for s in sources if s not in BOOTSTRAP_SOURCES]
    if unknown:
        print(f"未知来源：{','.join(unknown)}", file=sys.stderr)
        return 2
    if from_dir is not None and (from_dir.is_symlink() or not from_dir.is_dir() or not sources):
        print("--from-dir 需要有效目录及至少一个来源", file=sys.stderr)
        return 2
    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL 未设置", file=sys.stderr)
        return 2
    engine = engine_for(settings.database_url.get_secret_value())
    try:
        with engine.begin() as conn:
            res = run(
                conn,
                settings,
                fetcher,
                sources=sources,
                rebuild_search_terms=args.rebuild_search_terms,
                from_dir=from_dir,
            )
    finally:
        engine.dispose()
    for s in res.snaps.values():
        sha = (s.sha256 or "")[:16]
        print(f"{s.source}\t{s.status}\t{s.reason or ''}\trows={s.row_count}\tsha256={sha}")
    if from_dir is not None:
        for key in ("unverified_codes", "key_conflicts"):
            if res.stats[key]:
                print(f"{key}={','.join(res.stats[key])}")
    print(f"run={res.run_id} status={res.status}")
    return 0 if res.status != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
