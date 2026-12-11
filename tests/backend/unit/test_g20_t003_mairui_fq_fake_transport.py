# ruff: noqa: S101
"""G2-0-T003 补测（沪深 T1–T6、北交所 B1；无真实 PG）：麦蕊前复权 f/fr 口径只用假 transport。

依据：reports/ROOT-1209/G2-0-T003-card.md §3.1–§3.3（单：tasks/G2-0-T003-1209.md）。
- 零真调：文件级 autouse 守卫覆盖全部出网出口（见 tests.backend.g20_t003_support），
  只有用例内声明的假 transport 放行；每个出口另有一条「触碰即拦」元用例。
- 夹具代码只用 999991–999995。999 号段不在 market_of 白名单，需走路由层的用例只在测试内
  替换 daily_bars.market_of，并另设「不替换即拒」用例；产品前缀识别与 920 规则不放宽。
- 麦蕊 f/fr 的真实口径（差别、基准日、v/a 单位、是否整段重写）假 transport 核不出：未验证，待 G2-1 真调。
- 不使用 skip / xfail / importorskip，不读源码文本。
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import socket
import sys
import types
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from app.marketdata import daily_amount_unit as amount_unit
from app.ingest import daily_bars as bars
from app.ingest.daily_lists import DailyHaltError
from app.marketdata.bars_read import BarsQuery, empty_bars
from app.marketdata.daily_bars import SF_UNKNOWN, BarGap, DailyBar
from app.marketdata.owned_daily_read import OwnedDailyBarsReader
from starlette.datastructures import QueryParams

from tests.backend.g20_t003_support import EgressGuard, EgressTripped, trip_probe_calls

ROOT = Path(__file__).resolve().parents[3]
DAY = dt.date(2026, 11, 12)
NOW = dt.datetime(2026, 11, 12, 18, 0, tzinfo=dt.UTC)
SH1, SZ2, SH3, SZ4, BJ5 = (
    "999991.SH", "999992.SZ", "999993.SH", "999994.SZ", "999995.BJ",
)
SH_SZ_CODES = (SH1, SZ2, SH3, SZ4)
# 夹具码 → 市场；只在测试内替换前缀识别时使用（产品白名单不含 999）。
FIXTURE_MARKETS = {"999991": "SH", "999992": "SZ", "999993": "SH", "999994": "SZ"}
REAL_MARKET_OF = bars.market_of


@pytest.fixture(autouse=True)
def guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[EgressGuard]:
    guard = EgressGuard(monkeypatch, allow_loopback=False)
    yield guard
    assert guard.calls == [], f"未声明的出网出口被触碰：{guard.calls}"


@pytest.fixture
def prefix_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    """只在测试内替换前缀识别：夹具码按 FIXTURE_MARKETS，其余仍走产品原函数。"""
    monkeypatch.setattr(
        bars, "market_of",
        lambda code: FIXTURE_MARKETS[code] if code in FIXTURE_MARKETS else REAL_MARKET_OF(code),
    )


@pytest.fixture
def source(tmp_path: Path) -> SimpleNamespace:
    loader = Mock(return_value="SYNTHETIC-NOT-A-SECRET")
    args: dict[str, Any] = {
        "engine": object(), "lease": object(), "licence_id": uuid.UUID(int=1),
        "user_id": uuid.UUID(int=2), "clock": lambda: NOW,
        "stop": tmp_path / "STOP", "halt": tmp_path / "HALTED",
    }
    send = bars.MairuiDailyBarsSource(secret_loader=loader).bind(**args)
    return SimpleNamespace(send=send, loader=loader, args=args)


def row(day: dt.date = DAY, **changes: object) -> dict[str, object]:
    """麦蕊日线 9 字段（t,o,h,l,c,v,a,pc,sf）；v 单位为手，数值一律 Decimal（decimal=True 的出线形状）。"""
    base: dict[str, object] = {
        "t": day.isoformat(), "o": Decimal("10.00"), "h": Decimal("10.20"),
        "l": Decimal("9.90"), "c": Decimal("10.00"), "pc": Decimal("9.95"),
        "v": Decimal("1.23"), "a": Decimal("500.50"), "sf": 0,
    }
    return base | changes


def priced(close: str, **changes: object) -> dict[str, object]:
    """同一交易日、不同复权口径的固定价格行：以收盘价为准，其余四价围绕它。"""
    value = Decimal(close)
    return row(
        o=value, h=value + Decimal("0.20"), l=value - Decimal("0.10"), c=value,
        pc=value - Decimal("0.05"), **changes,
    )


# --------------------------------------------------------------------------- 守卫元用例
@pytest.mark.parametrize("exit_name", sorted(trip_probe_calls(MagicMock())))
def test_t003_guard_trips_on_every_exit(guard: EgressGuard, exit_name: str) -> None:
    """每个出网出口被触碰即被守卫拦下并记录。

    会让它失败的错误实现：守卫漏掉某个出口（例如只拦 connect、不拦 connect_ex / sendto /
    create_connection / DNS 解析 / requests / httpx / urllib），产品代码改走旁路时用例仍绿。
    """
    with pytest.raises(EgressTripped):
        trip_probe_calls(guard)[exit_name]()
    assert guard.acknowledge() == [exit_name.split("#")[0]]


def test_t003_guard_lets_only_declared_fake_through(guard: EgressGuard) -> None:
    """声明过的假 transport 放行并留痕；其余出口照拦。

    会让它失败的错误实现：守卫对 mairui_get 一刀切全拦（假 transport 正例跑不了），
    或声明假 transport 后顺带放开其余出口。
    """
    from app.ingest import egress

    fake = guard.allow_fake_mairui_get([row()])
    result = egress.mairui_get(path="/x")
    assert result.status == 200 and result.body == [row()]
    assert fake.call_count == 1 and guard.allowed_calls == [{"path": "/x"}]
    assert guard.calls == []
    with pytest.raises(EgressTripped):
        trip_probe_calls(guard)["socket.connect_ex"]()
    assert guard.acknowledge() == ["socket.connect_ex"]


def test_t003_guard_blocks_reserved_ports_even_on_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回环放行模式（给本地 PG 用例）下，55431 / 55432 / 8080 仍被拦。

    会让它失败的错误实现：守卫对回环地址一律放行，测试或产品代码误连团队共享测试库或本机服务也不报。
    """
    inner = EgressGuard(monkeypatch, allow_loopback=True)
    for port in (55431, 55432, 8080):
        with pytest.raises(EgressTripped):
            socket.create_connection(("127.0.0.1", port), timeout=1)
        with pytest.raises(EgressTripped), socket.socket() as sock:
            sock.connect(("127.0.0.1", port))
    assert inner.acknowledge() == ["socket.create_connection", "socket.connect"] * 3


