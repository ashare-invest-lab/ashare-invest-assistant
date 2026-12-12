"""共享行情 schema ``market``（plan §3.3「快照与共享行情」「实时」、§3A；T-O08 §13 对接）。

- 证券标识统一用文本 ``code``（如 ``600519.SH``），与 plan §3.3 和 ops policies.conf 的
  ``security_id/code`` 候选一致；plan §3A.6 的 ``security_id`` 不使用（不存在 uuid 证券实体）。
- hypertable（建表后由迁移 ``create_hypertable(..., create_default_indexes => false)`` 转换，
  chunk 间隔与 deploy/db/timescale/policies.conf 一致；压缩/保留/连续聚合由运维脚本负责）
  的主键与唯一约束都包含时间列（TimescaleDB 要求）。不从其他表建外键指向 hypertable。
- ``minute_bars.ts`` 是 **bar 结束时间**（契约 Bar.ts：09:31 表示 09:30–09:31 这一根）。
"""

from __future__ import annotations

from typing import Any, Final

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Identity,
    Index,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    Table,
    UniqueConstraint,
    column,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, ExcludeConstraint

from app.db.base import (
    MARKET,
    boolean,
    day,
    integer,
    jsonb,
    metadata,
    money,
    num,
    one_of,
    pk_uuid,
    text_array,
    ts,
    txt,
    uuid_col,
)
from app.schemas.enums import (
    BarAdjust,
    Board,
    ListingStatus,
    SectorKind,
    SecurityReconciliationKind,
    SecurityReconciliationSource,
    SecurityRiskFlag,
    SecurityType,
)


def _now(name: str) -> Column[Any]:
    return ts(name, nullable=False, default_now=True)


# 证券公开主数据，全站一份（v0.2.7 #19；不存公司全称）
securities = Table(
    "securities",
    metadata,
    txt("code", nullable=False, primary_key=True),
    txt("type", nullable=False),  # security_type；ETF 纳入但策略不运行（v0.2.7 Q3）
    txt("name", nullable=False),
    txt("exchange", nullable=False),
    txt("board"),
    day("list_date"),
    txt("listing_status"),
    _now("updated_at"),
    txt("list_date_basis"),
    day("delist_date"),
    txt("risk_flag"),
    txt("name_norm"),
    text_array("name_initials"),
    txt("master_source"),  # 来源待 plan 第 9 节问题 52 / T-A04
    ts("master_as_of"),
    day("missing_since"),  # T-B51：进入 missing_from_list 的快照日期
    day("last_seen_on"),  # T-B51：最近一次出现在交易所当前名单的快照日期
    jsonb("field_sources"),  # T-B51：字段 → exchange / cninfo
    one_of("exchange", ["SH", "SZ", "BJ"]),
    one_of("type", SecurityType),
    one_of("board", Board),
    one_of("listing_status", ListingStatus),
    one_of("list_date_basis", ["listing", "neeq_select"]),
    one_of("risk_flag", SecurityRiskFlag),
    schema=MARKET,
)
Index("ix_securities_exchange_listing_status", securities.c.exchange, securities.c.listing_status)
# T-B51（plan 4.6.2）：原 name_norm / name_initials 上的 gin 索引已删除，
# 检索改走 security_search_terms


def _period_exclusion(table: str) -> ExcludeConstraint:
    """同一代码的有效期（半开区间 ``[valid_from, valid_until)``，null 表示至今）不得重叠。"""
    return ExcludeConstraint(
        (column("code"), "="),
        (text("daterange(valid_from, valid_until, '[)')"), "&&"),
        using="gist",
        name=f"ex_{table}_period",
    )


def _period_order(table: str) -> CheckConstraint:
    return CheckConstraint("valid_until IS NULL OR valid_until > valid_from", name="period_order")


MASTER_SNAPSHOT_SOURCES: Final = (
    "mairui_list",
    "sse_list",
    "sse_delist",
    "szse_list",
    "szse_delist",
    "szse_rename",
    "bse_list",
    "bse_delist",
    "bse_code_map",
    "cninfo",
    "akshare",
)
MASTER_REJECT_REASONS: Final = ("empty", "drop_pct", "key_missing", "parse_error")
MASTER_RUN_TRIGGERS: Final = ("beat_1800", "beat_0730", "manual", "bootstrap")
SEARCH_TERM_KINDS: Final = (
    "name",
    "name_initials",
    "former_name",
    "former_initials",
    "former_code",
)
LISTING_STATUS_REASONS: Final = (
    "exchange_list",
    "exchange_delist_list",
    "missing_from_list",
    "mairui_list",
)
RECONCILIATION_FIELDS: Final = ("name", "list_date", "delist_date", "exchange", "board")

master_snapshots = Table(
    "master_snapshots",
    metadata,
    Column("id", BigInteger, Identity(always=False), primary_key=True),
    txt("source", nullable=False),
    txt("url", nullable=False),
    ts("fetched_at", nullable=False),
    day("trade_date", nullable=False),
    integer("row_count"),
    txt("sha256", nullable=False),
    txt("parse_status", nullable=False),
    txt("reject_reason"),
    txt("raw_path"),
    one_of("source", MASTER_SNAPSHOT_SOURCES),
    one_of("parse_status", ["ok", "rejected", "failed"]),
    one_of("reject_reason", MASTER_REJECT_REASONS),
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
    CheckConstraint("parse_status <> 'ok' OR reject_reason IS NULL", name="ok_no_reason"),
    UniqueConstraint("source", "sha256"),
    schema=MARKET,
    comment="交易所 / 巨潮 / AKShare 公开列表快照（plan 4.6.2；不含证书值）",
)
Index(
    "ix_master_snapshots_source_fetched_at",
    master_snapshots.c.source,
    master_snapshots.c.fetched_at.desc(),
)

master_runs = Table(
    "master_runs",
    metadata,
    Column("id", BigInteger, Identity(always=False), primary_key=True),
    ts("started_at", nullable=False, default_now=True),
    ts("finished_at"),
    txt("trigger", nullable=False),
    txt("status"),  # 运行中为 null
    Column(
        "snapshot_ids", ARRAY(BigInteger), nullable=False, server_default=text("'{}'::bigint[]")
    ),
    jsonb("stats", nullable=False, server_default=text("'{}'::jsonb")),
    one_of("trigger", MASTER_RUN_TRIGGERS),
    one_of("status", ["ok", "partial", "failed"]),
    schema=MARKET,
    comment="主数据同步运行记录（plan 4.6.2 / 4.6.5）",
)
Index("ix_master_runs_started_at", master_runs.c.started_at.desc())

