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
from sqlalchemy.engine import RowMapping

from app.db.tables.accounts import accounts, cash_movements, import_batches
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
    if tokens and starts and len(tokens) < len(starts) and all(t.col in starts for t in tokens):
        values = {t.col: t.text for t in tokens}
        return [values.get(col, "") for col in starts if col <= tokens[-1].col]
    return [t.text for t in tokens]


def _cash_total_line(text: str) -> bool:
    tokens = tokenize(text)
    return (
        is_total_line(tokens)
        and tokens[0].text.rstrip(":：") in {"合计", "本页合计", "总合计"}
        and not any(t.text in BIZ for t in tokens)
    )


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
    required = [c.name for c in spec.columns if c.required]
    missing = [n for n in required if n not in names]
    if missing:
        return preview._failed(
            kind,
            decoded,
            [preview._mk(ctx, "IMPORT_REQUIRED_COLUMN_MISSING", columns="、".join(missing))],
            **common,
        )
    last_required = max(i for i, name in enumerate(names) if name in required)
    short_rows_ambiguous = any(name not in required for name in names[:last_required])
    body = [
        ln
        for ln in lines[header + 1 :]
        if ln.text is None
        or (
            not is_blank_or_separator(ln.text)
            and (pid == CASH_CSV or not _cash_total_line(ln.text))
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
            r.findings.append(
                preview._mk(
                    ctx, "IMPORT_ROW_DECODE_ERROR", row_no=r.row_no, encoding=decoded.encoding
                )
            )
        else:
            cells = _cells(ln.text, pid, starts)
            if (
                not cells
                or len(cells) > len(names)
                or (short_rows_ambiguous and len(cells) < len(names))
            ):
                r.findings.append(preview._mk(ctx, "IMPORT_ROW_COLUMN_MISMATCH", row_no=r.row_no))
            else:
                values = {
                    known[n].field: v for n, v in zip(names, cells, strict=False) if n in known
                }
                day = _normalize(r, values, ctx, start, end)
                if day is not None:
                    days.append(day)
                if r.normalized is not None:
                    _dedup(r, r.normalized, ctx, values.get("serial_no"), occurrences, seen)
        if r.status == "ok":
            r.status = preview._row_status(r)
        rows.append(r)
    if source is None and days:
        start, end, source = min(days), max(days), "inferred"
    status = "previewed"
    if end is not None and end > ctx.today:
        status = "failed"
        findings.append(
            preview._mk(ctx, "IMPORT_FUTURE_DATE", field="coverage_to", value=end.isoformat())
        )
    return preview.Preview(
        status,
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
    raw = to_halfwidth(v.get("occurred_on", ""))
    day = preview._parse_date(
        raw[:4] + raw[5:7] + raw[8:] if len(raw) == 10 and raw[4] == raw[7] == "-" else raw
    )
    cny = v.get("currency", "CNY") in {"人民币", "CNY"}
    biz = v.get("biz_type_raw", "")
    kind = BIZ.get(biz)

    def add(code: str, **params: Any) -> None:  # noqa: ANN401
        r.findings.append(preview._mk(ctx, code, row_no=r.row_no, **params))

    if day is not None and start is not None and end is not None and not start <= day <= end:
        add(
            "IMPORT_INVALID_DATE", field="occurred_on", value=day.isoformat(), outside_coverage=True
        )
    elif not biz or (kind is not None and "amount" not in v):
        add("IMPORT_ROW_COLUMN_MISMATCH")
    elif kind is None:
        add("IMPORT_UNKNOWN_BIZ_TYPE", biz="未识别")
    elif day is None:
        add("IMPORT_INVALID_DATE", field="occurred_on", value="（已隐藏）")
    elif not cny:
        add("IMPORT_UNSUPPORTED_CURRENCY", currency="非人民币")
        r.status = "skipped"
    else:
        amount = preview._num(v["amount"])
        valid_time, time = preview._parse_time(v.get("occurred_time", ""))
        if not amount or amount.copy_abs() >= Decimal("1e16") or amount != round(amount, 4):
            add("IMPORT_INVALID_NUMBER", field="amount", value="（已隐藏）")
        elif not valid_time:
            add("IMPORT_INVALID_TIME", field="occurred_time", value="（已隐藏）")
        else:
            balance = preview._num(v.get("balance_after", ""))
            r.normalized = {
                "occurred_on": day.isoformat(),
                "occurred_time": time.isoformat() if time else None,
                "kind": kind,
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
    first = seen.setdefault(key, r.row_no)
    if first != r.row_no:
        r.dedup_status = "duplicate_in_file"
        finding = preview._mk(ctx, "IMPORT_DUPLICATE_IN_FILE", row_no=r.row_no, other_row_no=first)
    elif key in ctx.existing_keys:
        r.dedup_status = "duplicate_in_db"
        r.status = "warning"
        finding = preview._mk(
            ctx, "IMPORT_DUPLICATE_IN_DB", row_no=r.row_no, batch_id=ctx.existing_keys[key]
        )
    else:
        r.dedup_status = "new"
        return
    finding.update(resolution_choices=[], default_resolution=None, resolution=None)
    r.findings.append(finding)


def write_cash(conn: Connection, batch: Row[Any], rows: list[preview.RowResult]) -> int:
    if not rows:
        return 0
    # 同账户的确认串行；预览后才提交的同键流水也能读到原值。
    conn.execute(select(accounts.c.id).where(accounts.c.id == batch.account_id).with_for_update())
    c = cash_movements.c
    originals: dict[str | None, RowMapping] = {}
    for row in conn.execute(
        select(c.dedup_key, c.kind, c.amount, c.occurred_at)
        .join(import_batches, import_batches.c.id == c.import_batch_id)
        .where(c.account_id == batch.account_id, c.dedup_key.in_([r.dedup_key for r in rows]))
        .order_by(import_batches.c.created_at, import_batches.c.id)
    ).mappings():
        originals.setdefault(row["dedup_key"], row)
    values = []
    for r in rows:
        n = r.normalized or {}
        original = originals.get(r.dedup_key)
        values.append(
            {
                "account_id": batch.account_id,
                "import_batch_id": batch.id,
                "dedup_key": r.dedup_key,
                "kind": original["kind"] if original is not None else n["kind"],
                "amount": original["amount"] if original is not None else Decimal(n["amount"]),
                "occurred_at": original["occurred_at"] if original is not None else _occurred_at(n),
            }
        )
    stmt = insert(cash_movements).on_conflict_do_nothing(
        index_elements=["account_id", "import_batch_id", "dedup_key"]
    )
    return len(conn.execute(stmt.returning(c.id), values).all())


def revert_cash(conn: Connection, batch: Row[Any], now: dt.datetime) -> None:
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
