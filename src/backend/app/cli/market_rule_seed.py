"""Validate the pinned project rules offline. Only explicit segments may be registered."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Never
from uuid import uuid4
from zoneinfo import ZoneInfo

import yaml
from sqlalchemy import and_, create_engine, func, insert, or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.config_files import MarketRulesConfig, MarketRuleSegment
from app.db.tables.strategy import market_rule_versions as versions

SHA256 = "b380f5bda2814d84cbad7b65d4172c6835a8d521bd98aad3905db64544279c11"
# f868dbf0 committer time, never a replacement for the database write time.
SOURCE_COMMITTED_AT = dt.datetime(2026, 12, 3, 1, 7, 27, tzinfo=dt.UTC)
SOURCE = (
    "项目建模规则 config/market_rules.yaml@f868dbf0418d855612177f53f27d96e9d8f8f972"
    f" SHA256={SHA256} · docs/plan.md §2.13、§6.1"
)
NOTICE = (
    "全局规则，登记后不可修改或删除，不倒填可见时间。北交所整手未核实，"
    "科创步长部分核实，ETF 当日回转数据未接入，冲击成本待校准。"
    "个人佣金率留空。登记不代表交易所核验或交易授权。"
)
SHANGHAI = ZoneInfo("Asia/Shanghai")


class RegistrationError(ValueError):
    """Only fixed public reasons may be printed."""


def _rules(raw: bytes) -> dict[dt.date, str]:
    if type(raw) is not bytes or hashlib.sha256(raw).hexdigest() != SHA256:
        raise RegistrationError("整份规则文件与固定摘要不符")
    # Hash and decode the exact same bytes. Never accept runtime overrides or
    # caller-supplied models (even frozen models can contain mutable lists).
    doc = yaml.safe_load(raw)
    cfg = MarketRulesConfig.model_validate(doc)
    result = {}
    for model, item in zip(cfg.segments, doc["segments"], strict=True):
        if model.fees.commission_rate_default_pct is not None:
            raise RegistrationError("禁止为个人填入默认佣金率")
        body = json.dumps(item, sort_keys=True, allow_nan=False)
        if MarketRuleSegment.model_validate(json.loads(body)) != model:
            raise RegistrationError("规则段无法原样读回")
        result[model.effective_from] = body
    return result


def _dates(raw: list[str], rules: dict[dt.date, str]) -> set[dt.date]:
    days = {d for d in rules if d.isoformat() in raw}
    if len(days) != len(raw):
        raise RegistrationError("生效日重复、未知或格式不符")
    return days


def _apply(raw: bytes, dates: list[str], confirmation: str) -> int:
    if confirmation != SHA256 or not dates:
        raise RegistrationError("登记须确认固定 SHA256 并明确选择每个生效日")
    rules = _rules(raw)
    chosen = _dates(dates, rules)
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise RegistrationError("未配置 DATABASE_URL")
    engine = create_engine(dsn, isolation_level="READ COMMITTED", hide_parameters=True)
    try:
        with engine.begin() as conn:
            # Serialize even an empty registry, including non-CLI writers.
            conn.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
            conn.exec_driver_sql("LOCK TABLE app.market_rule_versions IN SHARE ROW EXCLUSIVE MODE")
            now: dt.datetime = conn.execute(select(func.clock_timestamp())).scalar_one()
            if now < SOURCE_COMMITTED_AT:
                raise RegistrationError("数据库时间早于固定规则来源")
            if max(rules) > now.astimezone(SHANGHAI).date():
                raise RegistrationError("规则文件含尚未生效的段")
            # Compare nested JSONB in PostgreSQL. Decoding an existing decimal
            # as a Python float could mask a small but real fee difference.
            col = versions.c
            match = or_(
                *(
                    and_(col.effective_from == d, col.rules == json.loads(body))
                    for d, body in rules.items()
                )
            )
            existing = set()
            query = select(col.effective_from, col.created_at, col.source_note, match.label("same"))
            for row in conn.execute(query):
                day = row.effective_from
                if (
                    row.same is not True
                    or day in existing
                    or row.source_note != SOURCE
                    or row.created_at.tzinfo is None
                    or not SOURCE_COMMITTED_AT <= row.created_at <= now
                ):
                    raise RegistrationError("库内存在不符的规则、出处或登记时间")
                existing.add(day)
            combined = existing | chosen
            # Readers take the latest effective row. Never extend an older
            # segment across a missing later boundary.
            if combined != {d for d in rules if d >= min(combined)}:
                raise RegistrationError("缺少后续生效段，旧规则会被错误沿用")
            pending = sorted(chosen - existing)
            if pending:
                batch = [
                    {
                        "id": uuid4(),
                        "effective_from": d,
                        "rules": json.loads(rules[d]),
                        "source_note": SOURCE,
                        "created_at": func.statement_timestamp(),
                    }
                    for d in pending
                ]
                query_insert = insert(versions).values(batch).returning(col.created_at)
                written = conn.execute(query_insert).scalars().all()
                if len(written) != len(pending) or any(t < now for t in written):
                    raise RegistrationError("未完整登记或数据库时间倒退")
            return len(pending)
    finally:
        engine.dispose()


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        self.exit(2, "规则登记参数无效，请用 --help 查看用法。\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=NOTICE, allow_abbrev=False)
    default = Path(__file__).resolve().parent / "../../../../config"
    parser.add_argument("--config-dir", type=Path, default=os.getenv("CONFIG_DIR") or default)
    parser.add_argument("--apply", action="store_true", help="将所选段共享给所有账户")
    parser.add_argument("--sha256", action="append", default=[], help="整份项目文件的 SHA256")
    parser.add_argument(
        "--effective-from", action="append", default=[], help="YYYY-MM-DD，可重复指定不同段"
    )
    args = parser.parse_args(argv)
    try:
        raw = (args.config_dir / "market_rules.yaml").read_bytes()
        rules = _rules(raw)
        if max(rules) > dt.datetime.now(SHANGHAI).date():
            raise RegistrationError("规则文件含尚未生效的段")
        if args.sha256 and args.sha256 != [SHA256]:
            raise RegistrationError("摘要确认重复或不符")
        selected = _dates(args.effective_from, rules)
        print(SOURCE, NOTICE, sep="\n")
        if not args.apply:
            print("离线预演，未检查库内冲突。登记后须连续覆盖至最新段。")
            print("生效日", *(d.isoformat() for d in sorted(selected or rules.keys())))
            return 0
        added = _apply(raw, args.effective_from, args.sha256[0] if args.sha256 else "")
        print(f"已登记 {added} 段，已有相同版本 {len(selected) - added} 段")
        return 0
    except RegistrationError as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, SQLAlchemyError, ValueError):
        print("读取或登记失败，未确认成功", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
