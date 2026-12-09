"""麦蕊收盘证据的只读预检和离线比对。

realtime_close 的 bulk 记录在库内，只保留观察字段。受控目录中每个 *.json 是一批原始回执：
{"endpoint":"api-245","licence_id":"<UUID>","trade_date":"YYYY-MM-DD",
 "requested_at":"<ISO 时间含时区>","fetched_at":"<ISO 时间含时区>",
 "rows":[{"dm":"<代码>","t":"<行情时间>","o":...,"h":...,"l":...,"p":...,
          "yc":...,"v":...,"cje":...,"pv":...}]}
pv 可缺。多份回执只取合格批中最早发送的一批，相同时按实收时间、文件名排序。
执行卡由 --card-dir 或 AIA_MAIRUI_CARD_DIR 指定，文件名为 <card_id>.json，必填字段为
{"card_id":"<1–64 位 ASCII 字母、数字、下划线或连字符>","licence_id":"<UUID>",
 "trade_date":"YYYY-MM-DD","design_version":"COLLECTION-DESIGN@e4459727","min_ref_coverage":0.95}。
覆盖率接受 [0.95, 1] 的 JSON 数字或数值字符串。显式 --min-ref-coverage 须等于卡值。
卡格式为后端暂定，未验证，待架构确认（DESIGN.md:83、91）。
--history-receipt-dir 中每份 api-247 单码原始回执使用以下格式，收发时间格式同上：
{"endpoint":"api-247","licence_id":"<UUID>","code":"<含交易所的标准代码>",
 "start":"YYYY-MM-DD","end":"YYYY-MM-DD","requested_at":"<发送>","fetched_at":"<实收>",
 "rows":[{"t":"YYYY-MM-DD","v":...}]}。
api-247 的实收须不晚于该码正式行的批末实收。优先最早的合格发送，同刻量冲突计证据不足。

已知限制（未验证，转 MR01-IMPL2）
B1 发布时点用 outbox 完成时刻代理，该时刻早于事务提交。
B2 请求与正式行版本无强绑定。
B4 历史上市状态表允许就地更新，板块取自主表，两者均非不可变版本。
进入证据判定后，预检/比对退出码因此恒为 11。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Never
from uuid import UUID

from sqlalchemy import Connection, Engine, text

from app.bj_offline_volume import _trade_date, history_identity_matches
from app.db.engine import engine_for
from app.marketdata import close_comparison as logic
from app.marketdata.daily_finality import BEIJING, final_at

DESIGN_VERSION = "COLLECTION-DESIGN@e4459727"  # 卡格式暂定、未验证，待架构确认。
CARD_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
MIN_REF_TOTAL = 1000  # COLLECTION-DESIGN:73
# 转 MR01-IMPL2，本 PR 不修；本 CLI 无法核验这三项，故一律判未达标。
KNOWN_LIMITATIONS = (
    ("B1", "发布时点用 outbox 完成时刻代理，该时刻早于事务提交"),
    ("B2", "请求与正式行版本无强绑定"),
    ("B4", "历史上市状态表允许就地更新，板块取自主表，两者均非不可变版本"),
)


@contextmanager
def read_only(engine: Engine) -> Iterator[Connection]:
    with engine.connect() as conn:
        conn.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            yield conn


# Compare the UUID as text: even a corrupt transport key must not abort the transaction.
_REQUESTS = text("""
    SELECT r.dedup_key, r.requested_at, r.finished_at,
           CASE WHEN o.status = 'done' THEN o.finished_at END AS published_at
    FROM ops.ingest_request_log r
    JOIN app.daily_bars_outbox o ON o.id::text = split_part(r.dedup_key, ':', 2)
    WHERE o.trade_date = :day AND o.source_licence_id = :licence
      AND r.licence_id = :licence AND r.endpoint_key = 'daily_bars.history'
      AND r.status = 'done' AND starts_with(r.dedup_key, 'transport:')
      AND right(r.dedup_key, length(:pre_send)) <> :pre_send
      AND r.requested_at >= :start AND r.requested_at < :end AND r.requested_at <= :as_of
    ORDER BY r.requested_at, r.id