security_name_history = Table(
    "security_name_history",
    metadata,
    txt("code", nullable=False),
    txt("name", nullable=False),
    day("valid_from", nullable=False),
    day("valid_until"),
    txt("source", nullable=False),
    Column("snapshot_id", BigInteger),
    _now("recorded_at"),
    PrimaryKeyConstraint("code", "valid_from"),
    one_of("source", ["szse_ssgsgmxx", "exchange_diff"]),
    _period_order("security_name_history"),
    _period_exclusion("security_name_history"),
    ForeignKeyConstraint(["code"], ["market.securities.code"]),
    ForeignKeyConstraint(["snapshot_id"], ["market.master_snapshots.id"]),
    schema=MARKET,
    comment="简称历史 / 曾用名（契约 SecurityProfile.former_names；plan 4.6.2）",
)
Index("ix_security_name_history_name", security_name_history.c.name)

security_code_history = Table(
    "security_code_history",
    metadata,
    txt("code", nullable=False),
    txt("old_code", nullable=False),
    day("valid_from", nullable=False),
    day("valid_until"),
    txt("source", nullable=False),
    _now("recorded_at"),
    PrimaryKeyConstraint("code", "valid_from"),
    UniqueConstraint("old_code"),
    CheckConstraint("old_code <> code", name="differs"),
    one_of("source", ["bse_code_map"]),
    _period_order("security_code_history"),
    _period_exclusion("security_code_history"),
    ForeignKeyConstraint(["code"], ["market.securities.code"]),
    schema=MARKET,
    comment="旧代码 → 当前代码（北交所代码对照；SecurityProfile.code_history、former_code）",
)

security_risk_flag_history = Table(
    "security_risk_flag_history",
    metadata,
    txt("code", nullable=False),
    txt("risk_flag"),
    day("valid_from", nullable=False),
    day("valid_until"),
    Column("snapshot_id", BigInteger),
    _now("recorded_at"),
    PrimaryKeyConstraint("code", "valid_from"),
    one_of("risk_flag", SecurityRiskFlag),
    _period_order("security_risk_flag_history"),
    _period_exclusion("security_risk_flag_history"),
    ForeignKeyConstraint(["code"], ["market.securities.code"]),
    ForeignKeyConstraint(["snapshot_id"], ["market.master_snapshots.id"]),
    schema=MARKET,
    comment="风险警示变化历史（risk_flag 为 null 表示摘帽）",
)

security_listing_status_history = Table(
    "security_listing_status_history",
    metadata,
    txt("code", nullable=False),
    txt("listing_status", nullable=False),
    day("valid_from", nullable=False),
    day("valid_until"),
    Column("snapshot_id", BigInteger),
    txt("reason", nullable=False),
    _now("recorded_at"),
    PrimaryKeyConstraint("code", "valid_from"),
    one_of("listing_status", ListingStatus),
    one_of("reason", LISTING_STATUS_REASONS),
    _period_order("security_listing_status_history"),
    _period_exclusion("security_listing_status_history"),
    ForeignKeyConstraint(["code"], ["market.securities.code"]),
    ForeignKeyConstraint(["snapshot_id"], ["market.master_snapshots.id"]),
    schema=MARKET,
    comment="上市状态历史（plan 4.6.1 / 4.6.2）",
)

security_search_terms = Table(
    "security_search_terms",
    metadata,
    Column("id", BigInteger, Identity(always=False), primary_key=True),
    txt("code", nullable=False),
    txt("term_kind", nullable=False),
    txt("term", nullable=False),
    txt("source_name", nullable=False),
    boolean("is_st_stripped", nullable=False, server_default=text("false")),
    Column("variant_rank", SmallInteger, nullable=False, server_default=text("0")),
    Column("generator_version", SmallInteger, nullable=False),
    one_of("term_kind", SEARCH_TERM_KINDS),
    CheckConstraint("variant_rank >= 0", name="variant_rank"),
    UniqueConstraint("code", "term_kind", "term", "source_name"),
    ForeignKeyConstraint(["code"], ["market.securities.code"], ondelete="CASCADE"),
    schema=MARKET,
    comment="搜索词条（plan 4.6.3；契约 §7.3 /securities/search）",
)
Index(
    "ix_security_search_terms_term_pattern",
    security_search_terms.c.term,
    postgresql_ops={"term": "text_pattern_ops"},
)
Index(
    "ix_security_search_terms_term_trgm",
    security_search_terms.c.term,
    postgresql_using="gin",
    postgresql_ops={"term": "gin_trgm_ops"},
    postgresql_where=text("term_kind IN ('name', 'former_name')"),
)
Index("ix_security_search_terms_code", security_search_terms.c.code)

security_reconciliation_diffs = Table(
    "security_reconciliation_diffs",
    metadata,
    Column("id", BigInteger, Identity(always=False), primary_key=True),
    txt("kind", nullable=False),
    txt("source", nullable=False),
    txt("security_code", nullable=False),  # vendor_unknown 的代码不在 securities，不设外键
    txt("source_name"),
    txt("field"),
    txt("master_value"),
    txt("source_value"),
    # 只有 mairui_* 有；不设外键（证书删除后差异行仍可读，licence_owner 给 null）
    uuid_col("source_licence_id"),
    day("first_seen_on", nullable=False),
    day("last_seen_on", nullable=False),
    integer("seen_days", nullable=False, server_default=text("1")),
    txt("status", nullable=False, server_default=text("'open'")),
    day("resolved_on"),
    one_of("kind", SecurityReconciliationKind),
    one_of("source", SecurityReconciliationSource),
    one_of("field", RECONCILIATION_FIELDS),
    one_of("status", ["open", "resolved"]),
    CheckConstraint(
        "(source IN ('mairui_lists', 'mairui_real_all')) = (source_licence_id IS NOT NULL)",
        name="licence_only_mairui",
    ),
    CheckConstraint("(kind = 'field_mismatch') = (field IS NOT NULL)", name="field_only_mismatch"),
    CheckConstraint("(status = 'resolved') = (resolved_on IS NOT NULL)", name="resolved_on"),
    CheckConstraint("last_seen_on >= first_seen_on AND seen_days >= 1", name="seen"),
    schema=MARKET,
    comment="证券主数据对账差异（plan 4.6.4；契约 §7.9）；kind=vendor_unknown 且 open = 隔离区",
)
Index(
    "uq_security_reconciliation_diffs_open",
    security_reconciliation_diffs.c.kind,
    security_reconciliation_diffs.c.source,
    security_reconciliation_diffs.c.security_code,
    security_reconciliation_diffs.c.field,
    security_reconciliation_diffs.c.source_licence_id,
    unique=True,
    postgresql_nulls_not_distinct=True,
    postgresql_where=text("status = 'open'"),
)
Index(
    "ix_security_reconciliation_diffs_status_last_seen",
    security_reconciliation_diffs.c.status,
    security_reconciliation_diffs.c.last_seen_on.desc(),
    security_reconciliation_diffs.c.id.desc(),
)

