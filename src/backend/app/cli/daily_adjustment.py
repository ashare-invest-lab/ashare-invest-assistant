"""Register a local bare gbbq snapshot and compute today's owned adjustment factors."""
import argparse
import re
from datetime import date
from pathlib import Path
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.db.engine import engine_for
from app.ingest.gbbq import GbbqRefused, load_pytdx_keys, read_gbbq_file
from app.ingest.horizon_adjust_daily import produce_owned_close


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=UUID, required=True)
    parser.add_argument("--code", required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument(
        "--complete-sha256", help="只收经核实的完整替换回执摘要。缺省不撤回。",
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if not args.apply:
        print("adjustment_apply_required")
        return 1
    if re.fullmatch(r"[0-9]{6}\.(SH|SZ)", args.code) is None:
        print("adjustment_unsupported_identity")
        return 1
    try:
        snapshot = read_gbbq_file(args.snapshot, load_pytdx_keys())
        settings = Settings(_env_file=None)
        if settings.database_url is None:
            print("adjustment_database_unconfigured")
            return 1
        version = produce_owned_close(
            engine_for(settings.database_url.get_secret_value()), owner=args.owner, code=args.code,
            start=args.start, snapshot=snapshot, complete_sha256=args.complete_sha256,
        )
    except GbbqRefused as exc:
        print(str(exc))
        return 1
    except (KeyError, OSError, RuntimeError, SQLAlchemyError, TypeError, ValueError):
        print("adjustment_inputs_refused")
        return 1
    print("adjustment_factor_registered" if version is not None else "adjustment_no_active_event")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
