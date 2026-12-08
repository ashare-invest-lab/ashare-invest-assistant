"""已退役的 TB140 回填入口。保留历史工件使用的纯路由函数。"""
from __future__ import annotations

from datetime import date
from urllib.parse import quote, urlencode


class Halt(Exception):
    """旧探针已退役。"""


def _history_route(code: str, token: str, st: str | date | None, et: str | date | None) -> str:
    if __package__:
        from .tb140_history_load import market_of, parse_window, qualified_code
    else:
        from tb140_history_load import market_of, parse_window, qualified_code

    code = code.strip()
    market = market_of(code)
    start, end = parse_window(st, et)
    query = urlencode({key: day.isoformat().replace("-", "") for key, day in (("st", start), ("et", end)) if day is not None})
    route = "bj" if market == "BJ" else "hsstock"
    path = f"/{route}/history/{qualified_code(code)}/d/n/{token}"
    return path + ("?" + query if query else "")


def history_path(code: str, secret: str, st: str | date | None = None, et: str | date | None = None) -> str:
    return _history_route(code, quote(secret, safe=""), st, et)


def history_path_log(code: str, st: str | date | None = None, et: str | date | None = None) -> str:
    return _history_route(code, "***", st, et)


def open_connection(timeout: float = 40.0):
    raise Halt("retired_use_formal_daily_bars")


class Backfill:
    def __init__(self, **kwargs):
        raise Halt("retired_use_formal_daily_bars")

    def call_history(self, state, secret, code, st=None, et=None):
        raise Halt("retired_use_formal_daily_bars")


def run_batch(**kwargs):
    raise Halt("retired_use_formal_daily_bars")


def main(argv: list[str] | None = None) -> int:
    print("retired_use_formal_daily_bars")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
