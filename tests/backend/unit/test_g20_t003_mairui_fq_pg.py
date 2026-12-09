# ruff: noqa: S101
"""G2-0-T003 补测（沪深 T7–T9、北交所 B2，及卡 §4 读口验收）：真实 PG，假 transport，零真调。

依据：reports/ROOT-1209/G2-0-T003-card.md §3.2–§3.4、§4。
- 每用例一个新迁移的临时库（isolated_pg）；缺 AIA_TEST_DATABASE_URL 或连不上直接失败，不 skip。
- 零真调：autouse 守卫覆盖全部出网出口（回环 / AF_UNIX 放行仅供本地 PG）；T7 的假 transport
  是 fetch_mairui_daily_bars 的 transport 参数，不经 egress。
- 夹具代码只用 999991–999995；行读取一律 row._mapping[...]。
- T8 / T9 的 f 是**合成**序列（按 ref_price 公式在测试内独立算出）：只能证明比对程序和本地换算
  自洽，不能证明麦蕊 f 与本地换算一致，后者属 G2-1（未验证，待编排者逐次批）。相对误差阈值
  1e-6 沿用 reports/DU-1209/DU-2.md §5 验收 3，非新出处。
"""

from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator, Sequence
from decimal import Decimal
from typing import Any

import pytest
from app.db.tables.market import daily_bars, ex_rights_events, raw_payloads, securities, trading_calendar
from app.ingest import daily_bars as ingest
from app.ingest.adjusted_events import record_jnfh_events
from app.ingest.adjusted_jnfh_package import parse_jnfh_package
from app.ingest.gbbq import AdjustmentEvent, compute_adjust_factors
from app.marketdata.bars_read import BarsQuery
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.marketdata.owned_daily_read import OwnedDailyBarsReader
from sqlalchemy import Connection, Engine, insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from starlette.datastructures import QueryParams

from tests.backend.g20_t003_support import FORBIDDEN_PORTS, EgressGuard
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

SH1, SZ2, SH3, SZ4, BJ5 = "999991.SH", "999992.SZ", "999993.SH", "999994.SZ", "999995.BJ"
LICENCE = uuid.UUID(int=0x7003)
OWNER = uuid.UUID(int=0x7004)
AT = dt.datetime(2026, 11, 20, 10, 0, tzinfo=dt.UTC)
TOLERANCE = Decimal("1e-6")  # 沿用 DU-2.md §5 验收 3（非新出处）
SNAP = "a" * 64
# 2026-11-02 起三周共 15 个交易日（测试日历，周一至周五）。
DAYS = [dt.date(2026, 11, 2) + dt.timedelta(days=i) for i in range(19) if (i % 7) < 5]
SUSPENDED = dt.date(2026, 11, 5)
DIVIDEND_EX, RIGHTS_EX, BONUS_EX = dt.date(2026, 11, 10), dt.date(2026, 11, 13), dt.date(2026, 11, 16)


@pytest.fixture(autouse=True)
def guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[EgressGuard]:
    # 先于 isolated_pg 校验端口，psycopg 的 libpq 连接不经过 Python socket 守卫。
    configured = os.environ.get("AIA_TEST_DATABASE_URL")
    if configured:
        try:
            port = make_url(configured).port
        except (ArgumentError, ValueError):
            pytest.fail("AIA_TEST_DATABASE_URL 格式无效", pytrace=False)
        if port in FORBIDDEN_PORTS:
            pytest.fail(f"AIA_TEST_DATABASE_URL 使用了保留端口 {port}", pytrace=False)
    guard = EgressGuard(monkeypatch, allow_loopback=True)  # 仅回环 / AF_UNIX 放行，给本地 PG
    yield guard
    assert guard.calls == [], f"未声明的出网出口被触碰：{guard.calls}"


def _raw_closes() -> dict[dt.date, Decimal]:
    closes = {day: Decimal("10.00") + Decimal(i) * Decimal("0.05") for i, day in enumerate(DAYS)}
    closes[SUSPENDED] = closes[DAYS[DAYS.index(SUSPENDED) - 1]]  # 停牌日沿用前收
    return closes


