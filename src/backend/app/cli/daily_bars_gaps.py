"""Report read-only daily and minute gaps. Minute is_final only informs backtest reference."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from typing import Any

from app.db.engine import engine_for
from app.marketdata.daily_bars_gaps import EARLY_FINAL, scan


def _markdown(report: dict[str, Any]) -> str:
    batch = report["batch_counts"]
    gaps = batch["gap_count"]
    lines = [
        "# 行情缺口",
        f"查询时点 {report['as_of']}，已知开市日 {report['known_trading_days']}"
        f"/{report['requested_trading_days']}，requested_calls={report['requested_calls']}",
        f"\ngap_count（日线={gaps['daily']}，分钟={gaps['minute']}），"
        f"deduped_enqueued={batch['deduped_enqueued']}，requests={batch['requests']}，"
        f"receipts={batch['receipts']}，filled={batch['filled']}，"
        f"terminal_readable_target_days={batch['terminal_readable_target_days']}",
        "\n普通交易日按北京时间 09:31–11:30、13:01–15:00 的 240 个分钟结束标签计数，"
        "含 14:58、14:59、15:00。is_final 仅用于分钟回测参考，不影响缺口、完整或待核计数。",
    ]
    for key, label in (("current", "当前名单"), ("market", "沪深全市场"),
                       ("historical", "历史名单证据")):
        scope = report[key]
        lines += [
            "", f"## {label}", "",
            "| 交易日 | 频率 | 股票日分母 | 有行 | 终端可读 | 当时可回测（分钟仅供参考） |",
            "| --- | --- | ---: | ---: | --- | --- |",
        ]
        for row in [*scope["days"], {"date": "合计", **scope["totals"]}]:
            for kind, freq in (("daily", "日线"), ("minute", "分钟")):
                counts = row[kind]
                terminal = counts["terminal_readable"]
                readable = "unverified"
                if "bars" in terminal:
                    readable = (
                        f"{terminal['bars']} 根，已评估 {terminal['expected']}，"
                        f"缺 {terminal['missing']}，停牌 {terminal['suspended_symbol_days']}，"
                        f"特殊日 {terminal['special_session_symbol_days']}，"
                        f"待核 {terminal['pending_symbol_days']}"
                    )
                    readable += (
                        "（展示候选，unverified）" if kind == "minute"
                        else f"，早到待验证 {terminal['early_final_unverified_symbol_days']}"
                    )
                replay = counts["as_of_backtestable"]
                backtest = (f"{replay['bars']} 根候选（unverified）"
                            if "bars" in replay else "unverified")
                lines.append(
                    f"| {row['date']} | {freq} | {counts['denominator_symbol_days']} | "
                    f"{counts['has_rows']['rows']} | {readable} | {backtest} |"
                )
        gaps = scope.get("gap_intervals", {})
        if any(gaps.values()):
            lines += ["", "| 频率 | 代码 | 起始交易日 | 结束交易日 |",
                      "| --- | --- | --- | --- |"]
            lines.extend(f"| {kind} | {code} | {start} | {end} |"
                         for kind, codes in gaps.items()
                         for code, intervals in sorted(codes.items()) for start, end in intervals)
        for kind, counts in scope["totals"].items():
            for issue, count in sorted(counts["issues"].items()):
                if count:
                    lines.append(f"\n- {kind} · {issue} × {count}")
        if scope.get(EARLY_FINAL):
            lines.append(f"\n{EARLY_FINAL} 对应方案 early_not_final，"
                         "交易日北京时间 15:00 ≤ fetched_at < 17:10。")
        for row in scope.get(EARLY_FINAL, ()):
            lines.append(f"\n- {row['date']} · {row['code']} · 已有早到、最终值待验证"
                         f" · enqueue_eligible={str(row['enqueue_eligible']).lower()}")
        unknown_list_dates = scope["list_date_unknown"]
        if unknown_list_dates:
            lines += ["", "### 上市日未知（list_date_unknown）", ""]
            lines.extend(f"- {code} × {days} 日" for code, days in unknown_list_dates.items())
    lines += ["", "## 待核与例外", ""]
    lines.extend(f"- 特殊交易日 {day} · {evidence}" for day, evidence
                 in report["minute_policy"]["special_days"].items())
    lines.extend(f"- {issue} × {count}" for issue, count in report["issues"].items())
    lines.extend(f"- {day} · {issue}" for day, issue
                 in report["recovery_window_issues"].items())
    lines.extend(f"- {issue} · unverified" for issue in report["unverified"])
    return "\n".join(lines)


def main(argv: list[str] | None = None, *, now: dt.datetime | None = None) -> int:
    parser = argparse.ArgumentParser(prog="daily-bars-gaps", description="只读统计日线和分钟缺口")
    parser.add_argument("--days", type=int, default=20, help="开市日数量，默认 20")
    parser.add_argument("--format", choices=("json", "md", "both"), default="json")
    parser.add_argument("--special-minute-day", action="append", default=[],
                        metavar="YYYY-MM-DD=证据", help="有证据的特殊交易日，可重复指定")
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days 必须为正整数")
    special_days: dict[dt.date, str] = {}
    for entry in args.special_minute_day:
        label, _, evidence = entry.partition("=")
        try:
            day = dt.date.fromisoformat(label)
            if day.isoformat() != label or not evidence.strip() or day in special_days:
                raise ValueError
        except ValueError:
            parser.error("--special-minute-day 须为不重复的 YYYY-MM-DD=证据")
        special_days[day] = evidence.strip()
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL 未设置")
    with engine_for(url).connect() as conn:
        conn = conn.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
        report = scan(conn, args.days, now or dt.datetime.now(dt.UTC), special_days=special_days)
    if args.format != "md":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.format != "json":
        print(("\n" if args.format == "both" else "") + _markdown(report))
    return 0
