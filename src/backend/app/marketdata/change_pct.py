"""行情读口共用的涨跌幅计算与文本表示。"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

RATIO_QUANTUM = Decimal("0.0001")


def daily_change_pct(close: Decimal | None, pre_close: Decimal | None) -> Decimal | None:
    if close is None or not close.is_finite():
        return None
    if pre_close is None or not pre_close.is_finite() or pre_close <= 0:
        return None
    return (close - pre_close) / pre_close * 100


def change_pct_text(value: Decimal | None) -> str | None:
    """百分数最多保留四位小数，短小数保留原精度。"""
    if value is None or not value.is_finite():
        return None
    try:
        quantized = value.quantize(RATIO_QUANTUM, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None
    formatted = format(value, "f")
    fractional_digits = len(formatted.partition(".")[2])
    if value == quantized and fractional_digits <= 4:
        return formatted
    return format(quantized, "f")