def _parsed_series() -> tuple[dict[dt.date, Decimal], set[dt.date]]:
    """原始收盘与停牌日都取自主线解析器对 f 形状响应的输出（停牌日 sf=1，价格沿用前收）。"""
    closes = _raw_closes()
    body = [{"t": d.isoformat(), "o": c, "h": c, "l": c, "c": c, "pc": c, "v": Decimal("1.00"),
             "a": Decimal("100.00"), "sf": 1 if d == SUSPENDED else 0} for d, c in closes.items()]
    result = ingest.parse_history(SH1, DAYS[0], DAYS[-1], body)
    assert result.gaps == () and len(result.bars) == len(DAYS)
    return ({b.trade_date: b.close for b in result.bars if b.close is not None},
            {b.trade_date for b in result.bars if b.is_suspended})


def _payload(conn: Connection) -> uuid.UUID:
    return conn.execute(insert(raw_payloads).values(
        endpoint="/hscp/jnfh/{code}/", params_hash="a" * 64, body={"synthetic": True},
        body_hash="b" * 64, fetched_at=AT,
    ).returning(raw_payloads.c.id)).scalar_one()


def _jnfh(ex: dt.date, **changes: str) -> dict[str, str]:
    base = {"code": SH1, "line": "实施", "sdate": (ex - dt.timedelta(days=4)).isoformat(),
            "cdate": ex.isoformat(), "give": "0", "change": "0", "send": "0"}
    return base | changes


def _stored_events(conn: Connection) -> list[AdjustmentEvent]:
    """把库里的事件行读成本地换算的输入；快照哈希统一成 SNAP（compute 只认单快照）。"""
    rows = conn.execute(select(ex_rights_events).where(
        ex_rights_events.c.code == SH1).order_by(ex_rights_events.c.ex_date)).all()
    return [AdjustmentEvent(
        code=r._mapping["code"], ex_date=r._mapping["ex_date"], snapshot_sha256=SNAP,
        cash_per_share=r._mapping["cash_per_share"], rights_price=r._mapping["rights_price"],
        bonus_ratio=r._mapping["bonus_ratio"], rights_ratio=r._mapping["rights_ratio"],
    ) for r in rows]


def _local_qfq(events: Sequence[AdjustmentEvent], closes: dict[dt.date, Decimal],
               code: str = SH1) -> dict[dt.date, Decimal]:
    """本地换算：product 的后复权连乘 ÷ 末日因子 × 原始收盘＝前复权价。"""
    result = compute_adjust_factors(code=code, trade_dates=DAYS, raw_closes=closes,
                                    events=list(events), snapshot_sha256=SNAP)
    assert result.issues == ()
    assert result.factors[DAYS[0]] == Decimal(1)  # 首个除权日之前累计因子恒为 1
    last = result.factors[DAYS[-1]]
    assert last is not None
    return {d: closes[d] * (f / last) for d, f in result.factors.items() if f is not None}


def _synthetic_f(events: Sequence[AdjustmentEvent], closes: dict[dt.date, Decimal]
                 ) -> dict[dt.date, Decimal]:
    """独立公式（不调用产品 ref_price / compute）：f[d]＝收盘[d]×Π(除权日>d)(参考价/前收)。"""
    def ratio(event: AdjustmentEvent) -> Decimal:
        previous = DAYS[DAYS.index(event["ex_date"]) - 1]
        pc = closes[previous]
        reference = ((pc - event["cash_per_share"] + event["rights_price"] * event["rights_ratio"])
                     / (1 + event["bonus_ratio"] + event["rights_ratio"]))
        return reference / pc

    out: dict[dt.date, Decimal] = {}
    for day in DAYS:
        scale = Decimal(1)
        for event in events:
            if event["ex_date"] > day:
                scale *= ratio(event)
        out[day] = closes[day] * scale
    return out


