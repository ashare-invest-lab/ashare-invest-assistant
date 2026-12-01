# ruff: noqa: S101
"""离线核验 P1 的版本链和 SQLAlchemy 复合键。"""

from app.db.migration_check import script_directory
from app.db.tables import market


def test_offline_single_head() -> None:
    script = script_directory()
    assert len(script.get_heads()) == 1
    revision = script.get_revision("0047")
    assert revision is not None
    assert revision.down_revision == "0043"


def test_metadata_declares_version_keys() -> None:
    assert tuple(market.fund_flow_versions.primary_key.columns.keys()) == (
        "source",
        "source_licence_id",
        "code",
        "trade_date",
        "revision",
    )
    assert tuple(market.financial_report_versions.primary_key.columns.keys()) == (
        "source",
        "source_licence_id",
        "issuer_id",
        "security_class",
        "report_type",
        "period_end",
        "revision",
    )
