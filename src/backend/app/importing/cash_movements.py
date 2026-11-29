"""资金流水导入。通达信导出格式、菜单、实际编码与业务映射均【未验证】。"""

from __future__ import annotations

import csv
import datetime as dt
from collections import Counter
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Row, delete, select, update
from sqlalchemy.dialects.postgresql import insert

from app.db.tables.accounts import cash_movements, import_batches
from app.importing import preview
from app.importing.decoding import Decoded
from app.importing.parsers import CASH_CSV, CASH_TDX, PARSERS
from app.importing.parsers.tdx import HEADER_SCAN_LINES, is_blank_or_separator, is_total_line
from app.importing.text import to_halfwidth, tokenize

BIZ = {
    "银行转证券": "deposit",
    "银证转入": "deposit",
    "证券转银行": "withdraw",
    "银证转出": "withdraw",
}


def _cells(text: str, parser_id: str, starts: list[int]) -> list[str]:
    if parser_id == CASH_CSV:
        try:
            return [v.strip() for v in next(csv.reader([text], strict=True))]
        except csv.Error:
            return []
    tokens = tokenize(text)
    if starts and len(tokens) < len(starts) and all(t.col in starts for t in tokens):
        values = {t.col: t.text for t in tokens}
        return [values.get(col, "") for col in starts]
    return [t.text for t in tokens]


def preview_cash(
    decoded: Decoded, options: preview.PreviewOptions, ctx: preview.PreviewContext
) -> preview.Preview:
    kind = "cash_movements"
    start, end = options.coverage_from, options.coverage_to
    source = "declared" if start is not None else None
    lines = decoded.lines
    if not lines:
        return preview._failed(kind, decoded, [preview._mk(ctx, "IMPORT_NO_DATA_ROWS")])
    first = next((i for i, ln in enumerate(lines) if ln.text and ln.text.strip()), 0)
    text = lines[first].text or ""
    known = PARSERS[CASH_TDX].by_name
    header, pid = first, options.parser_id
    if pid != CASH_CSV:
        for i, line in enumerate(lines[first : first + HEADER_SCAN_LINES], start=first):
            candidate = CASH_CSV if pid is None and i == first and "," in text else CASH_TDX
            if known.keys() & set(_cells(line.text or "", candidate, [])):
                header, pid = i, candidate
                break
    pid = pid or (CASH_CSV if "," in text else CASH_TDX)
    spec = PARSERS[pid]
    text = lines[header].text or ""
    names = _cells(text, pid, [])
    columns = [n for n in names if n in known]
    common = {"parser_id": pid, "parser_version": spec.version, "columns": columns}
    missing = [c.name for c in spec.columns if c.required and c.name not in names]
    if missing:
        return preview._failed(
            kind,
            decoded,
            [preview._mk(ctx, "IMPORT_REQUIRED_COLUMN_MISSING", columns="、".join(missing))],
            **common,
        )
    body = [
        ln
        for ln in lines[header + 1 :]
        if ln.text is None
        or (
            not is_blank_or_separator(ln.text)
            and (pid == CASH_CSV or not is_total_line(tokenize(ln.text)))
        )
    ]
    if len(body) > ctx.max_rows:
        return preview._failed(
            kind, decoded, [preview._mk(ctx, "IMPORT_TOO_MANY_ROWS", limit=ctx.max_rows)], **common
        )
    findings = []
    if ctx.duplicate_file:
        findings.append(preview._mk(ctx, "IMPORT_DUPLICATE_FILE", **ctx.duplicate_file))
    if not body:
        findings.append(preview._mk(ctx, "IMPORT_NO_DATA_ROWS"))
    starts = [t.col for t in tokenize(text)] if pid == CASH_TDX else []
    occurrences: Counter[str] = Counter()
    seen: dict[str, int] = {}
    days: list[dt.date] = []
    rows: list[preview.RowResult] = []
    for ln in body:
        r = preview.RowResult(ln.row_no, "cash_movement")
        if ln.text is None:
            r.findings = [
                preview._mk(
                    ctx, "IMPORT_ROW_DECODE_ERROR", row_no=r.row_no, encoding=decoded.encoding
                )
            ]
        else:
            cells = _cells(ln.text, pid, starts)
            if len(cells) != len(names):
                r.findings = [preview._mk(ctx, "IMPORT_ROW_COLUMN_MISMATCH", row_no=r.row_no)]
            else:
                values = {
                    known[n].field: v for n, v in zip(names, cells, strict=True) if n in known
                }
                day = _normalize(r, values, ctx, start, end)
                if day is not None:
                    days.append(day)
                if r.normalized is not None:
                    _dedup(r, r.normalized, ctx, values.get("serial_no"), occurrences, seen)
        if r.status != "skipped":
            r.status = preview._row_status(r)
        rows.append(r)
    if source is None and days:
        start, end, source = min(days), max(days), "inferred"
    future = end is not None and end > ctx.today
    if end is not None and future:
        findings.append(
            preview._mk(ctx, "IMPORT_FUTURE_DATE", field="coverage_to", value=end.isoformat())
        )
    return preview.Preview(
        "failed" if future else "previewed",
        kind,
        pid,
        spec.version,
        decoded.encoding,
        decoded.confidence,
        1.0,
        columns,
        findings,
        rows,
        coverage_from=start,
        coverage_to=end,
        coverage_source=source,
    )