def _compare(local: dict[dt.date, Decimal], f: dict[dt.date, Decimal],
             events_for_f: Sequence[AdjustmentEvent], suspended: set[dt.date]
             ) -> dict[str, list[dt.date]]:
    """比对程序（测试内）：相对误差 < 1e-6；停牌日剔除；配股受影响区间标缺口，不计通过也不计失败。"""
    rights_days = [e["ex_date"] for e in events_for_f if e["rights_price"] or e["rights_ratio"]]
    out: dict[str, list[dt.date]] = {"pass": [], "fail": [], "rights_gap": [], "suspended": []}
    for day in DAYS:
        if day in suspended:
            out["suspended"].append(day)
        elif any(day < ex for ex in rights_days):
            out["rights_gap"].append(day)
        elif abs(local[day] - f[day]) / abs(f[day]) < TOLERANCE:
            out["pass"].append(day)
        else:
            out["fail"].append(day)
    return out


def _ev(ex: dt.date, **values: str) -> AdjustmentEvent:
    base = {"cash_per_share": "0", "rights_price": "0", "bonus_ratio": "0", "rights_ratio": "0"}
    parsed = {k: Decimal(v) for k, v in (base | values).items()}
    return AdjustmentEvent(code=SH1, ex_date=ex, snapshot_sha256=SNAP, **parsed)  # type: ignore[typeddict-item]


# ------------------------------------------------------------------------------------ T7
def test_t003_f_fetched_at_is_receive_time(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Any,  # noqa: F811
) -> None:
    """T7：f 形状的响应经主线拉取并落库，fetched_at 取最后一个响应收到的时刻。

    同一交易日两只夹具码各一页：首个响应前读钟恒为 t0；紧跟两次响应的读钟分别为 t1a、t1b。
    首个响应到达后每次读钟都严格递增；若落库前再次读钟，读数为 t1b + 5 秒。
    f 基准数据的落点未定（未验证）；此处只钉住「若经主线路径落库，fetched_at 的语义」。
    会让它失败的错误实现：fetched_at 用交易日 t（当日零点）、请求发出时刻 t0、响应之后任一次重新采样
    的时刻（含落库前重新读钟）、或第一页收到时刻 t1a（一批一值须取最后响应的接收时刻）。
    """
    day = dt.date(2026, 11, 12)
    t0 = dt.datetime(2026, 11, 12, 10, 0, 0, tzinfo=dt.UTC)
    t1a, t1b = (t0 + dt.timedelta(seconds=s) for s in (7, 19))
    state: dict[str, Any] = {"now": t0, "armed": False}
    readings: list[dt.datetime] = []

    def clock() -> dt.datetime:
        """首个响应前返回 t0；收到响应后每次读钟都立即推进，读数严格递增。"""
        value = state["now"]
        if state["armed"]:
            state["now"] = value + dt.timedelta(seconds=5)
        readings.append(value)
        return value  # type: ignore[no-any-return]

    monkeypatch.setattr(ingest, "daily_universe", lambda *_a, **_k: [SH1, SZ2])
    responses = iter([t1a, t1b])
    calls: list[str] = []

    def transport(code: str, start: dt.date, end: dt.date) -> tuple[int, Any]:
        calls.append(code)
        body = [{"t": day.isoformat(), "o": Decimal("9.50"), "h": Decimal("9.70"),
                 "l": Decimal("9.40"), "c": Decimal("9.50"), "pc": Decimal("9.45"),
                 "v": Decimal("1.23"), "a": Decimal("500.50"), "sf": 0}]
        payload = ingest.parse_history(code, start, end, body)
        state.update(now=next(responses), armed=True)  # 响应交给产品时的接收时刻
        return 200, payload

    grant = ingest.DailyBarsGrant(OWNER, LICENCE, uuid.UUID(int=0x7005),
                                  t0 - dt.timedelta(hours=1), t0 + dt.timedelta(hours=8), "0" * 64)
    with isolated_pg.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=day, is_open=True))
        ingest.fetch_mairui_daily_bars(
            conn, trade_date=day, user_id=OWNER, transport=transport,
            stop_path=tmp_path / "STOP", halt_path=tmp_path / "HALT",
            grant_reader=lambda: grant, clock=clock,
            run_recorder=lambda *_a, **_k: None,
        )
        rows = conn.execute(select(daily_bars).order_by(daily_bars.c.code)).all()
    assert calls == [SH1, SZ2]
    assert [r._mapping["code"] for r in rows] == [SH1, SZ2]
    stamps = {r._mapping["fetched_at"] for r in rows}
    assert stamps == {t1b}
    later = [r for r in readings if r > t1b]  # 响应之后若有重新读钟，其读数都更晚，不得被当作 fetched_at
    midnight = dt.datetime.combine(day, dt.time(0), dt.UTC)
    assert not stamps & {t0, t1a, midnight, *later}
    assert all(r._mapping["adj_type"] == "none" and r._mapping["source"] == "mairui" for r in rows)


