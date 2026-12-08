"""已退役的 TB140 supervisor 入口。"""
from __future__ import annotations

if __package__:
    from .tb140_history_backfill import Halt
else:
    from tb140_history_backfill import Halt


def default_psycopg_connect(dsn):
    raise Halt("retired_use_formal_daily_bars")


def run_supervised(**kwargs):
    raise Halt("retired_use_formal_daily_bars")


def main(argv: list[str] | None = None) -> int:
    print("retired_use_formal_daily_bars")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
