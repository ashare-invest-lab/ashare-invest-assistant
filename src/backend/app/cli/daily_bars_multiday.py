"""Plan or queue missing SH/SZ daily history for a bounded request budget."""

import argparse
import datetime as dt
import uuid
from pathlib import Path

from app.config import Settings
from app.ingest.daily_bars_multiday import DEFAULT_PAGE_DAYS, MAX_PAGE_DAYS, MultidayBatch, schedule
from app.ingest.daily_bars_plan import DailyBarsPlanError
from app.ingest.daily_lists import DailyHaltError
from app.workers.jobs import _engine


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="daily-bars-multiday")
    parser.add_argument("--owner", required=True, type=uuid.UUID)
    parser.add_argument("--start", required=True, type=dt.date.fromisoformat)
    parser.add_argument("--end", required=True, type=dt.date.fromisoformat)
    parser.add_argument("--codes-file", required=True, type=Path)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--max-calls", required=True, type=int)
    parser.add_argument(
        "--page-days",
        type=int,
        default=DEFAULT_PAGE_DAYS,
        help=f"每次请求的开市日数，默认 {DEFAULT_PAGE_DAYS}，最多 {MAX_PAGE_DAYS}。"
             "上游单次行数上限未验证，长页请先单股单页核对。",
    )
    parser.add_argument("--apply", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--recheck-settled-empty", action="store_true",
                      help="仅单日。复查先前已结算为空、后来有同证盘后成交回执的实际缺口。")
    mode.add_argument("--recheck-settled-503", action="store_true",
                      help="仅单股单日、单笔。为已结算且完成停闩维护的 HTTP 503 登记一次新意图。")
    mode.add_argument("--retry-failed-page", action="store_true",
                      help="仅单股单日、单笔（--page-days 1、--max-calls 1），tag 不得与父页相同。"
                           "为已终态的「网络结果不明」或「200 空」页登记一次重试；"
                           "--apply 之后消费者会真调一次，须先取得授权。")
    args = parser.parse_args(argv)
    try:
        batch = MultidayBatch(
            args.tag, args.max_calls, args.page_days,
            recheck_settled_empty=args.recheck_settled_empty,
            recheck_settled_503=args.recheck_settled_503,
            retry_failed_page=args.retry_failed_page,
        )
        codes = [
            line.strip()
            for line in args.codes_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        settings = Settings()
        if args.apply and settings.daily_bars_source != "mairui":
            print("daily_bars_source_disabled")
            return 1
        with _engine(settings).begin() as conn:
            plan = schedule(
                conn,
                owner=args.owner,
                codes=codes,
                start=args.start,
                end=args.end,
                batch=batch,
                now=_now(),
                apply=args.apply,
            )
    except (OSError, UnicodeError):
        print("daily_bars_multiday_list_unreadable")
        return 1
    except (DailyBarsPlanError, DailyHaltError) as exc:
        print(str(exc))
        return 1
    except ValueError:
        print("daily_bars_multiday_invalid_configuration")
        return 1
    print(
        f"missing={plan.missing} estimated_pages={plan.pages} max_calls={batch.max_calls} "
        f"remaining_calls={plan.available_calls} enqueued={plan.enqueued} "
        f"protected={plan.protected} uncertain_days={plan.uncertain_days} "
        f"page_days={batch.page_days} provider_page_limit=未验证"
        + (f" retry_class={plan.retry_class} retry_evidence={plan.retry_evidence}"
           if plan.retry_class is not None else "")
    )
    if plan.limit_issue:
        print(plan.limit_issue)
        return int(args.apply)
    return 0