# ------------------------------------------------------------------------------------ T8
def test_t003_f_benchmark_compare_local_qfq(isolated_pg: Engine) -> None:  # noqa: F811
    """T8：本地换算 qfq 与合成 f 逐日相对误差 < 1e-6；事件经 JNFH 入库再读回。

    1 次派息（每 10 股派 2 元）＋ 1 次送转（每 10 股送 3 股），配股为 0；含 1 个停牌日。
    会让它失败的错误实现：①方向反（后复权当前复权）；②派息漏算（cash 为 0 或映射少除 10）；
    ③送转比例错；④比较用绝对误差掩盖比例错（大数小比例差被放过 / 小数大比例差被放过）；
    ⑤停牌日参与比对。f 为合成序列，不证明麦蕊 f 与本地一致（G2-1，未验证）。
    """
    closes, suspended = _parsed_series()
    with isolated_pg.begin() as conn:
        raw = _payload(conn)
        written = record_jnfh_events(
            conn, [_jnfh(DIVIDEND_EX, send="2"), _jnfh(BONUS_EX, give="3")],
            code=SH1, licence_id=LICENCE, raw_payload_id=raw, registered_at=AT)
        events = _stored_events(conn)
    assert written == 2
    assert [(e["ex_date"], e["cash_per_share"], e["bonus_ratio"], e["rights_ratio"])
            for e in events] == [
        (DIVIDEND_EX, Decimal("0.2"), Decimal(0), Decimal(0)),
        (BONUS_EX, Decimal(0), Decimal("0.3"), Decimal(0)),
    ]
    f = _synthetic_f(events, closes)
    local = _local_qfq(events, closes)
    verdict = _compare(local, f, events, suspended)
    assert verdict["fail"] == [] and verdict["rights_gap"] == []
    assert suspended == {SUSPENDED} and verdict["suspended"] == [SUSPENDED]
    assert verdict["pass"] == [d for d in DAYS if d != SUSPENDED]
    assert local[DAYS[0]] != closes[DAYS[0]]  # 非恒等：前复权确实改了价

    no_cash = [_ev(DIVIDEND_EX, cash_per_share="0"), events[1]]  # 把本地事件派息改 0
    assert _compare(_local_qfq(no_cash, closes), f, events, suspended)["fail"] != []
    scaled = [events[0], _ev(BONUS_EX, bonus_ratio="0.03")]  # 送转比例少一位
    assert _compare(_local_qfq(scaled, closes), f, events, suspended)["fail"] != []
    reversed_direction = {d: closes[d] * (closes[d] / f[d]) for d in DAYS}
    assert _compare(reversed_direction, f, events, suspended)["fail"] != []
    relative_pass = {d: v * (1 + Decimal("5e-7")) for d, v in f.items()}  # 相对 5e-7：通过
    relative_fail = {d: v * (1 + Decimal("5e-6")) for d, v in f.items()}  # 相对 5e-6：失败
    assert _compare(relative_pass, f, events, set())["fail"] == []
    assert _compare(relative_fail, f, events, set())["pass"] == []
    big = {**f, DAYS[0]: Decimal("1000000.0")}  # 绝对差 0.5 > 1e-6 但相对 5e-7：比例口径下通过
    assert _compare({**big, DAYS[0]: Decimal("1000000.5")}, big, events, set())["fail"] == []


