"""TB140 的 latest20、ssjy_all 和 history 直连入口已退役。"""
from __future__ import annotations

if __package__:
    from .tb140_history_backfill import Halt
else:
    from tb140_history_backfill import Halt


def mkt(code: str) -> str:
    from app.bj_offline_volume import market_of

    return market_of(code.strip())


def session():
    raise Halt("retired_use_formal_daily_bars")


def write_secret():
    raise Halt("retired_use_formal_daily_bars")


def call(sess, st, secret, kind, path_tmpl, params=None):
    raise Halt("retired_use_formal_daily_bars")


def main(argv: list[str] | None = None) -> int:
    print("retired_use_formal_daily_bars")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