trading_calendar = Table(
    "trading_calendar",
    metadata,
    Column("date", Date, primary_key=True),
    Column("is_open", Boolean, nullable=False),
    txt("source"),  # mairui / reference / NULL for legacy rows
    ts("first_seen_at"),
    ts("fetched_at"),
    schema=MARKET,
)

daily_bars = Table(
    "daily_bars",
    metadata,
    txt("code", nullable=False),
    day("trade_date", nullable=False),
    txt("adj_type", nullable=False, server_default=text("'none'")),
    money("open"),
    money("high"),
    money("low"),
    money("close"),
    money("volume"),
    money("amount"),
    money("pre_close"),
    boolean("is_suspended"),
    txt("source"),
    uuid_col("source_licence_id"),
    _now("fetched_at"),
    PrimaryKeyConstraint("code", "trade_date", "adj_type"),
    one_of("adj_type", BarAdjust),
    CheckConstraint(
        "source IS NULL OR source IN ('fake', 'mairui', 'tdx_local', 'mairui_index')",
        name="source_allowed",
    ),
    schema=MARKET,
    comment="hypertable（trade_date，chunk 1 年）",
)

sw_l1_membership_snapshots = Table(
    "sw_l1_membership_snapshots",
    metadata,
    pk_uuid(),
    uuid_col("user_id", nullable=False),
    uuid_col("source_licence_id", nullable=False),
    txt("code", nullable=False),
    uuid_col("batch_id", nullable=False),
    integer("revision", nullable=False),
    uuid_col("tree_raw_payload_id", nullable=False),
    uuid_col("member_raw_payload_id", nullable=False),
    txt("industry_code"),
    txt("industry_name"),
    txt("issue"),
    ts("first_seen", nullable=False),
    ts("fetched_at", nullable=False),
    ts("effective_from", nullable=False),
    txt("content_fingerprint", nullable=False),
    UniqueConstraint("user_id", "source_licence_id", "code", "batch_id", "revision",
                     name="uq_sw_l1_batch_revision"),
    CheckConstraint(
        "revision > 0 AND first_seen >= fetched_at AND effective_from > fetched_at "
        "AND tree_raw_payload_id <> member_raw_payload_id "
        "AND ((industry_code IS NOT NULL AND industry_name IS NOT NULL AND issue IS NULL) "
        "OR (industry_code IS NULL AND industry_name IS NULL AND issue IS NOT NULL))",
        name="sw_l1_binding",
    ),
    schema=MARKET,
)


daily_bar_final_evidence = Table(
    "daily_bar_final_evidence",
    metadata,
    pk_uuid(),
    txt("code", nullable=False),
    day("trade_date", nullable=False),
    txt("adj_type", nullable=False),
    one_of("adj_type", BarAdjust),
    txt("source", nullable=False),
    uuid_col("source_licence_id"),
    CheckConstraint(
        "(source = 'mairui' AND source_licence_id IS NOT NULL) OR "
        "(source IN ('fake','tdx_local') AND source_licence_id IS NULL)",
        name="source_licence_relation",
    ),
    *(money(k) for k in ("open", "high", "low", "close", "pre_close", "volume", "amount")),
    boolean("is_suspended"),
    txt("content_fingerprint", nullable=False),
    txt("relation", nullable=False),
    CheckConstraint("relation IN ('confirms','revises')", name="relation"),
    ts("base_fetched_at", nullable=False),
    ts("fetched_at", nullable=False),
    Column("recorded_at", DateTime(timezone=True), nullable=False,
           server_default=text("clock_timestamp()")),
    CheckConstraint(
        "base_fetched_at < ((trade_date + TIME '17:10') AT TIME ZONE 'Asia/Shanghai') AND "
        "fetched_at >= ((trade_date + TIME '17:10') AT TIME ZONE 'Asia/Shanghai')",
        name="finality",
    ),
    uuid_col("pipeline_run_id"),
    uuid_col("outbox_id"),
    uuid_col("receipt_id"),
    UniqueConstraint("code", "trade_date", "adj_type", "source", "source_licence_id",
                     name="uq_daily_final_owned"),
    Index("uq_daily_final_offline", "code", "trade_date", "adj_type", "source",
          unique=True, postgresql_where=text("source_licence_id IS NULL")),
    schema=MARKET,
)

# 契约 §3.3、§3.4 的字段与主键为约定（未验证）；两张表均不建 hypertable。
ex_rights_events = Table(
    "ex_rights_events",
    metadata,
    txt("code", nullable=False),
    day("ex_date", nullable=False),
    Column("cash_per_share", Numeric(20, 6), nullable=False),
    Column("rights_price", Numeric(20, 6), nullable=False),
    Column("bonus_ratio", Numeric(20, 6), nullable=False),
    Column("rights_ratio", Numeric(20, 6), nullable=False),
    txt("source", nullable=False),
    txt("snapshot_sha256", nullable=False),
    _now("registered_at"),
    PrimaryKeyConstraint("code", "ex_date", "snapshot_sha256"),
    one_of("source", ["tdx_gbbq", "mairui_jnfh"]),
    day("announced_on"),
    uuid_col("source_licence_id"),
    uuid_col("raw_payload_id", fk="market.raw_payloads.id"),
    CheckConstraint("source <> 'mairui_jnfh' OR (announced_on IS NOT NULL AND "
                    "source_licence_id IS NOT NULL AND raw_payload_id IS NOT NULL)",
                    name="jnfh_provenance"),
    CheckConstraint("snapshot_sha256 ~ '^[0-9a-f]{64}$'", name="snapshot_sha256_hex"),
    schema=MARKET,
)

minute_file_catalog = Table(
    "minute_file_catalog",
    metadata,
    txt("source", nullable=False),
    txt("code", nullable=False),
    txt("kind", nullable=False),
    day("date_from", nullable=False),
    day("date_to", nullable=False),
    txt("rel_path", nullable=False),
    txt("sha256", nullable=False),
    Column("row_count", BigInteger, nullable=False),
    txt("splice_segment", nullable=False),
    txt("generator", nullable=False),
    _now("registered_at"),
    PrimaryKeyConstraint("source", "code", "kind", "rel_path"),
    one_of("source", ["hf_1min", "tdx_local"]),
    one_of("kind", ["1m", "5m"]),
    one_of("splice_segment", ["hf_1m", "vipdoc_1m", "lc5"]),
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
    CheckConstraint("row_count >= 0", name="row_count_nonnegative"),
    CheckConstraint("date_from <= date_to", name="date_order"),
    CheckConstraint(
        "rel_path NOT LIKE '/%' AND position(chr(92) in rel_path) = 0 "
        "AND rel_path !~ '(^|/)[.][.](/|$)' AND position(':' in rel_path) = 0",
        name="rel_path_safe",
    ),
    schema=MARKET,
)


