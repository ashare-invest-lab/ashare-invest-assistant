"""按分钟成交额与价格区间核定源量到股数的因子。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal

from sqlalchemy import ColumnElement, and_, func

from app.ingest.tdx_local import UNIT_REJECT_RATIO, UNIT_TOLERANCE

# A 股交易单位为 1 手 = 100 股，源量若已为股则因子为 1。
CANDIDATE_FACTORS = (1, 100)
UNIT_PENDING = "单位待核"

# 沿用 daily-bars-tdx §3.3 的价格容差与可疑比例。
_TOLERANCE = Decimal(str(UNIT_TOLERANCE))
_LOW_MULTIPLIER = 1 - _TOLERANCE
_HIGH_MULTIPLIER = 1 + _TOLERANCE
_REJECT_RATIO = Decimal(str(UNIT_REJECT_RATIO))


def pick_factor(checked: int, ok_by_factor: Mapping[int, int], *, positive: int) -> int | None:
    """有正量时，只在恰有一个候选的可疑比例达标时返回因子。"""
    if positive == 0:
        # 零量乘任何因子仍为零，取 1 仅为等值换算，单位仍未经核实。
        # intraday-bars.md §3.8 要求保留「过去 5 日总量为 0」的情形。
        return 1
    if checked <= 0 or checked != positive:
        return None
    # 两种量纲都有正面证据时，少数异单位行也可能扭曲整日均价。
    if all(ok_by_factor.get(factor, 0) for factor in CANDIDATE_FACTORS):
        return None
    allowed_bad = checked * _REJECT_RATIO
    passed = [
        factor
        for factor in CANDIDATE_FACTORS
        if checked - ok_by_factor.get(factor, 0) <= allowed_bad
    ]
    return passed[0] if len(passed) == 1 else None


def checked_turnover(
    factor: int | None, low: Decimal, high: Decimal, amount: Decimal
) -> int | None:
    """整日成交额也要自洽，防止单根异常大额或大量主导均价。"""
    if factor is not None and low * _LOW_MULTIPLIER * factor <= amount <= (
        high * _HIGH_MULTIPLIER * factor
    ):
        return factor
    return None


def share_factor(
    rows: Iterable[tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]],
) -> int | None:
    """用同日的（最低价、最高价、源量、成交额）核定股数因子。"""
    checked = 0
    positive = 0
    lower_sum = upper_sum = turnover = Decimal(0)
    ok_by_factor = dict.fromkeys(CANDIDATE_FACTORS, 0)
    for low, high, volume, amount in rows:
        if volume is None or amount is None or volume < 0 or amount < 0:
            return None
        if (volume == 0) != (amount == 0):
            return None
        if volume == 0:
            continue
        positive += 1
        if low is None or high is None or low <= 0 or high < low:
            return None
        checked += 1
        lower, upper = low * _LOW_MULTIPLIER, high * _HIGH_MULTIPLIER
        lower_sum += low * volume
        upper_sum += high * volume
        turnover += amount
        for factor in CANDIDATE_FACTORS:
            avg = amount / (volume * factor)
            if lower <= avg <= upper:
                ok_by_factor[factor] += 1
    selected = pick_factor(checked, ok_by_factor, positive=positive)
    return checked_turnover(selected, lower_sum, upper_sum, turnover)


def factor_counts(
    low: ColumnElement[Decimal],
    high: ColumnElement[Decimal],
    volume: ColumnElement[Decimal],
    amount: ColumnElement[Decimal],
) -> tuple[ColumnElement[int], dict[int, ColumnElement[int]], ColumnElement[int]]:
    """生成分组查询所需的可检行数、各因子通过行数和正量行数。"""
    positive = volume > 0
    checked = and_(positive, low.is_not(None), high.is_not(None), amount.is_not(None))
    ok_by_factor: dict[int, ColumnElement[int]] = {}
    for factor in CANDIDATE_FACTORS:
        # 只检查正量，乘回股数即可比较成交额，避免 SQL 除零。
        shares = volume * factor
        ok_by_factor[factor] = func.count().filter(
            checked,
            amount >= shares * low * _LOW_MULTIPLIER,
            amount <= shares * high * _HIGH_MULTIPLIER,
        )
    return func.count().filter(checked), ok_by_factor, func.count().filter(positive)
