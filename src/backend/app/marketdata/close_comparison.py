"""同证收盘比较的纯判定。仅返回分层统计，不输出逐码证据。"""

from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from uuid import UUID

from app.marketdata.daily_finality import BEIJING, final_at

LAYERS = ("sh_main", "sz_main", "chinext", "star")
# 未验证，架构设定（COLLECTION-DESIGN :73）
MIN_COVERAGE = Decimal("0.95")
PRICES = {"o": "open", "h": "high", "l": "low", "p": "close", "yc": "pre_close"}
FIELDS = (*PRICES.values(), "volume", "amount")
type Row = Mapping[str, object]


def layer_for(exchange: str, board: str | None) -> str:
    if exchange == "BJ" or board == "bse":
        return "bj"
    return {
        ("SH", "main"): "sh_main",
        ("SZ", "main"): "sz_main",
        ("SZ", "chinext"): "chinext",
        ("SH", "star"): "star",
    }.get((exchange, board or ""), "board_anomaly")


def timestamp(value: object, *, local_quote: bool = False) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        if not local_quote or len(value) <= 10:
            return None
        stamp = stamp.replace(tzinfo=BEIJING)
    try:
        return stamp.astimezone(BEIJING)
    except OverflowError:
        return None


def in_window(stamp: dt.datetime, day: dt.date, as_of: dt.datetime) -> bool:
    return stamp.astimezone(BEIJING).date() == day and final_at(day) <= stamp <= as_of


def transport_code(key: str, day: dt.date) -> str | None:
    """daily_bars.send.observe records ISO dates, unlike the compact HTTP query dates."""
    parts = key.split(":")
    if len(parts) != 6 or parts[0] != "transport" or parts[-1] in ("", "pre_send"):
        return None
    _, intent, code, st, et, _ = parts
    try:
        UUID(intent)
        start, end = dt.date.fromisoformat(st), dt.date.fromisoformat(et)
    except ValueError:
        return None
    if st == start.isoformat() and et == end.isoformat() and start <= day <= end:
        return code or None
    return None


@dataclass
class Member:
    layer: str
    reference: Row | None
    listing_unverified: bool = False
    listing_pending: bool = False

    @property
    def ref_incomplete(self) -> bool:
        ref = self.reference
        return (
            ref is not None
            and ref["is_suspended"] is not True
            and any(ref.get(key) is None for key in FIELDS)
        )


@dataclass
class Coverage:
    listed: int
    qualified: int
    ref_missing: int
    ref_incomplete: int
    listing_unverified: int
    listing_pending: int
    coverage: float | None
    status: str


def precheck(
    counts: Mapping[str, tuple[int, int, int, int, int]], min_cov: Decimal, min_total: int
) -> tuple[dict[str, Coverage], int, int]:
    layers = {}
    total = 0
    for layer in LAYERS:
        listed, qualified, incomplete, unknown, pending = counts.get(layer, (0, 0, 0, 0, 0))
        total += qualified
        sufficient = listed > 0 and Fraction(qualified, listed) >= min_cov
        # 此处『参照不足』指层级，定义见 COLLECTION-DESIGN :73；逐码缺参照另名 ref_missing，
        # 依据 M1208-MR-01-STRAT-REVIEW-898-r4『建议』。
        layers[layer] = Coverage(
            listed,
            qualified,
            listed - qualified - incomplete - unknown,
            incomplete,
            unknown,
            pending,
            qualified / listed if listed else None,
            "达标" if sufficient else "参照不足",
        )
    ok = total >= min_total and all(item.status == "达标" for item in layers.values())
    return layers, total, 0 if ok else 11


@dataclass
class Receipt:
    requested: dt.datetime
    fetched: dt.datetime
    rows: list[object]


def parse_receipt(data: object, licence: UUID, day: dt.date, as_of: dt.datetime) -> Receipt | None:
    if not isinstance(data, dict) or data.get("endpoint") != "api-245":
        return None
    if data.get("trade_date") != day.isoformat():
        return None
    return visible_receipt(data, licence, day, as_of)