# ------------------------------------------------------------------------------------ T9
def test_t003_benchmark_rights_event_flagged(isolated_pg: Engine) -> None:  # noqa: F811
    """T9：含配股的事件，比对结果把受影响区间标为「配股缺口」，不计通过也不计失败。

    前提（当前行为，G2-2③ 修复后应改）：JNFH 入库路径把 rights_price / rights_ratio 写 0；
    配股事件只能来自别的快照（此处用 tdx_gbbq 来源的夹具行）。
    会让它失败的错误实现：①配股按 0 算后比对「通过」（本地与 f 都漏配股时仍判通过），掩盖 G2-2③；
    ②把配股缺口计为失败；③受影响区间外的日子也被标缺口；④本地换算忽略配股字段。
    """
    closes, _ = _parsed_series()
    with isolated_pg.begin() as conn:
        raw = _payload(conn)
        record_jnfh_events(conn, [_jnfh(DIVIDEND_EX, send="2")], code=SH1, licence_id=LICENCE,
                           raw_payload_id=raw, registered_at=AT)
        conn.execute(insert(ex_rights_events).values(
            code=SH1, ex_date=RIGHTS_EX, cash_per_share=0, rights_price=Decimal("8.00"),
            bonus_ratio=0, rights_ratio=Decimal("0.3"), source="tdx_gbbq",
            snapshot_sha256="c" * 64, registered_at=AT))
        full = _stored_events(conn)
        jnfh_rows = conn.execute(select(ex_rights_events).where(
            ex_rights_events.c.source == "mairui_jnfh")).all()
    assert [(r._mapping["rights_price"], r._mapping["rights_ratio"]) for r in jnfh_rows] == [
        (Decimal(0), Decimal(0))]  # 前提：JNFH 路径写 0
    _, parsed = parse_jnfh_package([_jnfh(RIGHTS_EX, send="2")], code=SH1, licence_id=LICENCE)
    assert [(e.rights_price, e.rights_ratio) for e in parsed] == [(Decimal(0), Decimal(0))]
    assert [e["ex_date"] for e in full] == [DIVIDEND_EX, RIGHTS_EX]
    assert full[1]["rights_price"] == Decimal("8.00") and full[1]["rights_ratio"] == Decimal("0.3")

    f_full = _synthetic_f(full, closes)
    verdict = _compare(_local_qfq(full, closes), f_full, full, set())
    assert verdict["rights_gap"] == [d for d in DAYS if d < RIGHTS_EX]
    assert verdict["fail"] == [] and verdict["pass"] == [d for d in DAYS if d >= RIGHTS_EX]
    # 本地换算确实用到配股字段：受影响区间内与独立公式一致（④）
    local_full = _local_qfq(full, closes)
    assert all(abs(local_full[d] - f_full[d]) / f_full[d] < TOLERANCE for d in DAYS)

    zero_rights = [full[0], _ev(RIGHTS_EX)]  # JNFH 只路径：配股按 0 算
    local_zero = _local_qfq(zero_rights, closes)
    f_zero = _synthetic_f(zero_rights, closes)
    assert all(abs(local_zero[d] - f_zero[d]) / f_zero[d] < TOLERANCE for d in DAYS)  # 裸比对全「通过」
    masked = _compare(local_zero, f_zero, full, set())  # 但事件已知含配股：必须标缺口，不能当通过
    assert masked["rights_gap"] == [d for d in DAYS if d < RIGHTS_EX]
    assert masked["fail"] == [] and set(masked["pass"]).isdisjoint(masked["rights_gap"])
    mismatch = _compare(local_zero, f_full, full, set())  # 本地漏配股、f 含配股：缺口而非失败
    assert mismatch["fail"] == [] and mismatch["rights_gap"] == masked["rights_gap"]


# ------------------------------------------------------------------------------------ B2
def _seed_security(conn: Connection, code: str, exchange: str) -> None:
    conn.execute(insert(securities).values(
        code=code, type="stock", name="合成" + code[:6], exchange=exchange,
        board="bse" if exchange == "BJ" else "main", listing_status="listed"))