def _normalize(
    r: preview.RowResult,
    v: dict[str, str],
    ctx: preview.PreviewContext,
    start: dt.date | None,
    end: dt.date | None,
) -> dt.date | None:
    def add(code: str, **params: Any) -> None:  # noqa: ANN401
        r.findings.append(preview._mk(ctx, code, row_no=r.row_no, **params))

    raw = to_halfwidth(v["occurred_on"])
    day = preview._parse_date(
        raw[:4] + raw[5:7] + raw[8:] if len(raw) == 10 and raw[4] == raw[7] == "-" else raw
    )
    if day is None or (start is not None and end is not None and not start <= day <= end):
        add(
            "IMPORT_INVALID_DATE",
            field="occurred_on",
            value=day.isoformat() if day else "（已隐藏）",
        )
    elif "currency" in v and v["currency"] not in {"人民币", "CNY"}:
        add("IMPORT_UNSUPPORTED_CURRENCY", currency="非人民币")
        r.status = "skipped"
    elif v["biz_type_raw"] not in BIZ:
        add("IMPORT_UNKNOWN_BIZ_TYPE", biz="未识别")
    else:
        amount = preview._num(v["amount"])
        valid_time, time = preview._parse_time(v.get("occurred_time", ""))
        if not amount or amount.copy_abs() >= Decimal("1e16") or amount != round(amount, 4):
            add("IMPORT_INVALID_NUMBER", field="amount", value="（已隐藏）")
        elif not valid_time:
            add("IMPORT_INVALID_TIME", field="occurred_time", value="（已隐藏）")
        else:
            biz = v["biz_type_raw"]
            balance = preview._num(v.get("balance_after", ""))
            r.normalized = {
                "occurred_on": day.isoformat(),
                "occurred_time": time.isoformat() if time else None,
                "kind": BIZ[biz],
                "amount": _decimal_text(amount.copy_abs()),
                "balance_after": None if balance is None else _decimal_text(balance),
                "biz_type_raw": biz,
            }
            r.raw_masked = "  ".join(
                str(r.normalized[k]) for k in ("occurred_on", "biz_type_raw", "amount")
            )
    return day


def _decimal_text(value: Decimal) -> str:
    whole, _, frac = format(value or Decimal(0), "f").partition(".")
    return f"{whole}.{frac.rstrip('0').ljust(2, '0')}"


def _occurred_at(n: dict[str, Any]) -> dt.datetime:
    return dt.datetime.combine(
        dt.date.fromisoformat(n["occurred_on"]),
        dt.time.fromisoformat(n["occurred_time"] or "00:00:00"),
        preview.BEIJING,
    )


def _dedup(
    r: preview.RowResult,
    n: dict[str, Any],
    ctx: preview.PreviewContext,
    serial: str | None,
    occurrences: Counter[str],
    seen: dict[str, int],
) -> None:
    if serial:
        key = preview._h(ctx.account_id, n["occurred_on"], n["kind"], serial)
    else:
        base = preview._h(
            ctx.account_id, _occurred_at(n), n["kind"], n["amount"], n["balance_after"]
        )
        occurrences[base] += 1
        key = f"{base}#{occurrences[base]}"
    r.dedup_key = key
    if key in seen:
        r.dedup_status = "duplicate_in_file"
        r.findings = [
            preview._mk(ctx, "IMPORT_DUPLICATE_IN_FILE", row_no=r.row_no, other_row_no=seen[key])
        ]
    elif key in ctx.existing_keys:
        r.dedup_status = "duplicate_in_db"
        r.findings = [
            preview._mk(
                ctx, "IMPORT_DUPLICATE_IN_DB", row_no=r.row_no, batch_id=ctx.existing_keys[key]
            )
        ]
    else:
        r.dedup_status = "new"
    seen.setdefault(key, r.row_no)


def write_cash(conn: Connection, batch: Row[Any], r: preview.RowResult) -> int:
    n = r.normalized or {}
    key = r.dedup_key if r.dedup_status == "new" else f"{r.dedup_key}#force:{batch.id}:{r.row_no}"
    stmt = (
        insert(cash_movements)
        .values(
            account_id=batch.account_id,
            import_batch_id=batch.id,
            dedup_key=key,
            kind=n["kind"],
            amount=Decimal(n["amount"]),
            occurred_at=_occurred_at(n),
        )
        .on_conflict_do_nothing(index_elements=["account_id", "dedup_key"])
        .returning(cash_movements.c.id)
    )
    return int(conn.execute(stmt).scalar() is not None)


def revert_cash(conn: Connection, batch: Row[Any], now: dt.datetime) -> None:
    # 待定（#516 退回 B2，等架构师新口径）：现删本批流水，跳过重复行的后批仍保留覆盖，未固化为验收
    conn.execute(delete(cash_movements).where(cash_movements.c.import_batch_id == batch.id))
    conn.execute(
        update(import_batches)
        .where(import_batches.c.id == batch.id)
        .values(status="reverted", reverted_at=now)
    )


def coverage_intervals(conn: Connection, account_id: UUID) -> list[tuple[dt.date, dt.date]]:
    b = import_batches.c
    intervals = conn.execute(
        select(b.coverage_from, b.coverage_to)
        .where(
            b.account_id == account_id,
            b.kind == "cash_movements",
            b.status == "committed",
            b.reverted_at.is_(None),
            b.coverage_from.is_not(None),
            b.coverage_to.is_not(None),
        )
        .order_by(b.coverage_from)
    )
    merged: list[tuple[dt.date, dt.date]] = []
    for start, end in intervals:
        if merged and (start - merged[-1][1]).days <= 1:
            first, last = merged[-1]
            merged[-1] = (first, max(last, end))
        else:
            merged.append((start, end))
    return merged


def is_covered(conn: Connection, account_id: UUID, day: dt.date) -> bool:
    return window_covered(conn, account_id, day, day)


def window_covered(conn: Connection, account_id: UUID, start: dt.date, end: dt.date) -> bool:
    return start <= end and any(
        a <= start <= end <= b for a, b in coverage_intervals(conn, account_id)
    )