def visible_receipt(data: Row, licence: UUID, day: dt.date, as_of: dt.datetime) -> Receipt | None:
    if data.get("licence_id") != str(licence):
        return None
    requested, fetched = timestamp(data.get("requested_at")), timestamp(data.get("fetched_at"))
    if requested is None or fetched is None or fetched < requested:
        return None
    if not in_window(requested, day, as_of) or not in_window(fetched, day, as_of):
        return None
    rows = data.get("rows")
    return Receipt(requested, fetched, rows) if isinstance(rows, list) and rows else None


def number(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)):
        return None
    try:
        result = Decimal(value)
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


@dataclass
class FieldRate:
    matched: int = 0
    compared: int = 0
    differences: Counter[str] = field(default_factory=Counter)

    def observe(self, value: Decimal | None, reference: Decimal | None, match: bool) -> None:
        self.compared += 1
        self.matched += int(match)
        if not match:
            if value is None or reference is None:
                reason = "missing"
            elif value == reference:
                reason = "precision"
            else:
                reason = "below" if value < reference else "above"
            self.differences[reason] += 1

    @property
    def rate(self) -> float | None:
        return self.matched / self.compared if self.compared else None


@dataclass
class Comparison:
    counts: Counter[str] = field(default_factory=Counter)
    fields: dict[str, FieldRate] = field(default_factory=lambda: {k: FieldRate() for k in FIELDS})
    amount_delta: Counter[str] = field(default_factory=Counter)
    pv_distribution: Counter[str] = field(default_factory=Counter)

    @property
    def odd_lot_rate(self) -> float | None:
        dist = self.pv_distribution
        return dist["odd_lot"] / dist["valid"] if dist["valid"] else None

    @property
    def status(self) -> str:
        return {0: "通过", 10: "不通过", 11: "证据不足"}[self.exit_code()]

    def exit_code(self) -> int:
        if not self.fields["close"].compared or any(
            self.counts[k]
            for k in (
                "volume_evidence_missing",
                "history_evidence_missing",
                "history_evidence_conflict",
            )
        ):
            return 11
        if any(
            self.counts[k]
            for k in ("snapshot_missing", "duplicate", "invalid_time", "identity_conflict")
        ):
            return 10
        return 0 if all(r.matched == r.compared for r in self.fields.values()) else 10


def _index_rows(
    members: Mapping[str, Member], rows: Iterable[object]
) -> tuple[dict[str, list[Row]], set[str], Counter[str]]:
    aliases: dict[str, set[str]] = defaultdict(set)
    for code in members:
        digits, _, exchange = code.partition(".")
        for alias in (digits, code, exchange + digits):
            aliases[alias].add(code)

    indexed: dict[str, list[Row]] = defaultdict(list)
    conflicts: set[str] = set()
    counts: Counter[str] = Counter()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("dm"), str):
            counts["missing_identity"] += 1
            continue
        candidates = aliases.get(row["dm"].strip().upper(), set())
        if len(candidates) != 1:
            conflicts.update(candidates)
            counts["ambiguous" if candidates else "unmatched"] += 1
            continue
        (code,) = candidates
        if "code" in row and aliases.get(str(row["code"]).strip().upper()) != candidates:
            conflicts.add(code)
            conflicts.update(aliases.get(str(row["code"]).strip().upper(), ()))
            counts["conflicting_identity"] += 1
            continue
        if members[code].layer == "non_stock":
            counts["non_stock"] += 1
            continue
        if indexed[code]:
            counts["duplicate_rows"] += 1
        indexed[code].append(row)
    return indexed, conflicts, counts