# --------------------------------------------------------------------------- 沪深 T1–T6
def test_t003_main_daily_route_is_none_only(
    source: SimpleNamespace, guard: EgressGuard, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1：主线日线路径只产出 /d/n/，没有复权参数；999 号段在真实路由层被拒。

    会让它失败的错误实现：①有人把主线路径悄悄改成 /d/f/（或 /d/fr/）；
    ②主线 history_path 增加复权参数；③不查前缀识别、放行 999 号段；④市场与代码错配仍放行。
    """
    for code in SH_SZ_CODES:  # 不替换前缀识别：整条路由拒绝，secret 不加载、零出线
        with pytest.raises(DailyHaltError, match="daily_bars_code_invalid"):
            bars.history_path(code)
        with pytest.raises(DailyHaltError, match="daily_bars_code_invalid"):
            source.send(code, DAY, DAY)
    source.loader.assert_not_called()
    assert guard.allowed_calls == []

    monkeypatch.setattr(
        bars, "market_of",
        lambda code: FIXTURE_MARKETS[code] if code in FIXTURE_MARKETS else REAL_MARKET_OF(code),
    )
    for code in SH_SZ_CODES:
        path = bars.history_path(code)
        assert path == f"/hsstock/history/{code}/d/n/"
        assert not path.endswith(("/d/f/", "/d/fr/"))
    with pytest.raises(DailyHaltError, match="daily_bars_code_invalid"):
        bars.history_path("999991.SZ")  # 夹具市场是 SH，错配必须拒
    with pytest.raises(TypeError):
        bars.history_path(SH1, "f")  # type: ignore[call-arg]  # 主线路径函数没有复权参数

    fake = guard.allow_fake_mairui_get([row()])
    for code in SH_SZ_CODES:  # 沪深各码的实际发送路径都只能是 /d/n/
        status, result = source.send(code, DAY, DAY)
        assert status == 200 and [bar.adj_type for bar in result.bars] == ["none"]
    assert fake.call_count == len(SH_SZ_CODES)
    assert [c["path"] for c in guard.allowed_calls] == [
        f"/hsstock/history/{code}/d/n/" for code in SH_SZ_CODES
    ]
    assert {c["query"] for c in guard.allowed_calls} == {"?st=20261112&et=20261112"}
    assert all(c["decimal"] is True for c in guard.allowed_calls)


def test_t003_main_parser_labels_n_f_fr_all_none() -> None:
    """T2：n / f / fr 三份同日固定 JSON 经主线解析器，adj_type 恒为 "none"。

    这是在钉住「主线解析器区分不了 f / fr / n」这一事实：f 基准数据若要入库，必须另带口径标记
    （落点由 G2-1 后裁，未验证），不得借主线 parse_history → upsert 路径写成 none。
    会让它失败的错误实现：解析器悄悄按响应内容把 f 价格标成 qfq（或把 qfq 标成 none 以外的值）
    而不改路径与入库门，或把 f 价格当 n 价格直接写 market.daily_bars（主键含 adj_type）。
    """
    bodies = {"n": [priced("10.00")], "f": [priced("9.50")], "fr": [priced("9.80")]}
    parsed = {k: bars.parse_history(SH1, DAY, DAY, body) for k, body in bodies.items()}
    assert {k: [b.adj_type for b in r.bars] for k, r in parsed.items()} == {
        "n": ["none"], "f": ["none"], "fr": ["none"],
    }
    closes = {k: r.bars[0].close for k, r in parsed.items()}
    assert closes == {"n": Decimal("10.00"), "f": Decimal("9.50"), "fr": Decimal("9.80")}
    assert all(r.gaps == () for r in parsed.values())


def _load_probe(monkeypatch: pytest.MonkeyPatch) -> tuple[types.ModuleType, list[Any]]:
    """用假 common 加载探针 p02_kline：call 只记录路径，不连网（探针本身依赖真实 common）。"""
    calls: list[Any] = []
    fake = types.ModuleType("common")
    fake.call = lambda name, path, **kw: calls.append((name, path, kw)) or SimpleNamespace(  # type: ignore[attr-defined]
        name=name, path=path, data=[],
    )
    fake.summarize = lambda r: {"name": r.name, "path": r.path}  # type: ignore[attr-defined]
    fake.rows = lambda _data: []  # type: ignore[attr-defined]
    fake.save_sample = lambda *a, **k: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "common", fake)
    spec = importlib.util.spec_from_file_location(
        "p02_kline_t003", ROOT / "src/backend/probes/p02_kline.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, calls


def test_t003_f_fr_kept_distinct(monkeypatch: pytest.MonkeyPatch) -> None:
    """T3：探针里 f 与 fr 是两个独立复权参数；同日 f / fr 数据各自解析、互不覆盖，混在一起须拒绝。

    会让它失败的错误实现：①探针把 fr 当 f（参数列表重复 f、或 fr 路径拼成 f）；
    ②解析层按日期去重只留其一（f / fr 同日混入一份响应时静默丢掉其中一条）；
    ③解析结果被缓存，后解析的 fr 拿到先解析的 f 的价格。
    """
    module, calls = _load_probe(monkeypatch)
    res: list[dict[str, Any]] = []
    module.main(res)
    recent = {e["fq"]: e["path"] for e in res if "fq" in e}
    assert set(recent) == {"n", "f", "b", "fr", "br"}
    for fq, path in recent.items():
        assert path.endswith(f"/d/{fq}/{{licence}}"), (fq, path)
    assert len(set(recent.values())) == 5  # f 与 fr 不是同一条路径
    assert len(calls) == len({c[0] for c in calls})  # 探针调用名不重复，f 不会被 fr 覆盖

    f_first = bars.parse_history(SH1, DAY, DAY, [priced("9.50")]).bars
    fr_second = bars.parse_history(SH1, DAY, DAY, [priced("9.80")]).bars
    f_again = bars.parse_history(SH1, DAY, DAY, [priced("9.50")]).bars
    assert (f_first[0].close, fr_second[0].close, f_again[0].close) == (
        Decimal("9.50"), Decimal("9.80"), Decimal("9.50"),
    )
    with pytest.raises(DailyHaltError, match="daily_bars_payload_invalid"):
        bars.parse_history(SH1, DAY, DAY, [priced("9.50"), priced("9.80")])


@pytest.mark.parametrize("identity_key", ["code", "dm", "symbol", "secu_code", "security"])
def test_t003_f_fields_and_identity(identity_key: str) -> None:
    """T4：f 响应的字段与身份核对：错码行拒绝；重复日拒绝；未知 sf 出 no_source 缺口；停牌行不带价。

    会让它失败的错误实现：①字段错位 / 跨码入选（身份字段不等于请求码仍入选）；
    ②重复日静默去重；③未知停牌标志（2、"2"、None、True、空串）当正常成交；
    ④sf=1 停牌行被当成交行（is_suspended 为 False）或把空价补成 0；⑤开 / 收等字段互换。
    """
    for matching in (SH1, SH1[:6], SH1.replace(".", "")):
        ok = bars.parse_history(SH1, DAY, DAY, [priced("9.50", **{identity_key: matching})])
        assert len(ok.bars) == 1 and ok.gaps == ()
    with pytest.raises(DailyHaltError, match="daily_bars_payload_invalid"):
        bars.parse_history(SH1, DAY, DAY, [priced("9.50", **{identity_key: SZ2})])
    with pytest.raises(DailyHaltError, match="daily_bars_payload_invalid"):
        bars.parse_history(SH1, DAY, DAY, [priced("9.50"), priced("9.50")])

    for unknown in (2, "2", None, True, ""):
        result = bars.parse_history(SH1, DAY, DAY, [priced("9.50", sf=unknown)])
        assert result.bars == ()
        assert result.gaps == (BarGap(SH1, DAY, "no_source", SF_UNKNOWN),)

    (mapped,) = bars.parse_history(SH1, DAY, DAY, [row(
        o=Decimal("9.45"), h=Decimal("9.70"), l=Decimal("9.40"), c=Decimal("9.60"),
        pc=Decimal("9.44"), v=Decimal("2.5"), a=Decimal("7.25"),
    )]).bars
    assert mapped == DailyBar(
        SH1, DAY, "none", Decimal("9.45"), Decimal("9.70"), Decimal("9.40"), Decimal("9.60"),
        Decimal("9.44"), Decimal(250), Decimal("7.25"), False,
    )  # 开 / 高 / 低 / 收 / 前收 / 量 / 额互不相同，字段错位或互换即红

    for flag in (1, "1"):
        halted = bars.parse_history(
            SH1, DAY, DAY,
            [row(sf=flag, o="", h="", l="", c="", v="", a="", pc=Decimal("9.45"))],
        )
        (bar,) = halted.bars
        assert bar.is_suspended is True
        assert (bar.open, bar.high, bar.low, bar.close, bar.volume, bar.amount) == (None,) * 6
        assert bar.pre_close == Decimal("9.45")
    (traded,) = bars.parse_history(SH1, DAY, DAY, [priced("9.50", sf="0")]).bars
    assert traded.is_suspended is False and traded.close == Decimal("9.50")


def _evidence(endpoint: str, *, sha: str) -> dict[str, object]:
    return {
        "source": "mairui", "endpoint": endpoint, "field": "a", "unit": "CNY",
        "multiplier": 1, "markets": ["SH", "SZ"],
        "received_from": "2026-11-01T00:00:00+00:00", "verified_at": "2026-11-02T00:00:00+00:00",
        "evidence_sha256": "e" * 64, "parser_sha256": sha,
    }


def test_t003_f_units_no_borrowed_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T5：v 按手读入、精确 ×100 成股；a 原值保存；f 的 a 不借用 /d/n 的单位证明（单位未验证）。

    会让它失败的错误实现：①float 解析或截断（0.29 手变 28 股）；②二次 ×100（12300 股）；
    ③非整数股（1.234 手）被取整放行；④把 /d/n 的 a=CNY 单位证明套到 f / fr 端点；
    ⑤没有证据文件也返回「已核」单位范围；⑥没有 /d/n 原生接收回执也给出证明。f 的 v / a 真实单位：未验证，待 G2-1。
    """
    (bar,) = bars.parse_history(SH1, DAY, DAY, [priced("9.50")]).bars
    assert bar.volume == Decimal(123) and str(bar.volume) == "123"
    assert bar.amount == Decimal("500.50") and str(bar.amount) == "500.50"
    for lots, shares in (("0.29", 29), ("1.07", 107), ("2.5", 250)):  # float 重算会少一股
        (exact,) = bars.parse_history(SH1, DAY, DAY, [priced("9.50", v=Decimal(lots))]).bars
        assert exact.volume == Decimal(shares)
    for bad in (Decimal("1.234"), Decimal("-1"), 1.23):
        with pytest.raises(DailyHaltError, match="daily_bars_payload_invalid"):
            bars.parse_history(SH1, DAY, DAY, [priced("9.50", v=bad)])

    sha = amount_unit.parser_sha256()
    assert sha is not None
    evidence = tmp_path / "daily-amount-unit.json"
    monkeypatch.setenv("DAILY_AMOUNT_UNIT_EVIDENCE", str(evidence))
    as_of = dt.datetime(2026, 11, 12, tzinfo=dt.UTC)
    assert amount_unit.load_amount_unit(as_of) is None  # 无证据文件：单位未验证
    evidence.write_text(json.dumps(_evidence("/hsstock/history/{code}/d/n", sha=sha)))
    unit = amount_unit.load_amount_unit(as_of)
    assert unit is not None and unit.basis()["unit_endpoint"] == "/hsstock/history/{code}/d/n"
    for adjust in ("f", "fr", "b"):  # 同一份证据改标到别的复权端点：不得被接受
        evidence.write_text(json.dumps(_evidence(f"/hsstock/history/{{code}}/d/{adjust}", sha=sha)))
        assert amount_unit.load_amount_unit(as_of) is None, adjust
    conn = Mock()
    proof = amount_unit.proved_amount_unit(
        conn, None, uuid.UUID(int=2), uuid.UUID(int=1), SH1, DAY, NOW, as_of=NOW,
    )
    assert proof is None
    conn.scalar.assert_not_called()  # 无证据范围：不查库，更不会借出证明
    evidence.write_text(json.dumps(_evidence("/hsstock/history/{code}/d/n", sha=sha)))
    scope = amount_unit.load_amount_unit(as_of)
    assert scope is not None
    args = (uuid.UUID(int=2), uuid.UUID(int=1), SH1, DAY, as_of + dt.timedelta(days=1))
    conn.scalar.return_value = None  # 没有匹配的 /d/n 原生接收回执（例如只有 f 响应）：无证明
    assert amount_unit.proved_amount_unit(conn, scope, *args, as_of=as_of) is None
    conn.scalar.return_value = as_of
    granted = amount_unit.proved_amount_unit(conn, scope, *args, as_of=as_of)
    assert granted is not None and granted.completed_at == as_of  # 对照：回执命中才给证明


def _qfq_reader_engine(code: str) -> MagicMock:
    conn = MagicMock()
    conn.execute.side_effect = [
        SimpleNamespace(scalar_one_or_none=lambda: None),
        SimpleNamespace(first=lambda: SimpleNamespace(code=code, name="合成名")),
        SimpleNamespace(scalar_one_or_none=lambda: None),
    ]
    engine = MagicMock()
    engine.connect.return_value.__enter__.return_value = conn
    return engine


def _anchored(response: dict[str, Any], meta: dict[str, str] | None) -> dict[str, Any]:
    """测试内契约模型（api-contract.md §bars：adjust_as_of 来自显式基准证据；无产品对应，未验证）。"""
    return response | {"adjust_as_of": None if meta is None else meta["anchor"]}


def _cache_key(response: dict[str, Any]) -> tuple[str, str, str | None]:
    return (response["security_code"], response["adjust"], response["adjust_as_of"])


def _single_anchor(pages: list[dict[str, Any]]) -> None:
    assert len({page["adjust_as_of"] for page in pages}) == 1, "跨基准日拼页"


@pytest.mark.parametrize("freq", ["d", "w"])
def test_t003_adjust_as_of_null_without_evidence(freq: str) -> None:
    """T6：没有基准日证据时 adjust_as_of 必须为 null，不得用末根 t、请求日、接收日猜。

    产品部分（真实 OwnedDailyBarsReader 的 qfq 读口，日 / 周）：items 空、adjust_as_of 为 null、
    bars/no_source 缺口。测试内契约模型部分（无产品对应，未验证）：有测试专用元数据时等于锚日 D；
    改锚日后缓存键变化；跨锚拼页被拒。
    会让它失败的错误实现：①读口用末根 t / 请求日 / 接收日填 adjust_as_of；②读口把 f 价格或 none
    价格回落成 qfq 冒充；③缓存键不含 adjust_as_of（改锚日不丢缓存）；④允许跨锚拼页。
    """
    last_t, request_day = DAY.isoformat(), dt.date(2026, 11, 13).isoformat()
    bars.parse_history(SH1, DAY, DAY, [priced("9.50")])  # 无任何基准日元数据的 f 响应
    query = BarsQuery.parse(QueryParams(f"freq={freq}&adjust=qfq"))
    content = OwnedDailyBarsReader(_qfq_reader_engine(SH1), market_rules=None).read(
        uuid.UUID(int=2), SH1, query,
    )
    expected = empty_bars(SH1, "合成名", query)
    if freq == "d":
        expected["gaps"] = [
            {"key": "bars", "reason": "no_source", "message": "前复权不可用：adjust_licence_unbound"}
        ]
    assert content == expected
    assert content["adjust"] == "qfq" and content["items"] == [] and content["pre_close"] is None
    assert content["adjust_as_of"] is None
    assert content["adjust_as_of"] not in {last_t, request_day, NOW.date().isoformat()}
    assert content["data_status"] == "unavailable"
    assert [(g["key"], g["reason"]) for g in content["gaps"]] == [("bars", "no_source")]

    day_d, day_e = "2026-11-11", "2026-11-12"
    assert _anchored(content, None)["adjust_as_of"] is None
    first, second = _anchored(content, {"anchor": day_d}), _anchored(content, {"anchor": day_e})
    assert first["adjust_as_of"] == day_d
    assert _cache_key(first) != _cache_key(second) and _cache_key(first)[2] == day_d
    _single_anchor([first, dict(first)])
    with pytest.raises(AssertionError, match="跨基准日拼页"):
        _single_anchor([first, second])


# --------------------------------------------------------------------------- 北交所 B1
def test_t003_bj_f_not_requested(source: SimpleNamespace, guard: EgressGuard) -> None:
    """B1：沪深适配器对 .BJ 返回 (200, None) 且零出线；BJ 复权白名单常量不含 f / fr。

    920 码前缀识别不放宽、不替换：999995.BJ 在 BJ 专路也被拒（「不替换即拒」）；
    因夹具码在 920 号段外，复权白名单用断言常量 BJ_ADJUSTMENTS 的写法。
    会让它失败的错误实现：①.BJ 误走沪深路径或发出请求（mairui_get / socket 任一出口被触碰）；
    ②BJ_ADJUSTMENTS 被加进 f / fr；③沪深路由 history_path 放行 .BJ；
    ④放宽 920 前缀（999995.BJ 被接受）。
    """
    assert source.send(BJ5, DAY, DAY) == (200, None)
    source.loader.assert_not_called()
    assert guard.calls == [] and guard.allowed_calls == []
    assert bars.BJ_ADJUSTMENTS == ("n", "b")
    assert "f" not in bars.BJ_ADJUSTMENTS and "fr" not in bars.BJ_ADJUSTMENTS
    for adjust in ("n", "b", "f", "fr"):
        with pytest.raises(DailyHaltError, match="bj_code_invalid"):
            bars.bj_history_path(BJ5, adjust)  # type: ignore[arg-type]
    with pytest.raises(DailyHaltError, match="daily_bars_code_invalid"):
        bars.history_path(BJ5)
