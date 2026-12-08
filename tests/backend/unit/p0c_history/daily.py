"""TA157 用的日线历史回放，只接受合成会话及测试目录。"""
from __future__ import annotations

import json

from probes import tb140_history_load as history_load
from probes.tb140_daily_bars import Halt, mkt
from probes.tb140_history_backfill import history_path

from . import require_workspace
from .backfill import atomic_save, load_codes, load_counter


def run_history(*, wire, read_placeholder, root, ledger, codes_file, st, et):
    require_workspace(root, ledger, codes_file)
    start, end = history_load.parse_window(st, et)
    codes, skipped = history_load.requestable_history_codes(load_codes(codes_file))
    state = load_counter(ledger)
    summary = {"mode": "history", "skipped_codes": skipped, "calls": 0, "halt": None}
    if state["halted"] or (root / "STOP").exists():
        raise Halt("halted_before_start")
    secret = read_placeholder()
    for code in codes:
        if code in state["done_history"]:
            continue
        state["total"] += 1
        state["by_kind"]["history"] = state["by_kind"].get("history", 0) + 1
        atomic_save(ledger, state)
        response = wire.get(history_path(code, secret, start, end), allow_redirects=False)
        summary["calls"] += 1
        if response.status_code != 200:
            raise Halt("synthetic_http_failure")
        with (root / "history.jsonl").open("a", encoding="utf-8") as target:
            target.write(json.dumps({"code": code, "body": response.json()}) + "\n")
        if history_load._bj_write_unconfirmed({"code": f"{code}.{mkt(code)}"}):
            summary.setdefault("blocked_bj_unconfirmed", []).append(code)
            continue
        state["done_history"].append(code)
        state.setdefault("history_windows", {})[code] = {
            "st": start.isoformat() if start else None, "et": end.isoformat() if end else None,
        }
        atomic_save(ledger, state)
    summary["remaining"] = len(set(codes) - set(state["done_history"]))
    with (root / "runs.jsonl").open("a", encoding="utf-8") as target:
        target.write(json.dumps(summary, ensure_ascii=False) + "\n")
    return summary