def test_t003_bj_qfq_explicit_gap(isolated_pg: Engine) -> None:  # noqa: F811
    """B2：北交所 qfq 显式缺口——本地因子对 .BJ 全缺；个股 qfq 读口返回空＋bars/no_source。

    BJ n 行只有价格、量额为 NULL（经产品 price_only 写入）；qfq 读不得回落成 none 价冒充。
    会让它失败的错误实现：①缺因子按 1 补齐（BJ 返回恒等因子）；②BJ 量额补零（NULL 写成 0）；
    ③qfq 读口把库里的 none 行回落当 qfq；④周 K 读口另走一条回落路径。
    """
    bar = DailyBar(BJ5, DAYS[0], "none", Decimal("10.00"), Decimal("10.20"), Decimal("9.90"),
                   Decimal("10.00"), Decimal("9.95"), None, None, False)
    with isolated_pg.begin() as conn:
        _seed_security(conn, BJ5, "BJ")
        stats = upsert_daily_bars(conn, DailyBarsResult(bars=(bar,)), source="mairui",
                                  licence_id=LICENCE, fetched_at=AT, price_only=True)
        stored = conn.execute(select(daily_bars).where(daily_bars.c.code == BJ5)).all()
    assert stats.inserted == 1 and len(stored) == 1
    mapping = stored[0]._mapping
    assert mapping["adj_type"] == "none" and mapping["close"] == Decimal("10.00")
    assert mapping["volume"] is None and mapping["amount"] is None

    event = AdjustmentEvent(code=BJ5, ex_date=DIVIDEND_EX, snapshot_sha256=SNAP,
                            cash_per_share=Decimal("0.2"), rights_price=Decimal(0),
                            bonus_ratio=Decimal(0), rights_ratio=Decimal(0))
    for events in ([], [event]):
        factors = compute_adjust_factors(
            code=BJ5, trade_dates=DAYS, raw_closes=_raw_closes(), events=events,
            snapshot_sha256=SNAP)
        assert factors.issues == ("adjust_factor_missing",)
        assert all(value is None for value in factors.factors.values())
        assert set(factors.factors) == set(DAYS)

    reader = OwnedDailyBarsReader(isolated_pg, market_rules=None)
    for freq in ("d", "w"):
        content = reader.read(OWNER, BJ5, BarsQuery.parse(QueryParams(f"freq={freq}&adjust=qfq")))
        assert content["items"] == [] and content["adjust"] == "qfq"
        assert content["adjust_as_of"] is None and content["data_status"] == "unavailable"
        assert [(g["key"], g["reason"]) for g in content["gaps"]] == [("bars", "no_source")]
    with isolated_pg.connect() as conn:
        assert len(conn.execute(select(daily_bars).where(daily_bars.c.code == BJ5)).all()) == 1


# ------------------------------------------------------------------------------------ §4
def test_t003_s4_qfq_read_stays_placeholder(isolated_pg: Engine) -> None:  # noqa: F811
    """卡 §4：日 K / 周 K 的 qfq 读口在 G2-0 后行为不变——仍为空＋缺口，f 数据未被接入读口。

    库里已有本人许可下的 none 日线（9.50 价位的 f 形状行经主线路径落成 none）；qfq 读口仍返回空。
    会让它失败的错误实现：补测顺手把 f / none 价接进 qfq 读口（周 K 同理）；adjust_as_of 被填值。
    """
    with isolated_pg.begin() as conn:
        for code, exchange in ((SH1, "SH"), (SZ2, "SZ"), (SH3, "SH"), (SZ4, "SZ")):
            _seed_security(conn, code, exchange)
            bar = DailyBar(code, DAYS[0], "none", Decimal("9.50"), Decimal("9.70"),
                           Decimal("9.40"), Decimal("9.50"), Decimal("9.45"), Decimal(123),
                           Decimal("500.50"), False)
            upsert_daily_bars(conn, DailyBarsResult(bars=(bar,)), source="mairui",
                              licence_id=LICENCE, fetched_at=AT)
    reader = OwnedDailyBarsReader(isolated_pg, market_rules=None)
    for code in (SH1, SZ2, SH3, SZ4):
        for freq in ("d", "w"):
            query = BarsQuery.parse(QueryParams(f"freq={freq}&adjust=qfq"))
            content = reader.read(OWNER, code, query)
            assert content["items"] == [] and content["adjust_as_of"] is None
            assert content["data_status"] == "unavailable"
            assert [(g["key"], g["reason"]) for g in content["gaps"]] == [("bars", "no_source")]
