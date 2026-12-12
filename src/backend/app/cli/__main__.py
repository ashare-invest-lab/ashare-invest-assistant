"""``python -m app.cli <command> ...``。"""

from __future__ import annotations

import sys
from collections.abc import Callable

from app.cli.calendar_seed import main as calendar_seed_main
from app.cli.cards_import import main as cards_import_main
from app.cli.daily_bars_backfill import main as daily_bars_backfill_main
from app.cli.daily_bars_bj import main as daily_bars_bj_main
from app.cli.daily_bars_gaps import main as daily_bars_gaps_main
from app.cli.daily_bars_halt_clear import main as daily_bars_halt_clear_main
from app.cli.daily_bars_multiday import main as daily_bars_multiday_main
from app.cli.daily_bars_recover import main as daily_bars_recover_main
from app.cli.daily_bars_se1 import main as daily_bars_se1_main
from app.cli.daily_g2_declare import main as daily_g2_declare_main
from app.cli.delete_user_data import main as delete_user_data_main
from app.cli.fund_flow_raw import main as fund_flow_raw_main
from app.cli.income_statement_raw import main as income_statement_raw_main
from app.cli.index_bars_backfill import main as index_bars_backfill_main
from app.cli.mairui_close_compare import main as mairui_close_compare_main
from app.cli.mairui_licence_bind import main as mairui_licence_bind_main
from app.cli.master_bootstrap import main as master_bootstrap_main
from app.cli.minute_bars_backfill import main as minute_bars_backfill_main
from app.cli.tdx_import import daily_main as tdx_daily_main
from app.cli.tdx_import import intraday_main as tdx_intraday_main
from app.cli.tdx_parquet import main as tdx_parquet_main

COMMANDS: dict[str, Callable[[list[str]], int]] = {
    "delete-user-data": delete_user_data_main,
    "master-bootstrap": master_bootstrap_main,
    "calendar-seed": calendar_seed_main,
    "mairui-licence-bind": mairui_licence_bind_main,
    "mairui-close-compare": mairui_close_compare_main,
    "daily-bars-backfill": daily_bars_backfill_main,
    "daily-bars-bj": daily_bars_bj_main,
    "fund-flow-raw": fund_flow_raw_main,
    "income-statement-raw": income_statement_raw_main,
    "index-bars-backfill": index_bars_backfill_main,
    "daily-bars-multiday": daily_bars_multiday_main,
    "minute-bars-backfill": minute_bars_backfill_main,
    "daily-bars-recover": daily_bars_recover_main,
    "daily-bars-gaps": daily_bars_gaps_main,
    "daily-bars-se1": daily_bars_se1_main,
    "daily-bars-halt-clear": daily_bars_halt_clear_main,
    "cards-import": cards_import_main,
    "daily-g2-declare": daily_g2_declare_main,
    "daily-bars-import-tdx": tdx_daily_main,
    "intraday-bars-import-tdx": tdx_intraday_main,
    "intraday-bars-convert-tdx": tdx_parquet_main,
}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in COMMANDS:
        print(
            "用法：python -m app.cli delete-user-data --user-id <uuid> [--execute]\n"
            "      python -m app.cli master-bootstrap [--sources a,b]\n"
            "      python -m app.cli calendar-seed [--apply]\n"
            "      python -m app.cli daily-g2-declare --catalog PATH [--apply]\n"
            "      python -m app.cli mairui-licence-bind --manifest <file> "
            "[--from-licence UUID] [--rollback] [--apply]\n"
            "      python -m app.cli fund-flow-raw {capture,read} --code CODE [--output FILE]\n"
            "      python -m app.cli income-statement-raw capture --code CODE\n"
            "      python -m app.cli index-bars-backfill --start YYYY-MM-DD --end YYYY-MM-DD "
            "[--max-calls N] [--apply]\n"
            "      python -m app.cli daily-bars-backfill --years 3 "
            "[--trade-date YYYY-MM-DD] [--apply]\n"
            "      python -m app.cli minute-bars-backfill --code <######.SH|######.SZ> "
            "--date YYYY-MM-DD [--apply --max-calls N [--licence-id UUID]]\n"
            "      python -m app.cli daily-bars-bj --start YYYY-MM-DD --end YYYY-MM-DD "
            "--codes CODE --tag TAG --max-calls N --capture-only DIR [--price-only]\n"
            "      python -m app.cli daily-bars-recover --trade-date YYYY-MM-DD "
            "[--apply --approved-scope SHA256 --max-calls N]\n"
            "      python -m app.cli daily-bars-gaps [--days X] [--format json|md|both]\n"
            "      python -m app.cli daily-bars-se1 --code <6位>.SH|SZ --trade-date YYYY-MM-DD "
            "[--receipt-dir DIR] [--apply]\n"
            "      python -m app.cli daily-bars-halt-clear --approval ID "
            "[--scope listed|routine] [--id UUID]（默认只读）\n"
            "      python -m app.cli daily-bars-halt-clear --approval ID "
            "[--scope listed|routine] --apply --id UUID（仅一个 --id）\n"
            "      python -m app.cli daily-bars-import-tdx --root <dir> --audit-dir <dir> "
            "--until YYYY-MM-DD [--from YYYY-MM-DD] [--apply]\n"
            "      python -m app.cli intraday-bars-import-tdx --kind lc1|lc5 --root <dir> "
            "--audit-dir <dir> [--until YYYY-MM-DD] [--apply]\n"
            "      python -m app.cli intraday-bars-convert-tdx --root <dir> --out <dir> "
            "--catalog <file> [--from YYYY-MM-DD] [--until YYYY-MM-DD] [--apply]",
            file=sys.stderr,
        )
        return 2
    return COMMANDS[args[0]](args[1:])


if __name__ == "__main__":
    raise SystemExit(main())