""")

# app/db/tables/market.py:75–79、252–266 与 app/master/sync.py:659–676：按可见历史优先还原。
_ROSTER = text("""
    WITH roster AS (
        SELECT s.code, s.type, s.exchange, s.board,
               CASE WHEN h.listing_status IS NOT NULL THEN h.listing_status <> 'delisted'
                    WHEN s.updated_at <= :as_of THEN CASE
                        WHEN s.list_date > :day OR s.delist_date <= :day THEN false
                        WHEN s.list_date IS NOT NULL AND
                             (s.listing_status IS DISTINCT FROM 'delisted'
                              OR s.delist_date IS NOT NULL) THEN true
                    END
               END AS listed,
               COALESCE(h.listing_status,
                        CASE WHEN s.updated_at <= :as_of THEN s.listing_status END)
                   IN ('delisting_period', 'missing_from_list') AS listing_pending
        FROM market.securities s
        LEFT JOIN LATERAL (
            SELECT listing_status FROM market.security_listing_status_history
            WHERE code = s.code AND valid_from <= :day
              AND (valid_until IS NULL OR valid_until > :day) AND recorded_at <= :as_of
            ORDER BY recorded_at DESC, valid_from DESC LIMIT 1
        ) h ON true
    )
    SELECT s.code, s.type, s.exchange, s.board, s.listed IS NULL AS listing_unverified,
           s.listing_pending IS TRUE AS listing_pending, b.code AS bar_code, b.open, b.high, b.low,
           b.close, b.pre_close, b.volume, b.amount, b.is_suspended, b.fetched_at
    FROM roster s
    LEFT JOIN market.daily_bars b ON b.code = s.code AND b.trade_date = :day
      AND b.adj_type = 'none' AND b.source = 'mairui' AND b.source_licence_id = :licence
      AND b.fetched_at >= :start AND b.fetched_at < :end AND b.fetched_at <= :as_of
    WHERE s.listed IS DISTINCT FROM false