def _compare_values(
    result: Comparison, row: Row, ref: Row, volume: Decimal, history_volume: Decimal | None
) -> None:
    for key, name in PRICES.items():
        price = number(row.get(key))
        # 0.01 元逐位相等；不将两侧分别舍入后再比较。
        reference = number(ref[name])
        result.fields[name].observe(
            price,
            reference,
            price is not None
            and price == reference
            and price * 100 == (price * 100).to_integral_value(),
        )
    # ingest.daily_bars._history_row 将原始手量精确转股。两侧手量相等后再核库存股量。
    sign, digits, exponent = volume.as_tuple()
    shares = Decimal((sign, digits, int(exponent) + 2))
    reference_volume = number(ref["volume"])
    if history_volume is not None:
        if history_volume != volume:
            result.fields["volume"].observe(volume, history_volume, False)
        else:
            result.fields["volume"].observe(shares, reference_volume, shares == reference_volume)
    pv = number(row.get("pv"))
    if pv is None or pv < 0 or pv != pv.to_integral_value():
        result.pv_distribution["missing"] += 1
    else:
        relation = "less" if pv < shares else "greater" if pv > shares else "equal"
        result.pv_distribution[relation] += 1
        result.pv_distribution["valid"] += 1
        # Test divisibility on the exact integer, including scientific notation.
        _, digits, exponent = pv.to_integral_value().as_tuple()
        odd = isinstance(exponent, int) and exponent < 2 and any(digits[-(2 - exponent) :])
        result.pv_distribution["odd_lot"] += int(odd)
    amount, reference_amount = number(row.get("cje")), number(ref["amount"])
    bucket = "missing"
    within = False
    if amount is not None and reference_amount is not None:
        # Apply the exact limits to the bounded NUMERIC(20,4) reference, so a receipt
        # just beyond a limit cannot round onto it during subtraction.
        within = reference_amount - 50 <= amount <= reference_amount + 50
        if amount == reference_amount:
            bucket = "zero"
        else:
            bucket = ("positive" if amount > reference_amount else "negative") + (
                "_within" if within else "_outside"
            )
    result.fields["amount"].observe(amount, reference_amount, within)
    result.amount_delta[bucket] += 1


def compare(
    members: Mapping[str, Member],
    receipt: Receipt,
    day: dt.date,
    history: Mapping[str, Decimal | None],
) -> tuple[dict[str, Comparison], Counter[str], int]:
    indexed, conflicts, identities = _index_rows(members, receipt.rows)
    layers = {layer: Comparison() for layer in LAYERS}
    for code, member in members.items():
        if member.layer not in layers:
            continue
        result = layers[member.layer]
        if member.listing_unverified:
            result.counts["listing_unverified"] += 1
            continue
        ref = member.reference
        matches = indexed.get(code, [])
        if ref is None or member.ref_incomplete:
            result.counts["ref_missing" if ref is None else "ref_incomplete"] += 1
            continue
        row = matches[0] if len(matches) == 1 and code not in conflicts else None
        volume = number(row.get("v")) if row is not None else None
        history_volume = history.get(code)
        if ref["is_suspended"] is False and ref["volume"] != 0 and volume != 0:
            if history_volume is None:
                reason = (
                    "history_evidence_conflict" if code in history else "history_evidence_missing"
                )
                result.counts[reason] += 1
            if row is not None and volume is None:
                result.counts["volume_evidence_missing"] += 1
        if code in conflicts:
            result.counts["identity_conflict"] += 1
            continue
        if ref["is_suspended"] is True:
            positive = any(
                (stamp := timestamp(row.get("t"), local_quote=True)) is not None
                and stamp.date() == day
                and stamp <= receipt.fetched
                and any((number(row.get(key)) or 0) > 0 for key in ("v", "cje"))
                for row in matches
            )
            conflict = positive or (number(ref["volume"]) or 0) > 0
            result.counts["pending" if conflict else "suspended"] += 1
            continue
        if ref["is_suspended"] is None:
            result.counts["pending"] += 1
            continue
        if ref["volume"] == 0:
            result.counts["zero_volume"] += 1
            continue
        if row is None:
            result.counts["duplicate" if matches else "snapshot_missing"] += 1
            continue
        if volume == 0:
            result.counts["zero_volume"] += 1
            continue
        stamp = timestamp(row.get("t"), local_quote=True)
        cutoff = dt.time(15, 30) if member.layer in ("chinext", "star") else dt.time(15)
        if stamp is None or stamp.date() != day or stamp.time() < cutoff or stamp > receipt.fetched:
            result.counts["invalid_time"] += 1
            continue
        if volume is not None:
            _compare_values(result, row, ref, volume, history_volume)
    # Evidence insufficiency (11) has priority over a field or coverage failure (10).
    return layers, identities, max(result.exit_code() for result in layers.values())
