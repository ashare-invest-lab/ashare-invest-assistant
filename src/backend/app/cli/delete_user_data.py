# ruff: noqa: S608  # 拼接的只有本模块常量里的表名/条件与 pg_catalog 里的表名；值全部绑定参数
"""删除用户数据 CLI（plan §7.3「删除用户数据 CLI 规则」，T-B16-core / r2）。

用法::

    python -m app.cli delete-user-data --user-id <uuid>             # 默认 dry-run，只读
    python -m app.cli delete-user-data --user-id <uuid> --execute   # 需再输入完整 user-id 确认

规则（不设维护会话旁路：不用会话变量、不用 ``session_replication_role``）：

- **连接角色**（迁移 0013，plan §7.3 8a760d1）：以数据库角色 ``aia_maint`` 连接，DSN 来自密钥
  ``AIA_MAINT_DATABASE_URL_FILE``（文件内容为 DSN；``*_file`` 约定）。**只认这个文件**
  （review-a8e055b m1，T-B49）：不回落到 ``AIA_MAINT_DATABASE_URL`` 环境变量——设置了它即拒绝。
  ``--execute`` 时 ``current_user`` 不是 aia_maint → 拒绝。api / ingest 进程不持有这份凭据。
  dry-run（review-a8e055b m2）只允许 aia_maint 或**只读**连接：超级用户、库/表属主、服务账号
  （aia_api / aia_ingest）以及对 app/ops/market 任一表有写权限的角色一律拒绝。
  aia_maint 只多一项能力：把 ``users.status`` UPDATE 成 purging（触发器按 ``current_user`` 判断）；
  在其他不可变表上它和普通角色一样，只靠下面的数据状态门放行。
- **数据状态门**（迁移 0011/0013）：同一事务内「``users.status='purging'`` → 处理全部子表
  → 删除 users 行」。不可变表的触发器只对 purging 用户的行放行 DELETE / 规定的匿名化 UPDATE；
  INSERT 成 purging 一律拒绝；purging 行不能再改、只能删；按行的可延迟约束触发器在提交时发现本事务
  置为 purging 的那一行还在就报错，所以中途失败或忘删 users 行都提交不了。
- **物理删除**：个人财务数据及其派生数据（持仓、成交、导入批次与解析行、证书含密文、画像、自选、
  策略实例、candidate_signals 全部分区、signal_events、建议及用户动作、计划草稿及确认、风险事件、
  风控设置及历史、claims、symbol_horizon_assessments、日报、通知、会话……见 :data:`STEPS`）；
  ``market.*`` 中带 ``source_licence_id`` 列的表按该用户证书删除
  （当前库内尚无此列，运行时动态发现）；
  对应 Redis 键在提交后删除。
- **匿名化保留**：``app.audit_logs``、``app.account_reviews``、``ops.data_licence_events``、
  ``ops.ingest_request_log``：指向该用户的 user_id/actor_id/target_id 置 NULL；detail 去掉 PII 键、
  自由文本（reason/note/comment…，含管理员填写的）以及值/键名含该用户 id、证书行/画像/账户 id 的项
  （``app.purge_scrub_json(detail, ids)``）；``account_reviews.reason`` 置 NULL；ip_hash 置 NULL
  （库里只有 IP 的 HMAC，无法按 /24、/48 截断）；动作、时间、结果码、行数保留。
  触发器校验只改了这些列、且只改成规定值。
- **llm_calls**：引用列运行时从 pg_catalog 发现（指向 llm_calls 的外键、``llm_call_ids`` 一类
  uuid[] 列、``target_type/target_id`` 指向该用户对象）。只被该用户引用 → 物理删除；也被其他用户
  引用 → 保留元数据，清空 request_body/response_body/request_hash/validation_errors；
  无人引用的（市场级）不动。
- **data_snapshots**：``user_id`` 为该用户或 ``licence_id`` 为其证书的快照物理删除；
  user_id 为空的快照里若出现该用户标识 → 阻断（只允许市场级内容）。
- **Redis**：先 ``SessionStore.revoke_user``（执行前与提交后各一次），再按键名删除。
- **原始导入文件**：提交后删除 ``AIA_IMPORTS_DIR``（默认 ``/srv/aia/imports``）下属于该用户的文件；
  失败写入 ``ops.pending_file_purges``（path、attempts、last_error，无 user_id），下次运行先重试，
  dry-run 列出。
- 结束写一条审计 ``admin.user_data_deleted``，detail 只含各表行数。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import redis
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.auth.sessions import SessionStore
from app.db.engine import engine_for

AUDIT_ACTION: Final = "admin.user_data_deleted"
MAINT_ROLE: Final = "aia_maint"
MAINT_URL_ENV: Final = "AIA_MAINT_DATABASE_URL"
SERVICE_ROLES: Final = frozenset({"aia_api", "aia_ingest"})
DEFAULT_IMPORTS_DIR: Final = "/srv/aia/imports"

# ---- 子查询（:uid = 目标用户；:lids = 该用户全部证书行 id，含软删；其余绑定见 _bind） ----
ACC = "SELECT id FROM app.accounts WHERE user_id = :uid"
BATCH = "SELECT id FROM app.import_batches WHERE user_id = :uid"
SUGG = "SELECT id FROM app.suggestions WHERE user_id = :uid"
PLANS = "SELECT id FROM app.action_plans WHERE user_id = :uid"
PV = f"SELECT id FROM app.plan_versions WHERE plan_id IN ({PLANS})"
UID = "user_id = :uid"
#: plan §3.3/§7.3（8a760d1）：user_id 为空的 data_snapshots 只允许存市场级内容。执行前核查：
#: 这类快照的 items/known_events 里出现该用户的 id、账户 id、证书行 id（子串）或用户名
#: （完整字符串值）→ 阻断（写入方没填 user_id，需人工与架构师处理）。
SNAPSHOT_MENTIONS = (
    "user_id IS NULL AND licence_id IS NULL AND (items::text LIKE ANY (:snap_like) "
    "OR coalesce(known_events::text, '') LIKE ANY (:snap_like) "
    "OR EXISTS (SELECT 1 FROM jsonb_path_query(items, 'lax $.**') v "
    "WHERE jsonb_typeof(v) = 'string' AND v #>> '{}' = :username) "
    "OR EXISTS (SELECT 1 FROM jsonb_path_query(coalesce(known_events, 'null'), 'lax $.**') v "
    "WHERE jsonb_typeof(v) = 'string' AND v #>> '{}' = :username))"
)
SNAPSHOTS_OWNED = "user_id = :uid OR licence_id = ANY (:lids)"
#: 其他行里以文本保存、可能指向该用户或其对象的列（无外键；评审 45589c2 m2）
ID_LIKE = "LIKE ANY (:id_like)"


@dataclass(frozen=True)
class Step:
    """一步：``action`` ∈ delete / anonymize / unlink（清除指针或指向该用户的引用）。"""

    table: str
    action: str
    where: str
    set_sql: str | None = None  # UPDATE 的 SET 子句（anonymize / unlink）
    label: str | None = None

    @property
    def name(self) -> str:
        return self.label or self.table


def _d(table: str, where: str = UID, label: str | None = None) -> Step:
    return Step(table, "delete", where, label=label)


def _u(table: str, col: str, where: str, label: str | None = None) -> Step:
    return Step(table, "unlink", where, f"{col} = NULL", label=label or f"{table}.{col}")


#: 匿名化（必须最先做：audit 的 target_ref 需要证书/画像行还在；data_licence_events 先断开证书）
ANONYMIZE: Final[tuple[Step, ...]] = (
    Step(
        "app.audit_logs",
        "anonymize",
        "actor_id = :uid OR app.purge_target_ref(target_id, ARRAY[:uid]::uuid[]) "
        "OR app.purge_json_mentions(detail, CAST(:ref_ids AS text[]))",
        "actor_id = CASE WHEN actor_id = :uid THEN NULL ELSE actor_id END, "
        "target_id = CASE WHEN app.purge_target_ref(target_id, ARRAY[:uid]::uuid[]) "
        "THEN NULL ELSE target_id END, "
        "detail = app.purge_scrub_json(detail, CAST(:ref_ids AS text[])), "
        "ip_hash = CASE WHEN actor_id = :uid OR actor_id IS NULL THEN NULL ELSE ip_hash END",
    ),
    Step(
        "app.account_reviews",
        "anonymize",
        "user_id = :uid OR admin_id = :uid",
        "user_id = CASE WHEN user_id = :uid THEN NULL ELSE user_id END, "
        "admin_id = CASE WHEN admin_id = :uid THEN NULL ELSE admin_id END, "
        # plan §7.3（8a760d1）：reason 一律置 NULL（含管理员被删除时他写给别人的 reason）
        "reason = NULL",
    ),
    Step("ops.data_licence_events", "anonymize", UID, "user_id = NULL, licence_id = NULL"),
    # llm_calls 共享行（也被其他用户引用）：保留元数据，去掉正文/摘要/校验错误，解除指向该用户的
    # target；只被该用户引用的行在 LLM_DELETE 里物理删除（plan §7.3 8a760d1）
    Step(
        "app.llm_calls",
        "anonymize",
        "id = ANY (:llm_shared)",
        "request_body = NULL, response_body = NULL, request_hash = NULL, "
        "validation_errors = NULL, "
        "target_type = CASE WHEN target_id = ANY (:obj_ids) THEN NULL ELSE target_type END, "
        "target_id = CASE WHEN target_id = ANY (:obj_ids) THEN NULL ELSE target_id END",
        label="app.llm_calls (共享：清空正文/摘要)",
    ),
    Step(
        "ops.ingest_request_log",
        "anonymize",
        f"licence_id = ANY (:lids) OR requester {ID_LIKE} OR dedup_key {ID_LIKE}",
        "licence_id = CASE WHEN licence_id = ANY (:lids) THEN NULL ELSE licence_id END, "
        "dedup_key = NULL, "
        f"requester = CASE WHEN requester {ID_LIKE} THEN 'purged' ELSE requester END",
    ),
)

#: 删除顺序：子表在前（外键全是 NO ACTION，不可延迟；环形指针先清空）
STEPS: Final[tuple[Step, ...]] = (
    _u("app.action_plans", "current_version_id", f"{UID} AND current_version_id IS NOT NULL"),
    _u(
        "app.research_candidates", "current_version_id", f"{UID} AND current_version_id IS NOT NULL"
    ),
    _u("app.reviews", "current_version_id", f"{UID} AND current_version_id IS NOT NULL"),
    _u(
        "app.suggestion_threads",
        "current_suggestion_id",
        f"{UID} AND current_suggestion_id IS NOT NULL",
    ),
    _d(
        "app.notification_deliveries",
        "notification_id IN (SELECT id FROM app.notifications WHERE user_id = :uid) "
        "OR binding_id IN (SELECT id FROM app.notification_channel_bindings WHERE user_id = :uid)",
    ),
    _d(
        "app.notification_refs",
        "notification_id IN (SELECT id FROM app.notifications WHERE user_id = :uid)",
    ),
    _d("app.notifications"),
    _d("app.notification_channel_bindings"),
    _d("app.notification_preferences"),
    _d("app.alerts"),
    _d("app.alert_rules"),
    _d("app.import_rows", f"batch_id IN ({BATCH})"),
    _d("app.import_files", f"batch_id IN ({BATCH})"),
    _d(
        "app.reconciliation_items",
        f"run_id IN (SELECT id FROM app.reconciliation_runs WHERE account_id IN ({ACC}))",
    ),
    _d("app.reconciliation_runs", f"account_id IN ({ACC})"),
    _d(
        "app.broker_position_snapshot_items",
        "snapshot_id IN (SELECT id FROM app.broker_position_snapshots "
        f"WHERE account_id IN ({ACC}))",
    ),
    _d("app.broker_position_snapshots", f"account_id IN ({ACC})"),
    _d(
        "app.daily_report_items",
        "report_id IN (SELECT id FROM app.daily_reports WHERE user_id = :uid)",
    ),
    _d("app.daily_reports"),
    _d("app.suggestion_user_actions"),
    _d("app.risk_events"),
    _d("app.suggestion_tracking", f"suggestion_id IN ({SUGG})"),
    _d("app.plan_draft_confirmations"),
    _d(
        "app.review_versions",
        "review_id IN (SELECT id FROM app.reviews WHERE user_id = :uid)",
    ),
    _d("app.reviews"),
    _d("app.trades"),
    _d("app.alert_rules", label="app.alert_rules (2nd pass)"),
    _d("app.plan_conditions", f"plan_version_id IN ({PV})"),
    _d("app.plan_versions", f"plan_id IN ({PLANS})"),
    _d("app.action_plans"),
    _d(
        "app.candidate_versions",
        "candidate_id IN (SELECT id FROM app.research_candidates WHERE user_id = :uid)",
    ),
    _d("app.research_candidates"),
    _d("app.plan_drafts"),
    _d(
        "app.candidate_signal_events",
        "signal_id IN (SELECT id FROM app.candidate_signals WHERE user_id = :uid)",
    ),
    _d("app.candidate_signals"),
    _d("app.suggestions"),
    _d("app.suggestion_threads"),
    _d("app.symbol_horizon_assessments"),
    _d(
        "app.strategy_instance_events",
        "instance_id IN (SELECT id FROM app.strategy_instances WHERE user_id = :uid)",
    ),
    _d(
        "app.intraday_candidate_refs",
        "instance_id IN (SELECT id FROM app.strategy_instances WHERE user_id = :uid)",
    ),
    _d("app.signal_event_projections"),
    _d("app.strategy_instances"),
    _d("app.strategy_runs"),
    _d("app.strategy_tracking_stats"),
    _d("app.user_strategy_weights"),
    _d("app.user_signal_states"),
    _d(
        "app.reason_status_events",
        "reason_id IN (SELECT id FROM app.non_executable_reasons WHERE user_id = :uid)",
    ),
    _d("app.non_executable_reasons"),
    _d(
        "app.signal_states",
        "source_licence_id IN (SELECT id FROM app.user_data_licences WHERE user_id = :uid)",
    ),
    _d(
        "app.intraday_universe",
        "source_licence_id IN (SELECT id FROM app.user_data_licences WHERE user_id = :uid)",
    ),
    _d(
        "app.signal_events",
        "user_id = :uid OR source_licence_id IN "
        "(SELECT id FROM app.user_data_licences WHERE user_id = :uid)",
    ),
    _d("app.claim_links", "claim_id IN (SELECT id FROM app.claims WHERE user_id = :uid)"),
    _d("app.claims"),
    _d(
        "app.risk_control_settings_history",
        "user_id = :uid OR setting_id IN "
        "(SELECT id FROM app.risk_control_settings WHERE user_id = :uid)",
    ),
    _d("app.risk_control_settings"),
    _d("app.account_events", f"account_id IN ({ACC})"),
    _d("app.cash_movements", f"account_id IN ({ACC})"),
    _d("app.holdings", f"account_id IN ({ACC})"),
    _d("app.opening_positions", f"account_id IN ({ACC})"),
    _d("app.import_batches"),
    _d("app.import_mappings"),
    _d("app.accounts"),
    _d("app.watchlist_items"),
    _d("app.daily_bars_outbox"),
    _d(
        "app.horizon_completion_evidence",
        "bar_version_id IN (SELECT id FROM app.horizon_input_versions WHERE user_id = :uid)",
    ),
    _d("app.horizon_input_versions"),
    _d("app.user_profiles"),
    _d("app.user_realtime_prefs"),
    _d("app.user_restrictions"),
    # 评审 45589c2 m1：按用户名记录的失败登录也删（含未关联 user_id 的）
    _d("app.login_attempts", "user_id = :uid OR lower(username_tried) = lower(:username)"),
    _d("app.entitlement_overrides"),
    _d("app.user_subscriptions"),
    _d("app.user_data_licence_holds"),
    _d("app.user_data_licence_cooldowns"),
    # 证书行（含密文）放在 market 删除之后，见 run_purge
    # 其他行里指向该用户的引用（行本身不是该用户的数据）
    _u("app.users", "reviewed_by", "reviewed_by = :uid AND id <> :uid"),
    _u("app.invite_codes", "used_by", "used_by = :uid"),
    _u(
        "app.invite_codes",
        "bound_username",
        "bound_username = :username",
        label="app.invite_codes.bound_username",
    ),
    _u("app.user_subscriptions", "created_by", "created_by = :uid"),
    _u("app.entitlement_overrides", "created_by", "created_by = :uid"),
    _u("app.llm_providers", "created_by", "created_by = :uid"),
    _u("app.strategy_promotion_reviews", "reviewer_id", "reviewer_id = :uid"),
    _u("app.llm_strategy_drafts", "reviewer_id", "reviewer_id = :uid"),
    # 评审 45589c2 m2：无外键的文本引用（其他用户行里指向该用户或其对象）
    _u(
        "app.non_executable_reasons",
        "released_by",
        "released_by = CAST(:uid AS text)",
        label="app.non_executable_reasons.released_by",
    ),
    Step(
        "app.notifications",
        "unlink",
        "target_id = ANY (:obj_ids)",
        # 解除指向该用户对象的链接（target_type 非空，置为 'none'）；通知本身保留
        "target_type = 'none', target_id = NULL, target_route = NULL",
        label="app.notifications.target_id",
    ),
)

#: 快照：引用它们的行（属于该用户）已在 STEPS 删除；放在证书行之前（licence_id 外键）
SNAPSHOTS_STEP: Final = _d("app.data_snapshots", SNAPSHOTS_OWNED)
#: 只被该用户引用的 llm_calls（所有外键引用方已删除之后）
LLM_DELETE: Final = _d(
    "app.llm_calls", "id = ANY (:llm_excl)", label="app.llm_calls (只被该用户引用：删除)"
)

LICENCES_STEP: Final = _d("app.user_data_licences")

#: 指向该用户、但本 CLI 不能处理的引用（不可变表或 NOT NULL）→ 拒绝执行，需人工/架构裁定
BLOCKERS: Final[tuple[tuple[str, str], ...]] = (
    ("app.invite_codes", "created_by = :uid"),
    ("app.invite_codes", "revoked_by = :uid"),
    ("app.llm_strategy_drafts", "requested_by = :uid"),
    ("app.prompt_templates", "created_by = :uid"),
    ("app.realtime_settings", "changed_by = :uid"),
    (
        "app.risk_control_settings_history",
        "changed_by = :uid AND user_id IS DISTINCT FROM :uid AND setting_id NOT IN "
        "(SELECT id FROM app.risk_control_settings WHERE user_id = :uid)",
    ),
    (
        "app.candidate_versions",
        "created_by = :uid AND candidate_id NOT IN "
        "(SELECT id FROM app.research_candidates WHERE user_id = :uid)",
    ),
    ("app.strategy_card_versions", "created_by = :uid"),
    ("app.strategy_versions", "published_by = :uid OR lifecycle_changed_by = :uid"),
    ("app.strategy_lifecycle_events", "actor_id = :uid"),
    (
        "app.strategy_instance_events",
        "actor_id = :uid AND instance_id NOT IN "
        "(SELECT id FROM app.strategy_instances WHERE user_id = :uid)",
    ),
    ("app.strategies", "owner_user_id = :uid"),
    ("app.strategy_cards", "owner_user_id = :uid"),
)

#: 本 CLI 已覆盖的、指向 app.users 的外键列；库里出现新的外键列 → 视为阻断（防表结构漂移）
HANDLED_FK: Final[frozenset[str]] = frozenset(
    {
        *(
            f"{t}.user_id"
            for t in (
                "app.account_reviews", "app.accounts", "app.claims", "app.entitlement_overrides",
                "app.import_mappings", "app.login_attempts", "app.non_executable_reasons",
                "app.notification_channel_bindings", "app.notification_preferences",
                "app.notifications", "app.risk_control_settings", "app.signal_events",
                "app.symbol_horizon_assessments", "app.user_profiles", "app.user_realtime_prefs",
                "app.user_restrictions", "app.user_signal_states", "app.user_subscriptions",
                "app.watchlist_items", "app.import_batches", "app.suggestion_threads",
                "app.daily_reports", "app.strategy_instances", "app.strategy_runs",
                "app.strategy_tracking_stats", "app.suggestions", "app.user_strategy_weights",
                "app.candidate_signals", "app.plan_drafts", "app.research_candidates",
                "app.action_plans", "app.plan_draft_confirmations", "app.reviews", "app.trades",
                "app.alert_rules", "app.risk_events", "app.suggestion_user_actions",
                "app.alerts", "app.user_data_licences", "ops.data_licence_events",
                "app.user_data_licence_holds", "app.user_data_licence_cooldowns",
                "app.data_snapshots", "app.signal_event_projections", "app.daily_bars_outbox",
                "app.horizon_input_versions",
            )
        ),
        "app.users.reviewed_by", "app.account_reviews.admin_id", "app.invite_codes.created_by",
        "app.invite_codes.used_by", "app.invite_codes.revoked_by",
        "app.llm_strategy_drafts.requested_by", "app.llm_strategy_drafts.reviewer_id",
        "app.strategies.owner_user_id", "app.strategy_cards.owner_user_id",
        "app.prompt_templates.created_by", "app.llm_providers.created_by",
        "app.candidate_versions.created_by", "app.strategy_card_versions.created_by",
        "app.realtime_settings.changed_by", "app.risk_control_settings_history.changed_by",
        "app.strategy_versions.published_by", "app.strategy_versions.lifecycle_changed_by",
        "app.strategy_lifecycle_events.actor_id", "app.strategy_instance_events.actor_id",
        "app.strategy_promotion_reviews.reviewer_id", "app.user_subscriptions.created_by",
        "app.entitlement_overrides.created_by",
    }
)  # fmt: skip

#: ingest_private 中指向 app.users 的外键只允许这一列（T-A73 B2）；多出任何一列 → 阻断。
#: 不把该 schema 纳入 HANDLED_FK / 外键扫描，以免 aia_maint 无 USAGE 时 permission denied。
_INGEST_PRIVATE_USER_FK_ALLOWED: Final = frozenset(
    {"ingest_private.mairui_gate_bindings.user_id"}
)


class PurgeRefusedError(Exception):
    """前置检查不通过（用户不存在、已在 purging、存在阻断引用）。"""


#: T-T25 裁定 #4（plan 7.3）：清单内表上允许存在的非内部触发器（表 / 触发器名 / 函数名；分区子表
#: 按根表计）。随迁移维护：新增或改名触发器的迁移必须同步这里，否则 --execute 拒绝执行。
_NO_TRUNCATE_TABLES: Final = (
    "app.account_reviews",
    "app.audit_logs",
    "app.broker_position_snapshot_items",
    "app.broker_position_snapshots",
    "app.candidate_signal_events",
    "app.candidate_signals",
    "app.candidate_versions",
    "app.claims",
    "app.daily_report_items",
    "app.daily_reports",
    "app.data_snapshots",
    "app.plan_conditions",
    "app.plan_draft_confirmations",
    "app.plan_drafts",
    "app.plan_versions",
    "app.reason_status_events",
    "app.review_versions",
    "app.risk_control_settings_history",
    "app.risk_events",
    "app.signal_events",
    "app.strategy_instance_events",
    "app.suggestion_user_actions",
    "app.suggestions",
    "app.symbol_horizon_assessments",
    "app.trades",
    "app.user_profiles",
    "market.financial_report_version_observations",
    "market.financial_report_versions",
    "market.fund_flow_version_observations",
    "market.fund_flow_versions",
    "market.reader_ingest_batches",
    "market.reader_ingest_receipts",
    "market.security_capital_version_observations",
    "market.security_capital_versions",
    "ops.pending_file_purges",
)
TRIGGER_ALLOWLIST: Final[frozenset[tuple[str, str, str]]] = frozenset(
    {
        *((t, "trg_no_truncate", "app.reject_truncate") for t in _NO_TRUNCATE_TABLES),
        (
            "market.financial_report_version_observations",
            "trg_financial_report_version_observations_immutable",
            "app.reject_mutation",
        ),
        (
            "market.financial_report_versions",
            "trg_financial_report_versions_immutable",
            "app.reject_mutation",
        ),
        (
            "market.fund_flow_version_observations",
            "trg_fund_flow_version_observations_immutable",
            "app.reject_mutation",
        ),
        (
            "market.fund_flow_versions",
            "trg_fund_flow_versions_immutable",
            "app.reject_mutation",
        ),
        (
            "market.reader_ingest_batches",
            "trg_reader_ingest_batches_immutable",
            "app.reject_mutation",
        ),
        (
            "market.reader_ingest_receipts",
            "trg_reader_ingest_receipts_immutable",
            "app.reject_mutation",
        ),
        (
            "market.reader_ingest_receipts",
            "trg_reader_ingest_receipts_committed",
            "app.reject_mutation",
        ),
        (
            "market.security_capital_version_observations",
            "trg_security_capital_version_observations_immutable",
            "app.reject_mutation",
        ),
        (
            "market.security_capital_versions",
            "trg_security_capital_versions_immutable",
            "app.reject_mutation",
        ),
        ("app.account_reviews", "trg_account_reviews_immutable", "app.reject_mutation"),
        ("app.audit_logs", "trg_audit_logs_immutable", "app.reject_mutation"),
        (
            "app.broker_position_snapshot_items",
            "trg_broker_position_snapshot_items_immutable",
            "app.reject_mutation",
        ),
        (
            "app.broker_position_snapshots",
            "trg_broker_position_snapshots_immutable",
            "app.reject_mutation",
        ),
        (
            "app.candidate_signal_events",
            "trg_candidate_signal_events_immutable",
            "app.reject_mutation",
        ),
        (
            "app.candidate_signals",
            "trg_candidate_signals_eligible_security",
            "app.reject_non_strategy_security",
        ),
        ("app.candidate_signals", "trg_candidate_signals_no_delete", "app.reject_mutation"),
        ("app.candidate_signals", "trg_candidate_signals_restrict_update", "app.restrict_update"),
        ("app.candidate_versions", "trg_candidate_versions_immutable", "app.reject_mutation"),
        ("app.claims", "trg_claims_immutable", "app.reject_mutation"),
        ("app.daily_report_items", "trg_daily_report_items_immutable", "app.reject_mutation"),
        ("app.daily_reports", "trg_daily_reports_guard", "app.guard_daily_reports"),
        ("app.data_snapshots", "trg_data_snapshots_immutable", "app.reject_mutation"),
        (
            "app.horizon_completion_evidence",
            "trg_horizon_completion_evidence_validate",
            "app.validate_horizon_completion_version",
        ),
        (
            "app.horizon_completion_evidence",
            "trg_horizon_completion_evidence_no_update",
            "app.reject_horizon_completion_update",
        ),
        (
            "app.horizon_completion_evidence",
            "trg_horizon_completion_evidence_no_delete",
            "app.reject_horizon_completion_delete",
        ),
        (
            "app.horizon_input_versions",
            "trg_horizon_input_versions_no_update",
            "app.reject_horizon_input_update",
        ),
        (
            "app.horizon_input_versions",
            "trg_horizon_input_versions_no_delete",
            "app.reject_horizon_input_delete",
        ),
        ("app.plan_conditions", "trg_plan_conditions_immutable", "app.reject_mutation"),
        (
            "app.plan_draft_confirmations",
            "trg_plan_draft_confirmations_immutable",
            "app.reject_mutation",
        ),
        ("app.plan_drafts", "trg_plan_drafts_no_delete", "app.reject_mutation"),
        ("app.plan_drafts", "trg_plan_drafts_restrict_update", "app.restrict_update"),
        ("app.plan_versions", "trg_plan_versions_immutable", "app.reject_mutation"),
        ("app.reason_status_events", "trg_reason_status_events_immutable", "app.reject_mutation"),
        ("app.review_versions", "trg_review_versions_immutable", "app.reject_mutation"),
        (
            "app.risk_control_settings_history",
            "trg_risk_control_settings_history_immutable",
            "app.reject_mutation",
        ),
        ("app.risk_events", "trg_risk_events_immutable", "app.reject_mutation"),
        ("app.signal_events", "trg_signal_events_immutable", "app.reject_mutation"),
        (
            "app.signal_event_projections",
            "signal_event_projection_owner",
            "app.validate_signal_event_projection",
        ),
        (
            "app.signal_event_projections",
            "signal_event_projection_immutable",
            "app.reject_mutation",
        ),
        (
            "app.strategy_instance_events",
            "trg_strategy_instance_events_immutable",
            "app.reject_mutation",
        ),
        (
            "app.strategy_instances",
            "trg_strategy_instances_eligible_security",
            "app.reject_non_strategy_security",
        ),
        (
            "app.suggestion_user_actions",
            "trg_suggestion_user_actions_immutable",
            "app.reject_mutation",
        ),
        ("app.suggestions", "trg_suggestions_no_delete", "app.reject_mutation"),
        ("app.suggestions", "trg_suggestions_restrict_update", "app.restrict_update"),
        (
            "app.symbol_horizon_assessments",
            "trg_symbol_horizon_assessments_immutable",
            "app.reject_mutation",
        ),
        ("app.trades", "trg_trades_no_delete", "app.reject_mutation"),
        ("app.trades", "trg_trades_restrict_update", "app.restrict_update"),
        ("app.user_profiles", "trg_user_profiles_immutable", "app.reject_mutation"),
        ("app.users", "trg_users_purging_guard", "app.guard_users_purging"),
        ("app.users", "trg_users_purging_not_committed", "app.reject_purging_commit"),
        ("ops.data_licence_events", "trg_data_licence_events_immutable", "app.reject_mutation"),
        (
            "app.user_data_licences",
            "mairui_gate_on_licence_deletion",
            "ingest_private.mairui_gate_licence_deleted",
        ),
    }
)


@dataclass
class Plan:
    user_id: uuid.UUID
    username: str
    role: str
    licence_ids: list[uuid.UUID]
    llm_excl: list[uuid.UUID]
    llm_shared: list[uuid.UUID]
    obj_ids: list[str]
    ref_ids: list[str]
    llm_refs: list[str]
    counts: list[tuple[str, str, int]]  # (action, name, rows)
    market_tables: list[str]
    blockers: list[tuple[str, int]]
    files: list[Path]
    pending: list[tuple[str, int, str | None]]
    pending_readable: bool = True
    unknown_triggers: list[str] = field(default_factory=list)
    gate_bindings: int = 0
    gate_scopes: int = 0


#: 本 CLI 会读写的表（触发器自检的范围；清单外表不检查，T-T25 裁定 #4）
def _scope_tables(market: Iterable[str]) -> list[str]:
    steps = (*ANONYMIZE, *STEPS, SNAPSHOTS_STEP, LLM_DELETE, LICENCES_STEP)
    return sorted({st.table for st in steps} | {"app.users", "ops.pending_file_purges", *market})


_TRIGGERS_SQL: Final = (
    "SELECT DISTINCT rn.nspname || '.' || rc.relname AS tbl, tg.tgname AS trg, "
    "pn.nspname || '.' || p.proname AS fn "
    "FROM pg_trigger tg JOIN pg_class c ON c.oid = tg.tgrelid "
    "JOIN pg_class rc ON rc.oid = CASE WHEN c.relispartition "
    "THEN pg_partition_root(c.oid) ELSE c.oid END "
    "JOIN pg_namespace rn ON rn.oid = rc.relnamespace "
    "JOIN pg_proc p ON p.oid = tg.tgfoid JOIN pg_namespace pn ON pn.oid = p.pronamespace "
    "WHERE NOT tg.tgisinternal AND rn.nspname || '.' || rc.relname = ANY (:tables) "
    "ORDER BY 1, 2, 3"
)


def unknown_triggers(conn: Connection, tables: list[str]) -> list[str]:
    """T-T25 裁定 #4：只读列出清单内表（含分区子表）上的非内部触发器，返回不在
    :data:`TRIGGER_ALLOWLIST` 中的（``表 / 触发器 → 函数``）。不检查函数体。"""
    rows = conn.execute(text(_TRIGGERS_SQL), {"tables": tables}).all()
    return [
        f"{r.tbl} / {r.trg} → {r.fn}" for r in rows if (r.tbl, r.trg, r.fn) not in TRIGGER_ALLOWLIST
    ]


def _count(conn: Connection, table: str, where: str, params: dict[str, Any]) -> int:
    return int(
        conn.execute(text(f"SELECT count(*) FROM {table} WHERE {where}"), params).scalar_one()
    )


def _market_licence_tables(conn: Connection) -> list[str]:
    """market 下带 ``source_licence_id`` 列的表（不含分区子表）。

    aia_maint-grants：查 pg_catalog 而不是 information_schema.columns——后者只列出当前角色
    有列权限的列，最小授权下漏授的新表会被**静默跳过**；这里照样发现，随后的 count/DELETE
    因缺权限直接报错，整笔清除回滚。"""
    rows = conn.execute(
        text(
            "SELECT n.nspname || '.' || c.relname FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'market' AND c.relkind IN ('r', 'p') AND NOT c.relispartition "
            "AND a.attname = 'source_licence_id' AND a.attnum > 0 AND NOT a.attisdropped "
            "ORDER BY 1"
        )
    ).scalars()
    return list(rows)



def _ingest_private_user_fk_drift(conn: Connection) -> list[tuple[str, int]]:
    """T-A73 B2：ingest_private→users 外键必须正好是允许集。

    多出即阻断；不计行数，避免 aia_maint 无 schema USAGE 时 permission denied。
    """
    cols = conn.execute(
        text(
            "SELECT n.nspname || '.' || c.relname, a.attname "
            "FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey) "
            "WHERE k.contype = 'f' AND k.confrelid = 'app.users'::regclass "
            "AND n.nspname = 'ingest_private' "
            "AND NOT c.relispartition ORDER BY 1, 2"
        )
    ).all()
    found = {f"{table}.{col}" for table, col in cols}
    return [
        (f"{name}（ingest_private 中未授权的 users 外键）", 1)
        for name in sorted(found - _INGEST_PRIVATE_USER_FK_ALLOWED)
    ]


def _unhandled_fk_refs(conn: Connection, uid: uuid.UUID) -> list[tuple[str, int]]:
    cols = conn.execute(
        text(
            "SELECT n.nspname || '.' || c.relname, a.attname "
            "FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey) "
            "WHERE k.contype = 'f' AND k.confrelid = 'app.users'::regclass "
            "AND n.nspname <> 'ingest_private' "
            "AND NOT c.relispartition ORDER BY 1, 2"
        )
    ).all()
    out = []
    for table, col in cols:
        if f"{table}.{col}" in HANDLED_FK:
            continue
        n = _count(conn, table, f"{col} = :uid", {"uid": uid})
        out.append((f"{table}.{col}（未纳入本 CLI 的新外键列）", n))
    return out


def imports_root() -> Path:
    """原始导入文件根目录。

    优先级：``AIA_IMPORTS_DIR``（CLI 专用覆盖）> 与 API 共用的
    :func:`app.importing.storage.resolve_imports_root`（``IMPORT_STORAGE_PATH``；未配置时
    local/test 为 ``<tmp>/aia-imports``，与 API 写入位置一致；评审 bbf58a0 m7）> 默认
    :data:`DEFAULT_IMPORTS_DIR`。``APP_ENV`` 未设置按 ``local``（与 ``Settings`` 默认一致）。
    """
    from app.importing.storage import resolve_imports_root

    override = os.environ.get("AIA_IMPORTS_DIR")
    if override:
        return Path(override)
    root = resolve_imports_root(
        os.environ.get("IMPORT_STORAGE_PATH"), os.environ.get("APP_ENV", "local")
    )
    return root if root is not None else Path(DEFAULT_IMPORTS_DIR)


def _inside(root: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _user_files(conn: Connection, uid: uuid.UUID) -> list[Path]:
    root = imports_root()
    paths: list[Path] = []
    for sp in conn.execute(
        text(
            f"SELECT storage_path FROM app.import_files WHERE batch_id IN ({BATCH}) "
            "AND storage_path IS NOT NULL"
        ),
        {"uid": uid},
    ).scalars():
        p = Path(sp)
        if not p.is_absolute():
            p = root / p
        if _inside(root, p):
            paths.append(p)
    user_dir = root / str(uid)
    if user_dir not in paths:
        paths.append(user_dir)  # 约定的每用户目录（不存在则跳过）
    return paths


def _bind(
    uid: uuid.UUID,
    username: str,
    lids: list[uuid.UUID],
    llm_excl: list[uuid.UUID],
    llm_shared: list[uuid.UUID],
    obj_ids: list[str],
    ref_ids: list[str],
) -> dict[str, Any]:
    return {
        "uid": uid,
        "username": username,
        "lids": lids,
        "llm_excl": llm_excl,
        "llm_shared": llm_shared,
        "obj_ids": obj_ids,
        "ref_ids": ref_ids,
        "id_like": [f"%{x}%" for x in (uid, *lids)],
    }


def _user_fk_cols(conn: Connection) -> dict[str, list[str]]:
    """表 → 指向 app.users 的外键列（不含分区子表）。"""
    out: dict[str, list[str]] = {}
    for table, col in conn.execute(
        text(
            "SELECT n.nspname || '.' || c.relname, a.attname "
            "FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey) "
            "WHERE k.contype = 'f' AND k.confrelid = 'app.users'::regclass "
            "AND n.nspname <> 'ingest_private' "
            "AND NOT c.relispartition ORDER BY 1, 2"
        )
    ).all():
        out.setdefault(table, []).append(col)
    return out


def _user_object_ids(conn: Connection, uid: uuid.UUID) -> list[str]:
    """该用户的对象 id（文本）：用户本身 + 每张带“指向 users 的外键列”且有 uuid ``id`` 列的表里
    该用户的行（动态发现；供 llm_calls/notifications 的 target_id 文本引用判断）。"""
    ids = {str(uid)}
    for table, cols in _user_fk_cols(conn).items():
        if table == "app.users":
            continue
        has_id = conn.execute(
            text(
                "SELECT 1 FROM pg_attribute WHERE attrelid = CAST(:t AS regclass) "
                "AND attname = 'id' AND NOT attisdropped"
            ),
            {"t": table},
        ).first()
        if not has_id:
            continue
        pred = " OR ".join(f"{c} = :uid" for c in cols)
        ids.update(
            str(x)
            for x in conn.execute(text(f"SELECT id FROM {table} WHERE {pred}"), {"uid": uid})
            .scalars()
            .all()
        )
    return sorted(ids)


def _llm_ref_cols(conn: Connection) -> list[tuple[str, str, bool]]:
    """引用 app.llm_calls 的列：外键列，以及名为 ``llm_call_id(s)`` 的 uuid[] 列（数组无外键）。"""
    fk = conn.execute(
        text(
            "SELECT n.nspname || '.' || c.relname, a.attname, false "
            "FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey) "
            "WHERE k.contype = 'f' AND k.confrelid = 'app.llm_calls'::regclass "
            "AND NOT c.relispartition"
        )
    ).all()
    arr = conn.execute(
        text(
            "SELECT n.nspname || '.' || c.relname, a.attname, true "
            "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname IN ('app', 'ops') AND c.relkind IN ('r', 'p') "
            "AND NOT c.relispartition AND NOT a.attisdropped AND a.attnum > 0 "
            "AND a.atttypid = 'uuid[]'::regtype AND a.attname ~ '^llm_call_ids?$'"
        )
    ).all()
    return sorted({(t, c, bool(is_arr)) for t, c, is_arr in (*fk, *arr)})


def _llm_partition(
    conn: Connection, uid: uuid.UUID, obj_ids: list[str]
) -> tuple[list[uuid.UUID], list[uuid.UUID], list[str]]:
    """返回 (只被该用户引用的 call, 也被他人引用的 call, 发现的引用列)。

    属于该用户的引用：引用行的任一“指向 users 的外键列” = 该用户，或 llm_calls.target_id 指向
    该用户的对象。其他引用（含没有用户列的表）一律算“他人”。"""
    user_cols = _user_fk_cols(conn)
    mine: set[uuid.UUID] = set()
    others: set[uuid.UUID] = set()
    refs: list[str] = []
    for table, col, is_arr in _llm_ref_cols(conn):
        refs.append(f"{table}.{col}{'[]' if is_arr else ''}")
        expr = f"unnest({col})" if is_arr else col
        cols = user_cols.get(table, [])
        pred = " OR ".join(f"{c} = :uid" for c in cols) if cols else "false"
        for x, is_mine in conn.execute(
            text(
                f"SELECT DISTINCT {expr}, coalesce({pred}, false) FROM {table} "
                f"WHERE {col} IS NOT NULL"
            ),
            {"uid": uid},
        ).all():
            if x is not None:
                (mine if is_mine else others).add(x)
    mine.update(
        conn.execute(
            text("SELECT id FROM app.llm_calls WHERE target_id = ANY (:o)"), {"o": obj_ids}
        ).scalars()
    )
    refs.append("app.llm_calls.target_id")
    others.update(
        conn.execute(
            text(
                "SELECT id FROM app.llm_calls WHERE id = ANY (:m) AND target_id IS NOT NULL "
                "AND NOT target_id = ANY (:o)"
            ),
            {"m": list(mine), "o": obj_ids},
        ).scalars()
    )
    return sorted(mine - others), sorted(mine & others), refs


def build_plan(conn: Connection, uid: uuid.UUID) -> Plan:
    user = conn.execute(
        text("SELECT id, username, role, status FROM app.users WHERE id = :uid"), {"uid": uid}
    ).one_or_none()
    if user is None:
        raise PurgeRefusedError("用户不存在")
    if user.status == "purging":
        raise PurgeRefusedError(
            "用户已处于 purging（上一次运行未完成？该状态无法提交，应不会出现）"
        )
    lids = list(
        conn.execute(
            text("SELECT id FROM app.user_data_licences WHERE user_id = :uid"), {"uid": uid}
        ).scalars()
    )
    obj_ids = _user_object_ids(conn, uid)
    llm_excl, llm_shared, llm_refs = _llm_partition(conn, uid, obj_ids)
    ref_ids = list(
        conn.execute(
            text("SELECT unnest(app.purge_ref_ids(ARRAY[:uid]::uuid[]))"), {"uid": uid}
        ).scalars()
    )
    p = _bind(uid, user.username, lids, llm_excl, llm_shared, obj_ids, ref_ids)
    counts: list[tuple[str, str, int]] = []
    for st in ANONYMIZE:
        counts.append((st.action, st.name, _count(conn, st.table, st.where, p)))
    market = _market_licence_tables(conn)
    for t in market:
        counts.append(("delete", t, _count(conn, t, "source_licence_id = ANY (:lids)", p)))
    seen: set[str] = set()
    for st in (*STEPS, SNAPSHOTS_STEP, LLM_DELETE, LICENCES_STEP):
        if st.name in seen:
            continue
        seen.add(st.name)
        counts.append((st.action, st.name, _count(conn, st.table, st.where, p)))
    blockers = [(f"{t} WHERE {w}", _count(conn, t, w, p)) for t, w in BLOCKERS]
    accs = conn.execute(text(ACC), {"uid": uid}).scalars()
    snap_like = [f"%{x}%" for x in (uid, *lids, *accs)]
    blockers.append(
        (
            "app.data_snapshots（user_id 为空）含该用户标识（只允许市场级内容）",
            _count(conn, "app.data_snapshots", SNAPSHOT_MENTIONS, {**p, "snap_like": snap_like}),
        )
    )
    blockers += _unhandled_fk_refs(conn, uid)
    blockers += _ingest_private_user_fk_drift(conn)
    triggers = unknown_triggers(conn, _scope_tables(market))
    pending, pending_readable = _read_pending(conn)
    gate = conn.execute(
        text("SELECT bindings, scopes FROM ops.gate_user_refs(:uid)"), {"uid": uid}
    ).one()
    counts.append(("gate", "ops.gate_user_refs.bindings", int(gate.bindings)))
    counts.append(("gate", "ops.gate_user_refs.scopes", int(gate.scopes)))
    return Plan(
        user_id=uid,
        username=user.username,
        role=user.role,
        licence_ids=lids,
        llm_excl=llm_excl,
        llm_shared=llm_shared,
        obj_ids=obj_ids,
        ref_ids=ref_ids,
        llm_refs=llm_refs,
        counts=counts,
        market_tables=market,
        blockers=[b for b in blockers if b[1] > 0],
        files=_user_files(conn, uid),
        pending=pending,
        pending_readable=pending_readable,
        unknown_triggers=triggers,
        gate_bindings=int(gate.bindings),
        gate_scopes=int(gate.scopes),
    )


def _read_pending(conn: Connection) -> tuple[list[tuple[str, int, str | None]], bool]:
    """读 ``ops.pending_file_purges``。T-B03f（review-8fd9502 m2）：运维收回 aia_api/aia_ingest
    对该表的权限后，用 api DSN 跑 dry-run 会 permission denied；此时在 SAVEPOINT 里降级为
    “无权限，跳过”（返回 ``readable=False``），``--execute`` 据此拒绝。"""
    sql = text("SELECT path, attempts, last_error FROM ops.pending_file_purges ORDER BY created_at")
    try:
        with conn.begin_nested():
            rows = conn.execute(sql).all()
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "42501":  # insufficient_privilege
            raise
        return [], False
    return [(r.path, int(r.attempts), r.last_error) for r in rows], True


def run_purge(conn: Connection, plan: Plan) -> dict[str, int]:
    """在调用方的**单个事务**里执行；返回各表实际行数（写入审计 detail）。"""
    uid = plan.user_id
    p = _bind(
        uid,
        plan.username,
        plan.licence_ids,
        plan.llm_excl,
        plan.llm_shared,
        plan.obj_ids,
        plan.ref_ids,
    )
    locked = conn.execute(
        text("SELECT status FROM app.users WHERE id = :uid FOR UPDATE"), {"uid": uid}
    ).scalar_one()
    if locked == "purging":
        raise PurgeRefusedError("用户已处于 purging")
    conn.execute(text("UPDATE app.users SET status = 'purging' WHERE id = :uid"), {"uid": uid})
    rows: dict[str, int] = {}

    def add(key: str, n: int) -> None:
        rows[key] = rows.get(key, 0) + n

    for st in ANONYMIZE:
        n = conn.execute(text(f"UPDATE {st.table} SET {st.set_sql} WHERE {st.where}"), p).rowcount
        add(f"anonymize:{st.table}", n)
    for t in _market_licence_tables(conn):
        n = conn.execute(text(f"DELETE FROM {t} WHERE source_licence_id = ANY (:lids)"), p).rowcount
        add(f"delete:{t}", n)
    for st in (*STEPS, SNAPSHOTS_STEP, LLM_DELETE):
        if st.action == "delete":
            n = conn.execute(text(f"DELETE FROM {st.table} WHERE {st.where}"), p).rowcount
            add(f"delete:{st.table}", n)
        else:
            n = conn.execute(
                text(f"UPDATE {st.table} SET {st.set_sql} WHERE {st.where}"), p
            ).rowcount
            if n:
                add(f"{st.action}:{st.name}", n)
    # T-A73 B4: purge gate facts before deleting licence rows (0029 trigger leaves orphan scopes).
    gate = conn.execute(
        text("SELECT bindings, scopes FROM ops.purge_user_gate_facts(:uid)"), {"uid": uid}
    ).one()
    add("delete:ingest_private.mairui_gate_bindings", int(gate.bindings))
    add("delete:ingest_private.mairui_gate_scopes", int(gate.scopes))
    st = LICENCES_STEP
    if st.action == "delete":
        n = conn.execute(text(f"DELETE FROM {st.table} WHERE {st.where}"), p).rowcount
        add(f"delete:{st.table}", n)
    else:
        n = conn.execute(text(f"UPDATE {st.table} SET {st.set_sql} WHERE {st.where}"), p).rowcount
        if n:
            add(f"{st.action}:{st.name}", n)
    n = conn.execute(text("DELETE FROM app.users WHERE id = :uid"), {"uid": uid}).rowcount
    add("delete:app.users", n)
    conn.execute(
        text(
            "INSERT INTO app.audit_logs (actor_id, actor_role, action, target_type, target_id, "
            "detail) VALUES (NULL, 'system', :a, 'user', NULL, CAST(:d AS jsonb))"
        ),
        {"a": AUDIT_ACTION, "d": _json({"rows": {k: v for k, v in rows.items() if v}})},
    )
    return rows


def _json(obj: object) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


# ---- 提交后：文件与 Redis ----


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def retry_pending(engine: Engine, out: Callable[[str], None]) -> int:
    """先重试上次失败的文件删除；返回仍失败的条数。"""
    failed = 0
    with engine.begin() as conn:
        for pid, path in conn.execute(
            text("SELECT id, path FROM ops.pending_file_purges ORDER BY created_at FOR UPDATE")
        ).all():
            try:
                _remove(Path(path))
            except OSError as exc:
                failed += 1
                conn.execute(
                    text(
                        "UPDATE ops.pending_file_purges SET attempts = attempts + 1, "
                        "last_error = :e, last_attempt_at = now() WHERE id = :id"
                    ),
                    {"e": type(exc).__name__ + ": " + (exc.strerror or ""), "id": pid},
                )
            else:
                conn.execute(
                    text("DELETE FROM ops.pending_file_purges WHERE id = :id"), {"id": pid}
                )
    out(f"pending_file_purges 重试：仍失败 {failed} 条")
    return failed


def purge_files(engine: Engine, files: Iterable[Path]) -> tuple[int, int]:
    deleted = queued = 0
    for f in files:
        try:
            if not (f.exists() or f.is_symlink()):
                continue
            _remove(f)
            deleted += 1
        except OSError as exc:
            queued += 1
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO ops.pending_file_purges (path, attempts, last_error, "
                        "last_attempt_at) VALUES (:p, 1, :e, now()) ON CONFLICT (path) DO UPDATE "
                        "SET attempts = ops.pending_file_purges.attempts + 1, "
                        "last_error = EXCLUDED.last_error, last_attempt_at = now()"
                    ),
                    {"p": str(f), "e": type(exc).__name__ + ": " + (exc.strerror or "")},
                )
    return deleted, queued


def revoke_sessions(client: redis.Redis, uid: uuid.UUID) -> int:
    """plan §7.3（8a760d1）：先用 ``SessionStore.revoke_user`` 删会话本体与索引。"""
    return SessionStore(client, idle_ttl_s=1, absolute_ttl_s=1).revoke_user(str(uid))


def purge_redis(client: redis.Redis, plan: Plan) -> int:
    """先吊销会话，再删除该用户与其证书相关的 Redis 键与 ``ingest:requests`` 条目；返回删除数。"""
    removed = revoke_sessions(client, plan.user_id)
    needles = [str(plan.user_id), *(str(x) for x in plan.licence_ids)]
    patterns = [f"*{n}*" for n in needles]
    patterns.append(
        "auth:lockout:" + hashlib.sha256(plan.username.encode("utf-8")).hexdigest() + "*"
    )
    for pat in patterns:
        for key in client.scan_iter(match=pat, count=500):
            removed += int(client.delete(key))
    stream = "ingest:requests"
    if client.exists(stream):
        ids: list[bytes | str] = []
        for entry_id, fields in client.xrange(stream) or []:
            vals = {
                (v.decode() if isinstance(v, bytes) else str(v)) for v in (fields or {}).values()
            }
            if entry_id is not None and any(n in v for v in vals for n in needles):
                ids.append(entry_id)
        if ids:
            removed += int(client.xdel(stream, *ids))
    return removed


# ---- 入口 ----


def _maint_url() -> str | None:
    """aia_maint 的 DSN：只认 ``AIA_MAINT_DATABASE_URL_FILE``（密钥文件；T-B49，review m1）。

    设置了 ``AIA_MAINT_DATABASE_URL`` 环境变量（DSN 明文进环境）→ 拒绝，不回落使用。"""
    if os.environ.get(MAINT_URL_ENV):
        raise SystemExit(
            f"拒绝：不接受环境变量 {MAINT_URL_ENV}（DSN 不得以明文进环境），"
            f"请改用 {MAINT_URL_ENV}_FILE 指向密钥文件。"
        )
    path = os.environ.get(MAINT_URL_ENV + "_FILE")
    if not path:
        return None
    try:
        v = Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SystemExit(f"读取 {MAINT_URL_ENV}_FILE 失败：{type(exc).__name__}") from None
    return v or None


#: dry-run 连接角色判定（T-B49，review-a8e055b m2）：返回拒绝原因，``None`` = 允许。
#: 允许：aia_maint；或非超级用户、不拥有本库及 app/ops/market 中任何对象、对这些 schema 中任何表
#: 都没有 INSERT/UPDATE/DELETE/TRUNCATE 权限、也不是服务账号的“只读角色”。
_DRY_RUN_ROLE_SQL = """
SELECT r.rolsuper,
       (SELECT d.datdba = r.oid FROM pg_database d WHERE d.datname = current_database())
         AS owns_db,
       EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname IN ('app', 'ops', 'market') AND c.relowner = r.oid)
         OR EXISTS (SELECT 1 FROM pg_namespace n
                    WHERE n.nspname IN ('app', 'ops', 'market') AND n.nspowner = r.oid)
         AS owns_objects,
       EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname IN ('app', 'ops', 'market') AND c.relkind IN ('r', 'p')
                 AND has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE'))
         AS can_write