""")


def read_members(
    conn: Connection, day: dt.date, licence: UUID, as_of: dt.datetime
) -> dict[str, logic.Member]:
    params = {
        "day": day,
        "licence": licence,
        "as_of": as_of,
        "start": final_at(day),
        "pre_send": ":pre_send",
        "end": dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), BEIJING),
    }
    evidence: dict[str, tuple[dt.datetime, dt.datetime | None, dt.datetime | None]] = {}
    for key, requested, finished, published in conn.execute(_REQUESTS, params):
        if code := logic.transport_code(key, day):
            evidence.setdefault(code, (requested, finished, published))
    members = {}
    for row in conn.execute(_ROSTER, params).mappings():
        if row["type"] != "stock":
            # Retain identity only, so bare dm cannot alias a non-stock listing.
            members[row["code"]] = logic.Member("non_stock", None)
            continue
        ref = None
        if request := evidence.get(row["bar_code"]):
            requested, finished, published = request
            # daily_bars_consumer.py:1144 以 outbox 完成时刻代表发布，未验证（无独立发布时间列）。
            if (
                finished is not None
                and published is not None
                and requested <= finished <= row["fetched_at"] <= published <= as_of
            ):
                ref = dict(row)
        members[row["code"]] = logic.Member(
            logic.layer_for(row["exchange"], row["board"]),
            ref,
            row["listing_unverified"],
            row["listing_pending"],
        )
    return members


def read_json(path: Path) -> object:
    try:
        if not path.is_symlink() and path.is_file():
            return json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    except (OSError, ValueError, ArithmeticError, RecursionError):
        pass
    return None


def receipts(directory: Path | None) -> Iterator[dict[str, object]]:
    if directory and not directory.is_symlink() and directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            data = read_json(path)
            if isinstance(data, dict):
                yield data


def first_receipt(
    directory: Path | None, licence: UUID, day: dt.date, as_of: dt.datetime
) -> logic.Receipt | None:
    first = None
    for data in receipts(directory):
        receipt = logic.parse_receipt(data, licence, day, as_of)
        if receipt and (
            first is None or (receipt.requested, receipt.fetched) < (first.requested, first.fetched)
        ):
            first = receipt
    return first


def _history_lots(receipt: logic.Receipt, code: str, day: dt.date) -> set[Decimal]:
    values = []
    try:
        for row in receipt.rows:
            if not isinstance(row, dict):
                return set()
            if _trade_date(row.get("t")) != day:
                continue
            lots = logic.number(row.get("v"))
            if not history_identity_matches(code, row) or lots is None or lots < 0:
                return set()
            values.append(lots)
    except ValueError:
        return set()
    distinct = set(values)
    # 正式 parse_history 要求同一回执内交易日唯一；多种量另计冲突。
    return set() if len(values) > 1 and len(distinct) == 1 else distinct


def history_volumes(
    directory: Path,
    licence: UUID,
    day: dt.date,
    as_of: dt.datetime,
    ref_times: dict[str, dt.datetime],
) -> dict[str, Decimal | None]:
    """缺项表示没有合格回执，值为 None 表示同码原量冲突。"""
    # DESIGN.md:110；原始回执格式为后端暂定，未验证，待运维确认能否由旧采集留存。
    by_request: dict[tuple[str, dt.datetime], set[Decimal]] = {}
    for data in receipts(directory):
        code, start, end = data.get("code"), data.get("start"), data.get("end")
        if data.get("endpoint") != "api-247" or not isinstance(code, str) or code not in ref_times:
            continue
        if not isinstance(start, str) or not isinstance(end, str):
            continue
        try:
            st, et = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
        except ValueError:
            continue
        if start != st.isoformat() or end != et.isoformat() or not st <= day <= et:
            continue
        receipt = logic.visible_receipt(data, licence, day, min(as_of, ref_times[code]))
        if receipt and (lots := _history_lots(receipt, code, day)):
            by_request.setdefault((code, receipt.requested), set()).update(lots)
    selected: dict[str, Decimal | None] = {}
    for (code, _), volumes in sorted(by_request.items()):
        if len(volumes) > 1:
            selected[code] = None
        else:
            selected.setdefault(code, next(iter(volumes)))
    return selected


@dataclass
class Report:
    exit_code: int
    reason: str
    earliest_requested_at: str | None = None
    qualified_total: int = 0
    bj_listed: int = 0
    board_anomaly: int = 0
    layers: dict[str, logic.Coverage] | None = None
    comparison: dict[str, logic.Comparison] | None = None
    identities: dict[str, int] | None = None
    verdict_before_limitations: str | None = None


@dataclass
class ExecutionCard:
    licence: UUID
    minimum: Decimal


def check_card(args: argparse.Namespace) -> ExecutionCard | Report:
    if args.mode == "fetch-once":
        return Report(20, "fetch_once_disabled")
    if args.card_id and not CARD_ID.fullmatch(args.card_id):
        return Report(20, "card_unmatched")
    directory = args.card_dir
    if directory is None or directory.is_symlink() or not directory.is_dir():
        return Report(20, "card_registry_missing")
    try:
        licence = UUID((args.licence_id or "").strip())
    except ValueError:
        return Report(20, "licence_missing_or_invalid")
    if not args.card_id:
        return Report(20, "card_unmatched")
    data = read_json(directory / f"{args.card_id}.json")
    if (
        not isinstance(data, dict)
        or data.get("card_id") != args.card_id
        or data.get("licence_id") != str(licence)
        or data.get("trade_date") != args.trade_date.isoformat()
        or data.get("design_version") != DESIGN_VERSION
        or (minimum := logic.number(data.get("min_ref_coverage"))) is None
        or not logic.MIN_COVERAGE <= minimum <= 1
        or (args.min_ref_coverage is not None and logic.number(args.min_ref_coverage) != minimum)
    ):
        return Report(20, "card_unmatched")
    return ExecutionCard(licence, minimum)


def _evaluate(args: argparse.Namespace, card: ExecutionCard) -> Report:
    licence, day, as_of = card.licence, args.trade_date, args.as_of
    if args.command == "compare" and args.history_receipt_dir is None:
        return Report(11, "history_evidence_missing")
    with read_only(engine_for(os.environ["DATABASE_URL"])) as conn:
        if not conn.scalar(
            text("SELECT is_open FROM market.trading_calendar WHERE date = :day"), {"day": day}
        ):
            return Report(20, "not_trading_day")
        earliest = conn.scalar(
            text("""
            SELECT min(requested_at) FROM ops.ingest_request_log
            WHERE licence_id = :licence AND requested_at <= :as_of
        """),
            {"licence": licence, "as_of": as_of},
        )
        earliest = earliest.astimezone(BEIJING) if earliest else None
        if earliest is None or day < earliest.date():
            return Report(
                11, "log_history_insufficient", earliest.isoformat() if earliest else None
            )
        members = read_members(conn, day, licence, as_of)
    listed = Counter(member.layer for member in members.values())
    verified = [m for m in members.values() if not m.listing_unverified]
    unknown = Counter(m.layer for m in members.values() if m.listing_unverified)
    qualified = Counter(
        m.layer for m in verified if m.reference is not None and not m.ref_incomplete
    )
    incomplete = Counter(m.layer for m in verified if m.ref_incomplete)
    pending = Counter(m.layer for m in members.values() if m.listing_pending)
    counts = {
        k: (listed[k], qualified[k], incomplete[k], unknown[k], pending[k]) for k in logic.LAYERS
    }
    layers, total, status = logic.precheck(counts, card.minimum, MIN_REF_TOTAL)
    report = Report(
        status,
        "precheck_passed" if status == 0 else "precheck_insufficient",
        earliest.isoformat(),
        total,
        listed["bj"],
        listed["board_anomaly"],
        layers,
    )
    if status or args.command == "precheck":
        return report
    receipt = first_receipt(args.receipt_dir, licence, day, as_of)
    if receipt is None:
        report.exit_code, report.reason = 11, "receipt_missing"
        return report
    ref_times = {
        code: fetched
        for code, m in members.items()
        if m.reference and isinstance(fetched := m.reference.get("fetched_at"), dt.datetime)
    }
    compared, identities, report.exit_code = logic.compare(
        members,
        receipt,
        day,
        history_volumes(args.history_receipt_dir, licence, day, as_of, ref_times),
    )
    report.reason = {0: "passed", 10: "mismatch", 11: "insufficient_evidence"}[report.exit_code]
    report.identities = dict(identities)
    report.comparison = compared
    return report


def run(args: argparse.Namespace, card: ExecutionCard) -> Report:
    report = _evaluate(args, card)
    if report.exit_code in (0, 10, 11):
        report.verdict_before_limitations = report.reason
        if report.exit_code != 11:
            report.exit_code, report.reason = 11, "known_limitations_unresolved"
    return report


def markdown(report: Report) -> str:
    lines = [
        f"最早同证请求（北京时间）：{report.earliest_requested_at or '无'}",
        f"\n结果：{report.reason}（{report.exit_code}）",
    ]
    if report.layers:
        lines += [
            f"\n四层合格参照 {report.qualified_total} 只，北京市场 {report.bj_listed} 只，"
            f"板块异常 {report.board_anomaly} 只。",
            "\n| 层 | 上市 | 合格参照 | 缺参照 | 参照不完整 | 上市未核实 | "
            "整理期或名单缺席 | 覆盖率 | 判定 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
        for layer, c in report.layers.items():
            rate = f"{c.coverage:.2%}" if c.coverage is not None else "—"
            lines.append(
                f"| {layer} | {c.listed} | {c.qualified} | {c.ref_missing} | {c.ref_incomplete} "
                f"| {c.listing_unverified} | {c.listing_pending} | {rate} | {c.status} |"
            )
    if report.comparison:
        for layer, result in report.comparison.items():
            lines += [
                f"\n## {layer} · {result.status}\n",
                "| 字段 | 一致 | 分母 | 一致率 | 差异分布 |",
                "|---|---:|---:|---:|---|",
            ]
            for name, r in result.fields.items():
                rate = f"{r.rate:.2%}" if r.rate is not None else "—"
                diff = "，".join(f"{k}={v}" for k, v in sorted(r.differences.items()))
                lines.append(f"| {name} | {r.matched} | {r.compared} | {rate} | {diff or '—'} |")
            for label, dist in (
                ("逐码计数", result.counts),
                ("金额差分布", result.amount_delta),
                ("pv 分布", result.pv_distribution),
            ):
                lines.append(f"\n{label}：" + "，".join(f"{k}={v}" for k, v in dist.items()))
            if result.odd_lot_rate is not None:
                lines.append(f"零股占有效 pv：{result.odd_lot_rate:.2%}")
        lines.append(f"\n身份匹配计数：{json.dumps(report.identities)}")
    if report.verdict_before_limitations is not None:
        lines.append("\n## 已知限制（未达标，转 MR01-IMPL2）\n")
        lines.extend(f"- {code}：{description}" for code, description in KNOWN_LIMITATIONS)
    return "\n".join(lines) + "\n"


def report_json(report: Report) -> str:
    data: dict[str, object] = {
        "earliest_requested_at": report.earliest_requested_at,
        "exit_code": report.exit_code,
        "reason": report.reason,
        "qualified_total": report.qualified_total,
        "bj_listed": report.bj_listed,
        "board_anomaly": report.board_anomaly,
        "layers": {k: asdict(v) for k, v in (report.layers or {}).items()},
    }
    if report.verdict_before_limitations is not None:
        data["verdict_before_limitations"] = report.verdict_before_limitations
        data["known_limitations"] = [
            {
                "id": code,
                "status": "未达标",
                "description": description,
                "transferred_to": "MR01-IMPL2",
            }
            for code, description in KNOWN_LIMITATIONS
        ]
    if report.comparison:
        data["identities"] = report.identities
        data["comparison"] = {
            layer: {
                "status": r.status,
                "counts": dict(r.counts),
                "amount_delta": dict(r.amount_delta),
                "pv_distribution": dict(r.pv_distribution),
                "odd_lot_rate": r.odd_lot_rate,
                "fields": {
                    k: {
                        "matched": f.matched,
                        "compared": f.compared,
                        "rate": f.rate,
                        "differences": dict(f.differences),
                    }
                    for k, f in r.fields.items()
                },
            }
            for layer, r in report.comparison.items()
        }
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _aware(value: str) -> dt.datetime:
    stamp = logic.timestamp(value)
    if stamp is None:
        raise argparse.ArgumentTypeError("时间须为带时区的 ISO 时间")
    return stamp


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        label = message.removeprefix("argument ").partition(":")[0]
        if message.startswith("the following arguments are required: "):
            label = message.split(": ", 1)[1].split(", ", 1)[0]
        names = {name for action in self._actions for name in (action.dest, *action.option_strings)}
        self.exit(2, f"参数错误：{label if label in names else '未知参数'}\n")


def _run_once(args: argparse.Namespace) -> Report:
    checked = check_card(args)
    card = args.card_id if isinstance(checked, ExecutionCard) else "invalid-card"
    stamp = args.as_of.astimezone(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    directory = args.output_dir / f"{args.command}-{card}-{args.trade_date}-{stamp}"
    try:
        directory.mkdir(parents=True)
    except FileExistsError:
        return Report(20, "output_exists")
    with ExitStack() as rollback:
        rollback.callback(directory.rmdir)
        try:
            report = checked if isinstance(checked, Report) else run(args, checked)
        except Exception:  # noqa: BLE001 - CLI boundary; never expose rows, DSN or receipt data
            report = Report(30, "internal_error")
        with TemporaryDirectory(dir=directory) as temp:
            summary = Path(temp) / f"{args.command}.json"
            detail = Path(temp) / f"{args.command}.md"
            summary.write_text(report_json(report), encoding="utf-8")
            detail.write_text(markdown(report), encoding="utf-8")
            for path in (detail, summary):
                target = directory / path.name
                os.replace(path, target)
                rollback.callback(target.unlink)
        rollback.pop_all()
        return report


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(prog="mairui-close-compare")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("precheck", "compare"):
        command = commands.add_parser(name)
        command.add_argument("--trade-date", type=dt.date.fromisoformat, required=True)
        command.add_argument("--licence-id")
        command.add_argument("--card-id")
        command.add_argument(
            "--card-dir", type=Path, default=os.getenv("AIA_MAIRUI_CARD_DIR") or None
        )
        command.add_argument("--receipt-dir", type=Path)
        command.add_argument("--output-dir", type=Path, required=True)
        command.add_argument("--min-ref-coverage")
        command.add_argument("--as-of", type=_aware, default=dt.datetime.now(dt.UTC))
        command.set_defaults(mode=None)
        if name == "compare":
            command.add_argument("--history-receipt-dir", type=Path)
            command.add_argument("--mode", choices=("offline", "fetch-once"), default="offline")
    args = parser.parse_args(argv)
    try:
        report = _run_once(args)
    except OSError:
        report = Report(30, "output_error")
    limitations = ""
    if report.verdict_before_limitations is not None:
        limitations = " known_limitations=" + ",".join(code for code, _ in KNOWN_LIMITATIONS)
    print(
        f"{args.command} earliest_requested_at={report.earliest_requested_at or '-'} "
        f"exit={report.exit_code} reason={report.reason}{limitations}"
    )
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