quotes_snapshot = Table(
    "quotes_snapshot",
    metadata,
    txt("code", nullable=False),
    ts("ts", nullable=False),
    money("price"),
    num("pct_change"),
    jsonb("payload"),
    txt("source"),
    uuid_col("source_licence_id"),
    uuid_col("row_id", nullable=False, server_default=text("gen_random_uuid()")),
    Column("revision", BigInteger, nullable=False, server_default=text("0")),
    txt("content_fingerprint"),
    num("volume"),
    money("amount"),
    boolean("is_suspended"),
    boolean("limit_up"),
    boolean("limit_down"),
    uuid_col("batch_id"),
    _now("fetched_at"),
    PrimaryKeyConstraint("row_id"),
    one_of("source", ["mairui"]),
    CheckConstraint(
        "(source IS NULL AND source_licence_id IS NULL) OR "
        "(source = 'mairui' AND source_licence_id IS NOT NULL) OR "
        "(source IS NOT NULL AND source <> 'mairui' AND source_licence_id IS NULL)",
        name="source_licence_relation",
    ),
    CheckConstraint("revision >= 0", name="revision_nonnegative"),
    schema=MARKET,
    comment="只保留当日 + 近 5 日（清理由后端定时任务做）",
)
Index(
    "ix_quotes_snapshot_licence_batch_ts",
    quotes_snapshot.c.source_licence_id,
    quotes_snapshot.c.batch_id,
    quotes_snapshot.c.ts,
    postgresql_include=["fetched_at", "code", "source"],
    postgresql_where=quotes_snapshot.c.batch_id.is_not(None),
)
Index(
    "ix_quotes_snapshot_licence_fetch",
    quotes_snapshot.c.source_licence_id,
    quotes_snapshot.c.fetched_at.desc(),
    postgresql_include=["code", "source", "batch_id", "ts"],
    postgresql_where=quotes_snapshot.c.batch_id.is_not(None),
)

Index(
    "uq_quotes_snapshot_ownership_licence_revision",
    quotes_snapshot.c.code,
    quotes_snapshot.c.ts,
    quotes_snapshot.c.source,
    quotes_snapshot.c.source_licence_id,
    quotes_snapshot.c.revision,
    unique=True,
    postgresql_where=text("source_licence_id IS NOT NULL AND source IN ('mairui')"),
)
Index(
    "uq_quotes_snapshot_ownership_offline_revision",
    quotes_snapshot.c.code,
    quotes_snapshot.c.ts,
    quotes_snapshot.c.source,
    quotes_snapshot.c.revision,
    unique=True,
    postgresql_where=text(
        "source_licence_id IS NULL AND source IN "
        "('tdx_local', 'pro_latest', 'pro_history', 'ssjy_more', 'ssjy_all', 'real_all')"
    ),
)
Index(
    "uq_quotes_snapshot_ownership_legacy",
    quotes_snapshot.c.code,
    quotes_snapshot.c.ts,
    unique=True,
    postgresql_where=text("source IS NULL AND source_licence_id IS NULL"),
)
Index(
    "uq_quotes_snapshot_fingerprint_licence",
    quotes_snapshot.c.code,
    quotes_snapshot.c.ts,
    quotes_snapshot.c.source,
    quotes_snapshot.c.source_licence_id,
    quotes_snapshot.c.content_fingerprint,
    unique=True,
    postgresql_where=text("source_licence_id IS NOT NULL AND source IN ('mairui')"),
)
Index(
    "uq_quotes_snapshot_fingerprint_offline",
    quotes_snapshot.c.code,
    quotes_snapshot.c.ts,
    quotes_snapshot.c.source,
    quotes_snapshot.c.source_licence_id,
    quotes_snapshot.c.content_fingerprint,
    unique=True,
    postgresql_where=text(
        "source_licence_id IS NULL AND source IN "
        "('tdx_local', 'pro_latest', 'pro_history', 'ssjy_more', 'ssjy_all', 'real_all')"
    ),
)

financial_reports = Table(
    "financial_reports",
    metadata,
    pk_uuid(),
    txt("code", nullable=False),
    txt("report_type", nullable=False),
    day("period_end", nullable=False),
    jsonb("payload", nullable=False),
    txt("payload_hash", nullable=False),
    day("announce_date"),
    ts("available_from"),
    _now("first_seen_at"),
    _now("last_seen_at"),
    one_of("report_type", ["balance", "income", "cashflow", "pershareindex"]),
    UniqueConstraint("code", "report_type", "period_end", "payload_hash"),
    schema=MARKET,
    comment="数据变化时新增行（保留重述历史，按 first_seen_at / available_from 做 as-of）",
)

fund_flows = Table(
    "fund_flows",
    metadata,
    txt("code", nullable=False),
    day("trade_date", nullable=False),
    jsonb("payload"),
    _now("fetched_at"),
    PrimaryKeyConstraint("code", "trade_date"),
    schema=MARKET,
    comment="hypertable（trade_date，chunk 1 年）",
)

factor_values = Table(
    "factor_values",
    metadata,
    txt("code", nullable=False),
    day("trade_date", nullable=False),
    txt("factor_id", nullable=False),
    num("value"),
    txt("calc_version"),
    _now("fetched_at"),
    ts("available_from"),
    _now("first_seen_at"),
    PrimaryKeyConstraint("code", "trade_date", "factor_id"),
    schema=MARKET,
    comment="hypertable（trade_date，chunk 1 个月：plan §3.3；§3A.6 写 1 年，内部冲突见报告）",
)

announcements = Table(
    "announcements",
    metadata,
    pk_uuid(),
    txt("code", nullable=False),
    ts("published_at", nullable=False),
    txt("title", nullable=False),
    txt("summary"),
    txt("url"),
    txt("category"),
    txt("level"),
    txt("source", nullable=False, server_default=text("'mairui'")),
    _now("first_seen_at"),
    UniqueConstraint("code", "published_at", "title"),
    schema=MARKET,
)
Index("ix_announcements_code_published", announcements.c.code, announcements.c.published_at.desc())

qa_items = Table(
    "qa_items",
    metadata,
    pk_uuid(),
    txt("code", nullable=False),
    txt("question", nullable=False),
    txt("answer"),
    ts("asked_at"),
    ts("answered_at"),
    _now("first_seen_at"),
    schema=MARKET,
)

