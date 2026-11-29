"""导入解析器登记（T-B46）。

注意：不提供 ``app.importing.registry`` 模块——测试骨架用它是否存在来切换用例状态，
由测试角色在编写运行时构造器时接入（见 reports/T-B46.md）。
"""

from __future__ import annotations

from typing import Final

from app.importing.parsers.tdx import POSITIONS, TRADES, ColumnSpec, ParserSpec

CASH_TDX = "tdx_cash_movements_v1"
CASH_CSV = "cash_movements_csv_v1"
_CASH_COLUMNS = (
    ColumnSpec("\u53d1\u751f\u65e5\u671f", "occurred_on", required=True),
    ColumnSpec("\u4e1a\u52a1\u540d\u79f0", "biz_type_raw", required=True),
    ColumnSpec("\u53d1\u751f\u91d1\u989d", "amount", required=True),
    ColumnSpec("\u53d1\u751f\u65f6\u95f4", "occurred_time"),
    ColumnSpec("\u8d44\u91d1\u4f59\u989d", "balance_after"),
    ColumnSpec("\u6d41\u6c34\u53f7", "serial_no"),
    ColumnSpec("\u5e01\u79cd", "currency"),
)
PARSERS: Final[dict[str, ParserSpec]] = {TRADES.parser_id: TRADES, POSITIONS.parser_id: POSITIONS}
for _pid in (CASH_TDX, CASH_CSV):
    PARSERS[_pid] = ParserSpec(_pid, "1", "cash_movements", _CASH_COLUMNS, frozenset())
#: 旧名（plan §3.5A：fmt_a_* 保留为别名）
ALIASES: Final[dict[str, str]] = {
    "fmt_a_trades_v1": TRADES.parser_id,
    "fmt_a_positions_v1": POSITIONS.parser_id,
}
DEFAULT_FOR_KIND: Final[dict[str, str]] = {
    "trades": TRADES.parser_id,
    "positions": POSITIONS.parser_id,
}


def resolve_parser_id(parser_id: str) -> str | None:
    pid = ALIASES.get(parser_id, parser_id)
    return pid if pid in PARSERS else None