FROM pg_roles r WHERE r.rolname = current_user
"""


def dry_run_refusal(conn: Connection) -> str | None:
    who = conn.execute(text("SELECT current_user")).scalar_one()
    if who == MAINT_ROLE:
        return None
    if who in SERVICE_ROLES:
        return f"当前数据库角色是 {who}（服务账号）"
    row = conn.execute(text(_DRY_RUN_ROLE_SQL)).one()
    if row.rolsuper:
        return f"当前数据库角色 {who} 是超级用户"
    if row.owns_db or row.owns_objects:
        return f"当前数据库角色 {who} 是库或表的属主"
    if row.can_write:
        return f"当前数据库角色 {who} 对业务表有写权限，不是只读角色"
    return None


def _urls() -> tuple[str, str | None, bool]:
    """返回 (数据库 DSN, Redis URL, 是否为 aia_maint 专用 DSN)。"""
    rd = os.environ.get("REDIS_URL")
    maint = _maint_url()
    if maint:
        return maint, rd, True
    db = os.environ.get("DATABASE_URL")
    if not db:
        from app.config import get_settings

        s = get_settings()
        db = s.database_url.get_secret_value() if s.database_url is not None else None
        rd = rd or s.redis_url
    if not db:
        raise SystemExit("未配置 DATABASE_URL")
    return db, rd, False


def _redis(url: str) -> redis.Redis:
    return redis.Redis.from_url(url, socket_timeout=5)


def print_plan(plan: Plan, out: Callable[[str], None]) -> None:
    out(f"用户 {plan.user_id}（role={plan.role}）")
    out(f"{'动作':<10} {'表':<60} 行数")
    for action, name, n in plan.counts:
        out(f"{action:<10} {name:<60} {n}")
    out(
        f"llm_calls：只被该用户引用 {len(plan.llm_excl)}（删除），也被他人引用 "
        f"{len(plan.llm_shared)}（清空正文）；引用列：{', '.join(plan.llm_refs)}"
    )
    if not plan.market_tables:
        out("market.*：当前没有带 source_licence_id 列的表（按证书取数的表建好后自动纳入）")
    out(
        f"原始导入文件候选：{sum(1 for f in plan.files if f.exists())} 个"
        f"（根目录 {imports_root()}）"
    )
    if not plan.pending_readable:
        out(
            "ops.pending_file_purges：当前连接无权读取，已跳过"
            f"（用 {MAINT_URL_ENV}_FILE 的 aia_maint DSN 运行 dry-run 才能列出）"
        )
    else:
        out(f"ops.pending_file_purges：{len(plan.pending)} 条")
    for path, attempts, err in plan.pending:
        out(f"  - {path}（attempts={attempts}，last_error={err}）")
    if plan.unknown_triggers:
        out("白名单外的触发器（--execute 会拒绝；核实后随迁移更新白名单）：")
        for t in plan.unknown_triggers:
            out(f"  - {t}")
    if plan.blockers:
        out("阻断（存在本 CLI 不能处理的引用，--execute 会拒绝）：")
        for what, n in plan.blockers:
            out(f"  - {what}: {n}")


def main(argv: list[str] | None = None, *, confirm: Callable[[str], str] = input) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.cli delete-user-data")
    ap.add_argument("--user-id", required=True)
    ap.add_argument("--execute", action="store_true", help="真正执行（默认 dry-run）")
    args = ap.parse_args(argv)
    try:
        uid = uuid.UUID(args.user_id)
    except ValueError:
        print("--user-id 不是合法 uuid", file=sys.stderr)
        return 2
    db_url, redis_url, is_maint = _urls()
    engine = engine_for(db_url)

    def out(s: str) -> None:
        print(s)

    if args.execute and not is_maint:
        print(
            f"拒绝执行：--execute 必须以 {MAINT_ROLE} 连接（设置 {MAINT_URL_ENV}_FILE）。",
            file=sys.stderr,
        )
        return 1

    try:
        with engine.connect() as conn:
            # T-B03f（review-8fd9502 m2）：dry-run / 预检查在只读事务里执行（首条语句），
            # 不论连接是 aia_maint 还是 api DSN，都不可能写库
            conn.execute(text("SET TRANSACTION READ ONLY"))
            # plan 7.3 aia_maint 细则 ⑤ + review-a8e055b m2（T-B49）：dry-run 只用 aia_maint 或
            # 只读角色；服务账号、属主、超级用户、有写权限的角色一律拒绝
            why = dry_run_refusal(conn)
            if why is not None:
                print(
                    f"拒绝：{why}；dry-run 请用 {MAINT_URL_ENV}_FILE 的 aia_maint DSN"
                    " 或一个只读角色的 DSN。",
                    file=sys.stderr,
                )
                return 1
            plan = build_plan(conn, uid)
            conn.rollback()
    except PurgeRefusedError as exc:
        print(f"拒绝：{exc}", file=sys.stderr)
        return 1
    print_plan(plan, out)
    if not args.execute:
        out("dry-run：未做任何修改。加 --execute 执行。")
        return 0
    if plan.unknown_triggers:
        print("拒绝执行：存在白名单外的触发器（见上）。", file=sys.stderr)
        return 1
    if plan.blockers:
        print("拒绝执行：存在阻断引用（见上），需先人工处理或裁定。", file=sys.stderr)
        return 1
    typed = confirm(f"不可恢复。请输入完整 user-id 确认删除 {uid}：").strip()
    if typed != str(uid):
        print("确认不匹配，已取消。", file=sys.stderr)
        return 1
    with engine.connect() as conn:
        role = conn.execute(text("SELECT current_user")).scalar_one()
    if role != MAINT_ROLE:
        print(f"拒绝执行：当前数据库角色是 {role}，不是 {MAINT_ROLE}。", file=sys.stderr)
        return 1
    if redis_url:
        try:
            out(f"会话：先吊销 {revoke_sessions(_redis(redis_url), uid)} 个")
        except redis.RedisError as exc:
            print(f"会话吊销失败，已取消（未改数据库）：{type(exc).__name__}", file=sys.stderr)
            return 1
    retry_pending(engine, out)
    try:
        with engine.begin() as conn:
            plan = build_plan(conn, uid)  # 事务内重新取（锁在 run_purge 内）
            if plan.unknown_triggers:
                raise PurgeRefusedError("存在白名单外的触发器")
            if plan.blockers:
                raise PurgeRefusedError("存在阻断引用")
            if not plan.pending_readable:
                raise PurgeRefusedError(f"{MAINT_ROLE} 无权读取 ops.pending_file_purges")
            rows = run_purge(conn, plan)
    except PurgeRefusedError as exc:
        print(f"拒绝：{exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        # 整个事务已回滚（含 purging 状态）；只输出数据库错误首行，不回显绑定参数
        msg = str(getattr(exc, "orig", exc)).splitlines()[0]
        print(f"执行失败，已整体回滚：{type(exc).__name__}: {msg}", file=sys.stderr)
        return 1
    out("已提交：" + _json({k: v for k, v in rows.items() if v}))
    rc = 0
    deleted, queued = purge_files(engine, plan.files)
    out(f"原始导入文件：删除 {deleted}，失败入队 {queued}")
    if queued:
        rc = 3
    if redis_url:
        try:
            n = purge_redis(_redis(redis_url), plan)
            out(f"Redis：删除 {n} 个键/条目")
        except redis.RedisError as exc:
            print(f"Redis 清理失败（数据库已提交）：{type(exc).__name__}", file=sys.stderr)
            rc = 3
    else:
        out("Redis：未配置 REDIS_URL，跳过")
    return rc