market_events = Table(
    "market_events",
    metadata,
    pk_uuid(),
    txt("code"),
    txt("type", nullable=False),
    day("event_date", nullable=False),
    jsonb("payload"),
    _now("first_seen_at"),
    uuid_col("event_definition_id", fk="app.event_definitions.id"),
    txt("source", nullable=False, server_default=text("'rule'")),
    num("confidence"),
    txt("original_title"),
    txt("original_url"),
    txt("review_status"),
    one_of("source", ["rule", "llm"]),
    schema=MARKET,
)

realtime_quotes = Table(
    "realtime_quotes",
    metadata,
    txt("code", nullable=False),
    ts("ts", nullable=False),
    money("price"),
    money("open"),
    money("high"),
    money("low"),
    money("pre_close"),
    money("volume"),
    money("amount"),
    num("pct_change"),
    txt("source"),
    uuid_col("source_licence_id"),
    uuid_col("row_id", nullable=False, server_default=text("gen_random_uuid()")),
    Column("revision", BigInteger, nullable=False, server_default=text("0")),
    txt("content_fingerprint"),
    _now("fetched_at"),
    PrimaryKeyConstraint("ts", "row_id"),
    one_of("source", ["ssjy_more", "ssjy_all", "real_all"]),
    CheckConstraint(
        "(source IS NULL AND source_licence_id IS NULL) OR "
        "(source = 'mairui' AND source_licence_id IS NOT NULL) OR "
        "(source IS NOT NULL AND source <> 'mairui' AND source_licence_id IS NULL)",
        name="source_licence_relation",
    ),
    CheckConstraint("revision >= 0", name="revision_nonnegative"),
    schema=MARKET,
    comment="hypertable（ts=行情时间，chunk 1 天）；按分钟降采样",
)
Index(
    "uq_realtime_quotes_ownership_licence_revision",
    realtime_quotes.c.code,
    realtime_quotes.c.ts,
    realtime_quotes.c.source,
    realtime_quotes.c.source_licence_id,
    realtime_quotes.c.revision,
    unique=True,
    postgresql_where=text("source_licence_id IS NOT NULL AND source IN ('mairui')"),
)
Index(
    "uq_realtime_quotes_ownership_offline_revision",
    realtime_quotes.c.code,
    realtime_quotes.c.ts,
    realtime_quotes.c.source,
    realtime_quotes.c.revision,
    unique=True,
    postgresql_where=text(
        "source_licence_id IS NULL AND source IN "
        "('tdx_local', 'pro_latest', 'pro_history', 'ssjy_more', 'ssjy_all', 'real_all')"
    ),
)
Index(
    "uq_realtime_quotes_ownership_legacy",
    realtime_quotes.c.code,
    realtime_quotes.c.ts,
    unique=True,
    postgresql_where=text("source IS NULL AND source_licence_id IS NULL"),
)
Index(
    "uq_realtime_quotes_fingerprint_licence",
    realtime_quotes.c.code,
    realtime_quotes.c.ts,
    realtime_quotes.c.source,
    realtime_quotes.c.source_licence_id,
    realtime_quotes.c.content_fingerprint,
    unique=True,
    postgresql_where=text("source_licence_id IS NOT NULL AND source IN ('mairui')"),
)
Index(
    "uq_realtime_quotes_fingerprint_offline",
    realtime_quotes.c.code,
    realtime_quotes.c.ts,
    realtime_quotes.c.source,
    realtime_quotes.c.source_licence_id,
    realtime_quotes.c.content_fingerprint,
    unique=True,
    postgresql_where=text(
        "source_licence_id IS NULL AND source IN "
        "('tdx_local', 'pro_latest', 'pro_history', 'ssjy_more', 'ssjy_all', 'real_all')"
    ),
)

# intraday-bars §1.3：新写入只用 mairui、tdx_local；pro_* 只为兼容基线保留（0034）。
MINUTE_BAR_SOURCES = ("pro_latest", "pro_history", "mairui", "tdx_local")

minute_bars = Table(
    "minute_bars",
    metadata,
    txt("code", nullable=False),
    ts("ts", nullable=False, comment="bar 结束时间（契约 Bar.ts）：09:31 表示 09:30–09:31"),
    money("open"),
    money("high"),
    money("low"),
    money("close"),
    money("volume"),
    money("amount"),
    txt("source"),
    _now("fetched_at"),
    uuid_col("source_licence_id"),
    uuid_col("row_id", nullable=False, server_default=text("gen_random_uuid()")),
    Column("revision", BigInteger, nullable=False, server_default=text("0")),
    txt("content_fingerprint"),
    boolean("is_final"),
    PrimaryKeyConstraint("ts", "row_id"),
    one_of("source", MINUTE_BAR_SOURCES),
    CheckConstraint(
        "(source IS NULL AND source_licence_id IS NULL) OR "
        "(source = 'mairui' AND source_licence_id IS NOT NULL) OR "
        "(source IS NOT NULL AND source <> 'mairui' AND source_licence_id IS NULL)",
        name="source_licence_relation",
    ),
    CheckConstraint("revision >= 0", name="revision_nonnegative"),
    schema=MARKET,
    comment="hypertable（ts，chunk 1 天）；ts 为 bar 结束时间",
)
Index(
    "uq_minute_bars_ownership_licence_revision",
    minute_bars.c.code,
    minute_bars.c.ts,
    minute_bars.c.source,
    minute_bars.c.source_licence_id,
    minute_bars.c.revision,
    unique=True,
    postgresql_where=text("source_licence_id IS NOT NULL AND source IN ('mairui')"),
)
Index(
    "uq_minute_bars_ownership_offline_revision",
    minute_bars.c.code,
    minute_bars.c.ts,
    minute_bars.c.source,
    minute_bars.c.revision,
    unique=True,
    postgresql_where=text(
        "source_licence_id IS NULL AND source IN "
        "('tdx_local', 'pro_latest', 'pro_history', 'ssjy_more', 'ssjy_all', 'real_all')"
    ),
)
Index(
    "uq_minute_bars_ownership_legacy",
    minute_bars.c.code,
    minute_bars.c.ts,
    unique=True,
    postgresql_where=text("source IS NULL AND source_licence_id IS NULL"),
)
Index(
    "uq_minute_bars_fingerprint_licence",
    minute_bars.c.code,
    minute_bars.c.ts,
    minute_bars.c.source,
    minute_bars.c.source_licence_id,
    minute_bars.c.content_fingerprint,
    unique=True,
    postgresql_where=text("source_licence_id IS NOT NULL AND source IN ('mairui')"),
)
Index(
    "uq_minute_bars_fingerprint_offline",
    minute_bars.c.code,
    minute_bars.c.ts,
    minute_bars.c.source,
    minute_bars.c.source_licence_id,
    minute_bars.c.content_fingerprint,
    unique=True,
    postgresql_where=text(
        "source_licence_id IS NULL AND source IN "
        "('tdx_local', 'pro_latest', 'pro_history', 'ssjy_more', 'ssjy_all', 'real_all')"
    ),
)

