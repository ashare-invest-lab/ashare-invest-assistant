"""Validate listed backfill arguments without connecting to services."""

import datetime as dt
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.cli import daily_bars_backfill as cli
from app.ingest import daily_bars as fetcher
from app.marketdata import daily_bars as market
from app.marketdata import daily_bars_outbox as intents

DAY = dt.date(2026, 11, 12)
UNIVERSE = "listed_sh_sz"
OPTION = ["--universe", "listed-sh-sz"]
PERSONAL = ["302982.SZ", "302983.SZ"]
OWNER = uuid.UUID(int=891)


@pytest.mark.parametrize(("args", "reason"), [
    (["--codes", PERSONAL[0]], "cannot combine with --codes"),
    (["--years", "1"], "requires --start/--end without --years/--trade-date"),
    (["--trade-date", DAY.isoformat()], "requires --start/--end without --years/--trade-date"),
])
def test_cli_refuses_incompatible_modes(args, reason, capsys):
    assert cli.main([*OPTION, *args], settings=SimpleNamespace()) == 1
    assert capsys.readouterr().out == f"refused: --universe {reason}\n"


@pytest.mark.parametrize(("universe", "kind", "codes", "message"), [
    (UNIVERSE, "daily", None, "requires batch_kind=backfill"),
    (UNIVERSE, "backfill", PERSONAL, "mutually exclusive"),
    ("unknown", "backfill", None, "invalid daily-bar universe"),
])
def test_all_entry_points_validate_universe(universe, kind, codes, message):
    conn = Mock()
    with pytest.raises(ValueError, match=message):
        market.daily_bars_fetch_task(
            SimpleNamespace(), DAY.isoformat(), batch_kind=kind, codes=codes, universe=universe,
        )
    with pytest.raises(ValueError, match=message):
        intents.enqueue(conn, trade_date=DAY, batch_kind=kind, codes=codes, universe=universe)
    with pytest.raises(ValueError, match=message):
        fetcher.fetch_mairui_daily_bars(
            conn, trade_date=DAY, user_id=OWNER, batch_kind=kind, codes_filter=codes,
            universe=universe,
        )
    conn.execute.assert_not_called()
