#!/usr/bin/env python3
"""T-B140c 离线自检：全部虚构数据，不连麦蕊、不读凭据、不连真实库、不改正式 STOP/账本。"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

from probes import tb140_history_backfill as retired
from probes import tb140_history_load as ld

PROBES = Path(__file__).resolve().parent
RESULTS: list[tuple[str, str]] = []


class Fail(AssertionError):
    pass


def check(name: str, fn: Any) -> None:
    try:
        fn()
        RESULTS.append((name, "PASS"))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((name, f"FAIL:{type(exc).__name__}:{exc}"))


def old_buggy_mkt(code: str) -> str:
    """既有 tb140_daily_bars.mkt 的宽泛规则，仅作对照，不调用原脚本。"""
    if code.startswith(("6", "9")):
        return "SH"
    if code.startswith(("4", "8")) or code.startswith("92"):
        return "BJ"
    return "SZ"


def test_market_prefixes() -> None:
    cases = {
        "000001": "SZ",
        "001234": "SZ",
        "002535": "SZ",
        "003000": "SZ",
        "300364": "SZ",
        "301218": "SZ",
        "302001": "SZ",
        "600519": "SH",
        "601611": "SH",
        "603000": "SH",
        "605000": "SH",
        "688018": "SH",
        "689009": "SH",
        "920982": "BJ",
        "430001": "BJ",
        "831000": "BJ",
        "873000": "BJ",
    }
    for code, mkt in cases.items():
        assert ld.market_of(code) == mkt, (code, ld.market_of(code), mkt)
        assert ld.qualified_code(code) == f"{code}.{mkt}"
    # 既有缺陷：920 被判成 SH；未知前缀被回落成 SZ。
    assert old_buggy_mkt("920982") == "SH"
    assert ld.market_of("920982") == "BJ"
    try:
        ld.market_of("900001")  # 沪 B，不在 A 股允许名单
        raise Fail("900001 should be rejected")
    except ld.CodeReject:
        pass
    try:
        ld.market_of("123456")
        raise Fail("unknown prefix should be rejected")
    except ld.CodeReject:
        pass
    try:
        ld.market_of("1")
        raise Fail("short code should be rejected")
    except ld.CodeReject:
        pass


def _bar(**over: Any) -> dict[str, Any]:
    base = {"t": "2024-01-02", "o": 10, "h": 11, "l": 9.5, "c": 10.5, "v": 12, "a": 12500.5, "pc": 10, "sf": 0}
    base.update(over)
    return base


def test_normalize_and_units() -> None:
    rows, rejects = ld.normalize_history("000001", [_bar(), _bar(t="20231113", v=1, a=100)])
    assert rejects == []
    assert rows[0]["trade_date"] == "2023-11-13"
    assert rows[1]["trade_date"] == "2024-01-02"
    assert rows[1]["code"] == "000001.SZ"
    assert rows[1]["adj_type"] == "none"
    assert rows[1]["source"] == "mairui"
    assert rows[1]["volume"] == 1200  # 12 手 × 100 股
    assert rows[1]["amount"] == "12500.5"
    assert rows[1]["is_suspended"] is False
    sus, _ = ld.normalize_history("000001", [_bar(sf=1, v=0, a=0, o=10, h=10, l=10, c=10)])
    assert sus[0]["is_suspended"] is True
    assert sus[0]["volume"] == 0


def test_validation_rejects() -> None:
    # 窗口外跳过，不入库、不伪造
    assert (ld.HIST_ST, ld.HIST_ET) == (date(2023, 11, 13), date(2026, 11, 13))
    rows, rejects = ld.normalize_history("000001", [_bar(t="2020-01-01"), _bar(t="2026-11-14")], st=ld.HIST_ST, et=ld.HIST_ET)
    assert rows == []
    assert {r["reason"] for r in rejects} == {"date_out_of_window"}
    # OHLC 矛盾
    _, bad = ld.normalize_history("000001", [_bar(h=9, l=10)])
    assert bad[0]["reason"] == "ohlc_inconsistent"
    _, neg = ld.normalize_history("000001", [_bar(o=-1, h=11, l=-2, c=10)])
    assert neg[0]["reason"] == "ohlc_not_positive"
    # 身份不一致
    _, ident = ld.normalize_history("000001", [_bar(code="600519.SH")])
    assert ident[0]["reason"] == "identity_mismatch"
    # 非 list
    try:
        ld.normalize_history("000001", {"t": "2024-01-02"})
        raise Fail("dict body should fail")
    except ld.RowReject as exc:
        assert "not_list" in str(exc)
    # 窗口边界内
    rows, rej = ld.normalize_history("600519", [_bar(t="2026-11-13"), _bar(t="2023-11-13")])
    assert rej == []
    assert [r["code"] for r in rows] == ["600519.SH", "600519.SH"]


def test_sql_and_conflict() -> None:
    rows, _ = ld.normalize_history("688018", [_bar()])
    sql = ld.render_insert_sql(rows, None, bind_note="pending_bind")
    assert "ON CONFLICT (code, trade_date, adj_type) DO NOTHING" in sql
    assert "source_licence_id" in sql
    assert "NULL" in sql
    assert "'none'" in sql
    assert "'688018.SH'" in sql
    assert ",1200," in sql or ",1200)" in sql.split("VALUES", 1)[1]
    assert "DELETE FROM" not in sql.upper() and "TRUNCATE" not in sql.upper()
    assert "pending_bind" in sql
    uid = "12345678-1234-4234-8234-123456789abc"
    sql2 = ld.render_insert_sql(rows, uid, bind_note="bound")
    assert f"'{uid}'::uuid" in sql2
    stats = ld.apply_insert_offline(set(), rows)
    assert stats == {"inserted": 1, "skipped_existing": 0, "total": 1}
    stats2 = ld.apply_insert_offline({("688018.SH", "2024-01-02", "none")}, rows)
    assert stats2["inserted"] == 0 and stats2["skipped_existing"] == 1
    lid, note = ld.resolve_active_licence([])
    assert lid is None and note == "pending_bind"
    lid, note = ld.resolve_active_licence([uid])
    assert lid == uid and note == "bound"
    lid, note = ld.resolve_active_licence([uid, "12345678-1234-4234-8234-123456789abd"])
    assert lid is None and note == "pending_bind_ambiguous"


def test_offline_insert_blocks_unconfirmed_bj() -> None:
    # 主动撤销旧确认，使本用例不依赖其他自检的运行顺序。
    try:
        ld.confirm_bj_offline_volume_units([])
        raise Fail("empty comparison must revoke confirmation and fail")
    except ld.RowReject:
        pass
    bj_rows, rejects = ld.normalize_history("920801", [_bar()])
    assert rejects == []
    existing: set[tuple[str, str, str]] = set()
    stats = ld.apply_insert_offline(existing, bj_rows)
    assert stats == {"inserted": 0, "skipped_existing": 0, "total": 0,
                     "blocked_bj_unconfirmed": 1}
    assert ("920801.BJ", "2024-01-02", "none") not in existing
    sh_rows, _ = ld.normalize_history("689801", [_bar()])
    sz_rows, _ = ld.normalize_history("302801", [_bar()])
    mixed = ld.apply_insert_offline(
        {("689801.SH", "2024-01-02", "none")}, bj_rows + sh_rows + sz_rows + sz_rows,
    )
    assert mixed == {"inserted": 1, "skipped_existing": 2, "total": 2,
                     "blocked_bj_unconfirmed": 1}


class FakePg:
    """内存假库：模拟 psycopg 3 的 cursor/transaction，不连真实 PG。"""

    def __init__(self) -> None:
        self.table: dict[tuple[str, str, str], tuple[Any, ...]] = {}
        self.statements: list[str] = []
        self.committed = 0
        self.rolled_back = 0
        self.closed = False
        self.fail_insert = False
        self.dsns: list[str] = []

    def execute(self, statement: Any) -> Any:
        # 公共 writer 的 SQLAlchemy 假连接；沿用原有表、事务与故障注入。
        from types import SimpleNamespace
        from sqlalchemy.dialects.postgresql import dialect

        sql = str(statement.compile(dialect=dialect()))
        params = statement.compile(dialect=dialect()).params
        self.statements.append(sql)
        columns = ("code", "trade_date", "adj_type", "open", "high", "low", "close",
                   "pre_close", "volume", "amount", "is_suspended", "source", "source_licence_id")
        result = []
        if getattr(statement, "is_insert", False):
            if self.fail_insert:
                raise RuntimeError("insert failed dsn=postgresql://mock-should-not-log")
            for name in params:
                if not name.startswith("code_m"):
                    continue
                suffix = name[len("code"):]
                row = {column: params[column + suffix] for column in columns}
                key = tuple(str(row[column]) for column in columns[:3])
                if key not in self.table:
                    self.table[key] = tuple(str(row[c]) if c in ("trade_date", "source_licence_id")
                                            and row[c] is not None else row[c] for c in columns)
                    result.append(row)
        else:
            for values in self.table.values():
                row = dict(zip(columns, values))
                row["trade_date"] = date.fromisoformat(row["trade_date"])
                result.append(row)
        return SimpleNamespace(all=lambda: [SimpleNamespace(**row) for row in result],
                               mappings=lambda: result)

    def transaction(self) -> Any:
        return _FakeTx(self)

    def cursor(self) -> Any:
        return _FakeCursor(self)

    def close(self) -> None:
        self.closed = True


class _FakeTx:
    def __init__(self, conn: FakePg) -> None:
        self.conn = conn

    def __enter__(self) -> FakePg:
        return self.conn

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type:
            self.conn.rolled_back += 1
        else:
            self.conn.committed += 1
        return False


class _FakeCursor:
    def __init__(self, conn: FakePg) -> None:
        self.conn = conn
        self._result: Any = None

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def execute(self, sql: str, params: Any = None) -> None:
        self.conn.statements.append(sql)
        stripped = " ".join(sql.split()).lower()
        if stripped.startswith("select count"):
            self._result = (len(self.conn.table),)
            return
        raise AssertionError("unexpected sql")

    def executemany(self, sql: str, seq: list[Any]) -> None:
        self.conn.statements.append(sql)
        upper = sql.upper()
        assert "ON CONFLICT" in upper and "DO NOTHING" in upper
        assert "%s" in sql
        assert "DELETE" not in upper and "TRUNCATE" not in upper and "UPDATE " not in upper
        assert "ALTER" not in upper and "DROP" not in upper
        if self.conn.fail_insert:
            raise RuntimeError("insert failed dsn=postgresql://mock-should-not-log")
        for params in seq:
            key = (str(params[0]), str(params[1]), str(params[2]))
            if key not in self.conn.table:
                self.conn.table[key] = tuple(params)
        self._result = None

    def fetchone(self) -> Any:
        return self._result


def test_stdlib_only_and_no_live_host() -> None:
    import re
    for mod in ("tb140_history_backfill", "tb140_history_load"):
        src = (PROBES / f"{mod}.py").read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import|from)\s+(requests|httpx)\b", src, re.M)
        assert "os.environ" not in src and "MAIRUI_LICENCE" not in src
    for name in ("tb140_history_backfill", "tb140_daily_bars", "tb140_history_supervisor"):
        src = (PROBES / f"{name}.py").read_text(encoding="utf-8")
        assert "api.mairuiapi.com" not in src and "psycopg.connect(" not in src
        assert "http.client" not in src and "os.environ" not in src
    svsrc = (PROBES / "tb140_history_supervisor.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(import|from)\s+(requests|httpx)\b", svsrc, re.M)
    assert "MAIRUI_LICENCE" not in svsrc
    assert "clear-stop" not in svsrc and "reset-halted" not in svsrc and "init-counter" not in svsrc


def test_retired_http_client_connection() -> None:
    # 默认工厂必须在 TLS 上下文或连接构造器之前退役；注入式假连接用例不受影响。
    with patch("ssl.create_default_context") as context_factory:
        with patch("http.client.HTTPSConnection") as connection_factory:
            try:
                retired.open_connection(timeout=12.0)
            except retired.Halt as exc:
                assert str(exc) == "retired_use_formal_daily_bars"
            else:
                raise AssertionError("retired connection factory unexpectedly opened a connection")
            context_factory.assert_not_called()
            connection_factory.assert_not_called()


def test_parameterized_insert_and_conflict() -> None:
    rows, _ = ld.normalize_history("000001", [_bar()])
    db = FakePg()
    first = ld.apply_daily_bars(db, rows, None)
    assert first == {"count_before": 0, "count_after": 1, "inserted": 1}
    again = ld.apply_daily_bars(db, rows, None)
    assert again == {"count_before": 1, "count_after": 1, "inserted": 0}
    sql = " ".join(db.statements)
    assert "ON CONFLICT" in sql and "DO NOTHING" in sql
    assert "DELETE" not in sql.upper() and "TRUNCATE" not in sql.upper()
    uid = "12345678-1234-4234-8234-123456789abc"
    db2 = FakePg()
    ld.apply_daily_bars(db2, rows, uid)
    params = next(iter(db2.table.values()))
    assert params[-1] == uid and params[0] == "000001.SZ" and params[8] == 1200


def main() -> int:
    tests = [
        ("market_prefixes_vs_old_bug", test_market_prefixes),
        ("normalize_units_adj_identity", test_normalize_and_units),
        ("validation_rejects", test_validation_rejects),
        ("sql_conflict_and_licence_bind", test_sql_and_conflict),
        ("offline_insert_blocks_unconfirmed_bj", test_offline_insert_blocks_unconfirmed_bj),
        ("stdlib_only_no_env_licence", test_stdlib_only_and_no_live_host),
        ("retired_http_client_connection", test_retired_http_client_connection),
        ("parameterized_insert_and_conflict", test_parameterized_insert_and_conflict),
    ]
    for name, fn in tests:
        check(name, fn)
    passed = sum(1 for _, s in RESULTS if s == "PASS")
    failed = [f"{n}: {s}" for n, s in RESULTS if s != "PASS"]
    print(json.dumps({"passed": passed, "failed": len(failed), "total": len(RESULTS), "detail": RESULTS}, ensure_ascii=False, indent=2))
    if failed:
        for line in failed:
            print(line, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