# T-B133 / 0034：只存通达信 .lc5 历史；以后的 5 分钟线读取时由 1 分钟聚合（intraday-bars §2.2）。
minute_opening_auctions = Table(
    "minute_opening_auctions",
    metadata,
    txt("code", nullable=False),
    ts("ts", nullable=False),
    txt("source", nullable=False),
    uuid_col("source_licence_id", nullable=False),
    ts("fetched_at", nullable=False),
    Column("revision", BigInteger, nullable=False),
    txt("content_fingerprint", nullable=False),
    boolean("is_final", nullable=False),
    money("open", nullable=False),
    money("high", nullable=False),
    money("low", nullable=False),
    money("close", nullable=False),
    money("volume"),
    money("amount"),
    ForeignKeyConstraint(
        ["source_licence_id"], ["app.user_data_licences.id"], ondelete="CASCADE",
    ),
    PrimaryKeyConstraint("code", "ts", "source", "source_licence_id", "revision"),
    UniqueConstraint(
        "code", "ts", "source", "source_licence_id", "content_fingerprint",
        name="uq_minute_opening_auction_fingerprint",
    ),
    one_of("source", ["mairui"]),
    CheckConstraint("revision >= 0", name="revision_nonnegative"),
    CheckConstraint("NOT is_final", name="finality_unverified"),
    CheckConstraint(
        "CAST(ts AT TIME ZONE 'Asia/Shanghai' AS time) = TIME '09:30:00'",
        name="opening_timestamp",
    ),
    schema=MARKET,
)

minute5_bars = Table(
    "minute5_bars",
    metadata,
    txt("code", nullable=False),
    ts("ts", nullable=False, comment="bar 结束时间：09:35 表示 09:30–09:35"),
    money("open"),
    money("high"),
    money("low"),
    money("close"),
    money("volume"),
    money("amount"),
    txt("source"),
    uuid_col("source_licence_id"),
    _now("fetched_at"),
    uuid_col("row_id", nullable=False, server_default=text("gen_random_uuid()")),
    Column("revision", BigInteger, nullable=False, server_default=text("0")),
    txt("content_fingerprint"),
    boolean("is_final"),
    PrimaryKeyConstraint("ts", "row_id"),
    one_of("source", MINUTE_BAR_SOURCES),
    CheckConstraint(
        "(source IS NULL AND source_licence_id IS NULL) OR "
        "(source = 'mairui' AND source_licence_id IS NOT NULL) OR "
        "(source IS NOT NULL AND source <> 'mairui' AND source_licence_id IS NULL)",
        name="source_licence_relation",
    ),
    CheckConstraint("revision >= 0", name="revision_nonnegative"),
    schema=MARKET,
    comment="hypertable（ts，chunk 7 天）；ts 为 bar 结束时间；只存通达信 .lc5 历史",
)
Index(
    "uq_minute5_bars_ownership_licence_revision",
    minute5_bars.c.code,
    minute5_bars.c.ts,
    minute5_bars.c.source,
    minute5_bars.c.source_licence_id,
    minute5_bars.c.revision,
    unique=True,
    postgresql_where=text("source_licence_id IS NOT NULL AND source IN ('mairui')"),
)
Index(
    "uq_minute5_bars_ownership_offline_revision",
    minute5_bars.c.code,
    minute5_bars.c.ts,
    minute5_bars.c.source,
    minute5_bars.c.revision,
    unique=True,
    postgresql_where=text(
        "source_licence_id IS NULL AND source IN "
        "('tdx_local', 'pro_latest', 'pro_history', 'ssjy_more', 'ssjy_all', 'real_all')"
    ),
)
Index(
    "uq_minute5_bars_ownership_legacy",
    minute5_bars.c.code,
    minute5_bars.c.ts,
    unique=True,
    postgresql_where=text("source IS NULL AND source_licence_id IS NULL"),
)
Index(
    "uq_minute5_bars_fingerprint_licence",
    minute5_bars.c.code,
    minute5_bars.c.ts,
    minute5_bars.c.source,
    minute5_bars.c.source_licence_id,
    minute5_bars.c.content_fingerprint,
    unique=True,
    postgresql_where=text("source_licence_id IS NOT NULL AND source IN ('mairui')"),
)
Index(
    "uq_minute5_bars_fingerprint_offline",
    minute5_bars.c.code,
    minute5_bars.c.ts,
    minute5_bars.c.source,
    minute5_bars.c.source_licence_id,
    minute5_bars.c.content_fingerprint,
    unique=True,
    postgresql_where=text(
        "source_licence_id IS NULL AND source IN "
        "('tdx_local', 'pro_latest', 'pro_history', 'ssjy_more', 'ssjy_all', 'real_all')"
    ),
)

feature_bars_daily = Table(
    "feature_bars_daily",
    metadata,
    txt("code", nullable=False),
    day("trade_date", nullable=False),
    txt("feature_set_version", nullable=False),
    jsonb("values", nullable=False),
    _now("computed_at"),
    PrimaryKeyConstraint("code", "trade_date", "feature_set_version"),
    schema=MARKET,
    comment="hypertable（trade_date，chunk 1 年）；唯一特征管线产出",
)

raw_payloads = Table(
    "raw_payloads",
    metadata,
    pk_uuid(),
    txt("endpoint", nullable=False, comment="接口路径模板，不含 licence"),
    txt("params_hash", nullable=False),
    _now("fetched_at"),
    txt("status"),
    jsonb("body"),
    txt("body_hash"),
    uuid_col("request_id"),
    uuid_col("batch_id"),
    Column("pinned", Boolean, nullable=False, server_default=text("false")),
    ts("index_projected_at", comment="指数正式投影提交后首次观察到的时刻"),
    CheckConstraint(
        "index_projected_at IS NULL OR (endpoint = '/hsindex/history/{code}/d/' "
        "AND status IS NOT DISTINCT FROM 'projected' AND index_projected_at >= fetched_at)",
        name="index_projection_visibility",
    ),
    schema=MARKET,
    comment="保留 90 天（被快照引用的 pinned=true 永久保留）",
)
Index("ix_raw_payloads_endpoint_params", raw_payloads.c.endpoint, raw_payloads.c.params_hash)

# Append-only observed index revisions. daily_bars projects the current OHLC;
# PIT reads select the latest revision actually observed by their cutoff.
index_daily_bar_versions = Table(
    "index_daily_bar_versions",
    metadata,
    txt("code", nullable=False),
    uuid_col("licence_id", nullable=False),
    day("trade_date", nullable=False),
    ts("seen_at", nullable=False),
    num("close", nullable=False),
    txt("bar_hash", nullable=False),
    uuid_col("raw_payload_id", nullable=False),
    PrimaryKeyConstraint("code", "licence_id", "trade_date", "seen_at"),
    ForeignKeyConstraint(["raw_payload_id"], ["market.raw_payloads.id"]),
    CheckConstraint(
        "seen_at >= ((trade_date + time '15:30') AT TIME ZONE 'Asia/Shanghai')",
        name="final_at",
    ),
    schema=MARKET,
)

# I-B2-5 / M12：按取数许可分隔的板块资金版本行，只追加。同一原回执重放不产生新行；迟到修订另起
# revision 并保留各自的实际到达时刻，较早截止时点的读取仍得到当时的值。来源没有主力口径、成交额
# 和涨跌家数，相应读端字段保持 NULL，不以 0 代替。
sector_fund_flows = Table(
    "sector_fund_flows",
    metadata,
    txt("kind", nullable=False, comment="industry=证监会行业；concept=概念板块"),
    day("trade_date", nullable=False),
    txt("sector_code", nullable=False, comment="来源板块代码 dm"),
    txt("source", nullable=False),
    uuid_col("source_licence_id", nullable=False, comment="取数所用数据证书"),
    ts("fetched_at", nullable=False, comment="本版本实际到达时刻"),
    ts("first_seen_at", nullable=False, comment="该证书下该板块该交易日首个版本的实际到达时刻"),
    ts("vendor_updated_at", nullable=False, comment="来源字段 t：服务端更新时间"),
    Column("revision", BigInteger, nullable=False),
    txt("content_fingerprint", nullable=False),
    txt("name", nullable=False, comment="来源字段 mc"),
    num("change_pct", comment="zdf 涨跌幅（%），原值不换算"),
    num("inflow", comment="lrzj 流入资金（元），原值不换算"),
    num("outflow", comment="lczj 流出资金（元），原值不换算"),
    num("net_inflow", comment="jlr 净流入（元），原值不换算"),
    num("net_inflow_pct", comment="jlrl 净流入率（%），原值不换算"),
    txt("leader_code", comment="lzgdm 领涨股代码"),
    txt("leader_name", comment="lzgmc 领涨股名称"),
    ForeignKeyConstraint(
        ["source_licence_id"], ["app.user_data_licences.id"], ondelete="CASCADE",
    ),
    PrimaryKeyConstraint(
        "kind", "trade_date", "sector_code", "source", "source_licence_id", "revision"
    ),
    UniqueConstraint(
        "kind", "trade_date", "sector_code", "source", "source_licence_id", "content_fingerprint",
        name="uq_sector_fund_flow_fingerprint",
    ),
    one_of("kind", SectorKind, name="kind"),
    one_of("source", ["mairui"], name="source"),
    CheckConstraint("revision >= 0", name="revision_nonnegative"),
    CheckConstraint("first_seen_at <= fetched_at", name="first_seen_not_after_receipt"),
    schema=MARKET,
)

# 0300 第一段：按取数许可分隔的财报版本行及其取数回执账本，只追加。结构沿用已受审的
# G-BE-READERS-4 P1 迁移 0047（#630 Grok／#670 ai.3），只带正式财报读口所需的三张表；
# 资金流版本表与观测表仍由原席掌握。每个版本行记下取得、入库、可读时刻与所属回执，
# 「截至某一截点本人是否已取得」由行内事实判定；修订链只能指向同一证书下同一业务键的版本。
_READER_VERSION_OWNER = ("source", "source_licence_id")
_READER_BATCH_KEY = (*_READER_VERSION_OWNER, "batch_id")
_READER_RECEIPT_KEY = (*_READER_BATCH_KEY, "receipt_id")
_READER_RECEIPT_OWNER_KEY = (*_READER_VERSION_OWNER, "receipt_id")
_READER_REQUEST_KEY = (
    *_READER_VERSION_OWNER,
    "dataset",
    "endpoint_template",
    "subject",
    "window_start",
    "window_end",
)
_FINANCIAL_VERSION_KEY = (
    *_READER_VERSION_OWNER,
    "issuer_id",
    "security_class",
    "report_type",
    "period_end",
)


def _reader_licence_fk(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["source_licence_id"],
        ["app.user_data_licences.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_licence",
    )


def _reader_shared_key_fk(
    table: str, name: str, target: str, key: tuple[str, ...]
) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        key,
        [f"market.{target}.{column}" for column in key],
        name=f"fk_{table}_{name}",
        deferrable=True,
        initially="DEFERRED",
    )


def _reader_owner_columns() -> tuple[Column[Any], ...]:
    return (txt("source", nullable=False), uuid_col("source_licence_id", nullable=False))


def _reader_ledger_columns() -> tuple[Column[Any], ...]:
    return (
        *_reader_owner_columns(),
        uuid_col("batch_id", nullable=False),
        txt("dataset", nullable=False),
        day("window_start", nullable=False),
        day("window_end", nullable=False),
    )


reader_ingest_batches = Table(
    "reader_ingest_batches",
    metadata,
    *_reader_ledger_columns(),
    ts("registered_at", nullable=False),
    PrimaryKeyConstraint(*_READER_BATCH_KEY),
    _reader_licence_fk("reader_ingest_batches"),
    CheckConstraint("source = 'mairui'", name="source"),
    one_of("dataset", ["fund_flow", "financial_report"]),
    CheckConstraint("window_start <= window_end", name="window_order"),
    schema=MARKET,
)

reader_ingest_receipts = Table(
    "reader_ingest_receipts",
    metadata,
    *_reader_ledger_columns(),
    uuid_col("receipt_id", nullable=False),
    txt("endpoint_template", nullable=False),
    txt("subject", nullable=False),
    ts("requested_at", nullable=False),
    ts("received_at"),
    txt("result"),
    txt("raw_hash"),
    txt("normalization_version"),
    ts("paused_at"),
    ts("committed_at"),
    PrimaryKeyConstraint(*_READER_RECEIPT_KEY),
    UniqueConstraint(*_READER_RECEIPT_OWNER_KEY, name="uq_reader_ingest_receipts_owner_receipt"),
    UniqueConstraint(*_READER_REQUEST_KEY, name="uq_reader_ingest_receipts_request"),
    _reader_shared_key_fk(
        "reader_ingest_receipts", "batch", "reader_ingest_batches", _READER_BATCH_KEY
    ),
    CheckConstraint("received_at >= requested_at", name="received_at"),
    CheckConstraint("raw_hash IS NULL OR raw_hash ~ '^[0-9A-Fa-f]{64}$'", name="raw_hash"),
    CheckConstraint("committed_at IS NULL OR received_at IS NOT NULL", name="committed_at"),
    schema=MARKET,
)


def _reader_version_evidence(
    table: str, available: str
) -> tuple[Column[Any] | CheckConstraint | ForeignKeyConstraint, ...]:
    return (
        *_reader_owner_columns(),
        integer("revision", nullable=False),
        jsonb("payload", nullable=False),
        txt("payload_hash", nullable=False),
        ts("first_seen_at", nullable=False),
        ts("fetched_at", nullable=False),
        ts("ingested_at", nullable=False),
        ts(available, nullable=False),
        ts("source_published_at"),
        uuid_col("batch_id", nullable=False),
        uuid_col("receipt_id", nullable=False),
        txt("observation_key", nullable=False),
        _reader_licence_fk(table),
        _reader_shared_key_fk(table, "receipt", "reader_ingest_receipts", _READER_RECEIPT_KEY),
        CheckConstraint("source = 'mairui'", name="source"),
        CheckConstraint("revision > 0", name="revision_positive"),
        CheckConstraint("payload_hash ~ '^[0-9a-f]{64}$'", name="payload_hash"),
        CheckConstraint(
            "first_seen_at <= fetched_at AND fetched_at <= ingested_at "
            f"AND ingested_at <= {available}",
            name="time_order",
        ),
        CheckConstraint(
            f"source_published_at IS NULL OR {available} >= source_published_at",
            name="source_published_at",
        ),
    )


financial_report_versions = Table(
    "financial_report_versions",
    metadata,
    *_reader_version_evidence("financial_report_versions", "available_from"),
    uuid_col("id", nullable=False),
    txt("code", nullable=False),
    txt("issuer_id", nullable=False),
    txt("security_class", nullable=False),
    txt("report_type", nullable=False),
    day("period_end", nullable=False),
    txt("report_period", nullable=False),
    day("announce_date", nullable=False),
    boolean("is_restated", nullable=False),
    uuid_col("supersedes_id"),
    txt("currency"),
    txt("amount_unit"),
    txt("accounting_basis_id"),
    txt("consolidation_scope_basis"),
    txt("restatement_chain_id"),
    PrimaryKeyConstraint(*_FINANCIAL_VERSION_KEY, "revision"),
    UniqueConstraint("id"),
    UniqueConstraint(
        *_FINANCIAL_VERSION_KEY, "id", name="uq_financial_report_versions_business_id"
    ),
    ForeignKeyConstraint(
        [*_FINANCIAL_VERSION_KEY, "supersedes_id"],
        [
            f"market.financial_report_versions.{column}"
            for column in (*_FINANCIAL_VERSION_KEY, "id")
        ],
        name="fk_financial_report_versions_supersedes",
    ),
    one_of("report_type", ["balance", "income", "cashflow", "pershareindex"]),
    one_of("report_period", ["q1", "h1", "q3", "fy"]),
    CheckConstraint("announce_date > period_end", name="announce_date"),
    CheckConstraint("jsonb_typeof(payload) = 'object'", name="payload_object"),
    CheckConstraint("NOT is_restated OR supersedes_id IS NOT NULL", name="restatement_supersedes"),
    CheckConstraint("supersedes_id IS NULL OR supersedes_id <> id", name="supersedes_not_self"),
    CheckConstraint("issuer_id <> ''", name="issuer_id_nonempty"),
    CheckConstraint("security_class <> ''", name="security_class_nonempty"),
    schema=MARKET,
)
Index(
    "ix_financial_report_versions_read",
    financial_report_versions.c.source,
    financial_report_versions.c.source_licence_id,
    financial_report_versions.c.code,
    financial_report_versions.c.report_type,
    financial_report_versions.c.period_end.desc(),
    financial_report_versions.c.available_from.desc(),
    financial_report_versions.c.revision.desc(),
)

_FINANCIAL_CAPITAL_KEY = (*_READER_VERSION_OWNER, "issuer_id", "security_class", "change_date")
financial_capital_versions = Table(
    "financial_capital_versions",
    metadata,
    *_reader_version_evidence("financial_capital_versions", "available_from"),
    uuid_col("id", nullable=False),
    txt("code", nullable=False),
    txt("issuer_id", nullable=False),
    txt("security_class", nullable=False),
    day("change_date", nullable=False),
    day("announce_date", nullable=False),
    boolean("is_restated", nullable=False),
    uuid_col("supersedes_id"),
    boolean("is_initial_backfill", nullable=False),
    txt("share_unit", nullable=False),
    PrimaryKeyConstraint(*_FINANCIAL_CAPITAL_KEY, "revision"),
    UniqueConstraint("id"),
    UniqueConstraint(
        *_FINANCIAL_CAPITAL_KEY, "id", name="uq_financial_capital_versions_business_id"
    ),
    ForeignKeyConstraint(
        [*_FINANCIAL_CAPITAL_KEY, "supersedes_id"],
        [f"market.financial_capital_versions.{key}" for key in (*_FINANCIAL_CAPITAL_KEY, "id")],
        ondelete="RESTRICT",
        name="fk_financial_capital_versions_supersedes",
    ),
    CheckConstraint(r"code ~ '^[0-9]{6}\.(SH|SZ)$'", name="code"),
    CheckConstraint("share_unit = 'share'", name="share_unit"),
    CheckConstraint("jsonb_typeof(payload) = 'object'", name="payload_object"),
    CheckConstraint("issuer_id <> ''", name="issuer_id_nonempty"),
    CheckConstraint("security_class <> ''", name="security_class_nonempty"),
    CheckConstraint("NOT is_restated OR supersedes_id IS NOT NULL", name="restatement_supersedes"),
    CheckConstraint(
        "(revision = 1 AND supersedes_id IS NULL) OR "
        "(revision > 1 AND supersedes_id IS NOT NULL AND supersedes_id <> id)",
        name="supersedes_chain",
    ),
    schema=MARKET,
)
Index(
    "ix_financial_capital_versions_read",
    financial_capital_versions.c.source,
    financial_capital_versions.c.source_licence_id,
    financial_capital_versions.c.code,
    financial_capital_versions.c.change_date.desc(),
    financial_capital_versions.c.revision.desc(),
)
Index(
    "ix_financial_capital_versions_receipt",
    *(financial_capital_versions.c[key] for key in _READER_RECEIPT_KEY),
)
