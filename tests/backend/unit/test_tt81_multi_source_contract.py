"""T-T81 多源导入红测；依据派单附带的 T-T81-contract.md 定稿。

只用合成字节、行情和权息事件，不读取实际行情、环境文件或凭据。
§4、§5 C1/C2 优先：日线麦蕊可替换通达信，离线分钟按日期分段。
不把三种来源拼成契约没有规定的全局优先级队列。

未验证：契约只给出 tb140_history_load 脚本名，未给包路径或 validate_bar 签名；
probes.tb140_history_load.validate_bar(row, code, st=..., et=...) 及字典返回值
参照本地 T-B140i 工作树的只读源码；不从其他工作树加载被测代码。
未验证：app.ingest.gbbq、app.ingest.minute_catalog 的包路径与公开函数签名
未在契约指定；ref_price、CatalogEntry、effective_range、check_overlap、
hf_entries_from_manifest 参照本地 origin/be/T-B143 的只读源码线索。
未验证：契约 §2.5 只规定算法，尚未指定生产入口；compute_adjust_factors
名称、参数、返回结构对齐 #141 的 4f11f81，不以测试实现替代生产入口。
未验证：parse_*、scan、run_import 的参数和 ParseResult 返回结构沿用 main；
run_import 在契约中没有给出函数名。写库入口沿用源契 §1 的 upsert_daily_bars。
"""

from __future__ import annotations

import builtins
import datetime as dt
import importlib
import inspect
import io
import json
import os
import socket
import struct
import sys
from collections import Counter
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

pytestmark = pytest.mark.unit

DAY = dt.date(2026, 8, 7)
CODE = "600999.SH"
SHANGHAI = ZoneInfo("Asia/Shanghai")
TDX = "app.ingest.tdx_local"
GBBQ = "app.ingest.gbbq"
CATALOG = "app.ingest.minute_catalog"
# 以下只是 §2.3 的输入标签和期望标签，不执行任何标签修复。
MINUTES = tuple(range(571, 691)) + tuple(range(781, 901))


@pytest.fixture(autouse=True)
def offline_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """在用例内导入生产模块之前禁止出网及读取环境文件、凭据。"""
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[3] / "src/backend")
    )
    monkeypatch.setattr(sys, "dont_write_bytecode", True)

    def no_network(*_args, **_kwargs):
        pytest.fail("T-T81：仅允许合成夹具，禁止网络访问或麦蕊调用")

    for name in ("getaddrinfo", "create_connection"):
        monkeypatch.setattr(socket, name, no_network)
    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, no_network)

    def guard_open(original):
        def guarded(file, *args, **kwargs):
            if isinstance(file, (str, bytes, os.PathLike)):
                path = Path(os.fsdecode(file))
                if (
                    path.name == ".env"
                    or path.name.startswith(".env.")
                    or path.suffix in {".pem", ".key"}
                    or any(part in {".aws", ".ssh", "secrets"} for part in path.parts)
                ):
                    pytest.fail("T-T81：禁止访问 .env 或密钥文件")
            return original(file, *args, **kwargs)

        return guarded

    monkeypatch.setattr(builtins, "open", guard_open(builtins.open))
    monkeypatch.setattr(io, "open", guard_open(io.open))
    monkeypatch.setattr(os, "open", guard_open(os.open))


def entry(module: str, name: str, section: str):
    """由用例调用，缺入口逐例报红，不在收集阶段导入生产代码。"""
    try:
        loaded = importlib.import_module(module)
    except ImportError as exc:
        pytest.fail(
            f"契约 {section}：生产入口 {module}.{name} 无法导入：{exc}", pytrace=False
        )
    function = getattr(loaded, name, None)
    assert callable(function), f"契约 {section}：缺少生产入口 {module}.{name}"
    return function


def day_bytes() -> bytes:
    """合成 §7 指定的日线样例：价 12.34 元、量 700 股、额 8638 元。"""
    return struct.pack("<IIIIIfII", 20260807, 1234, 1234, 1234, 1234, 8638.0, 700, 0)


def lc_bytes(minutes=MINUTES, *, price: float = 10.0) -> bytes:
    """按 §2.2 的磁盘格式构造假字节，不借用生产编码或舍入函数。"""
    packed_day = (2026 - 2004) * 2048 + 807
    return b"".join(
        struct.pack(
            "<HHfffffII",
            packed_day,
            minute,
            price,
            price,
            price,
            price,
            price * 700,
            700,
            0,
        )
        for minute in minutes
    )


def test_day_volume_is_shares() -> None:
    parse = entry(TDX, "parse_day_bytes", "§2.4、§3.1、§7")
    result = parse(CODE, day_bytes())
    assert not result.rejected, "契约 §3.1：合法合成日线不得拒绝"
    assert len(result.bars) == 1, "契约 §7：应解析一条日线"
    bar = result.bars[0]
    assert bar.volume == Decimal(700), "契约 §2.4、§3.1：.day 量本来是股，不乘 100"
    assert bar.close == Decimal("12.34"), "契约 §2.4：.day 价格除以 100"


@pytest.mark.parametrize("kind", ["lc1", "lc5"])
def test_lc_volume_is_shares(kind: str) -> None:
    parse = entry(TDX, "parse_lc_bytes", "§2.4、§3.2")
    result = parse(CODE, lc_bytes((575,)), kind)
    assert not result.rejected, "契约 §3.2：合法合成分钟记录不得拒绝"
    assert len(result.bars) == 1, "契约 §3.2：不得丢失合法分钟记录"
    assert result.bars[0].volume == Decimal(700), (
        "契约 §2.4：通达信分钟量为股，不乘 100"
    )


@pytest.mark.parametrize("hands,shares", [("7.5", "750"), ("0.01", "1")])
def test_mairui_daily_hands_to_shares(hands: str, shares: str) -> None:
    # 评审 ② 前两例：此入口归 #142；缺模块时跳过，股数断言保持不变。
    module = pytest.importorskip("probes.tb140_history_load", reason="随 #142 合入生效")
    validate = module.validate_bar
    # 未验证：模块路径、参数顺序和返回结构来自 T-B140i 源码，契约未定义。
    row = {
        "t": "2026-08-07",
        "o": "10",
        "h": "10",
        "l": "10",
        "c": "10",
        "pc": "10",
        "v": hands,
        "a": str(Decimal(shares) * 10),
        "sf": 0,
    }
    bar = validate(row, CODE, st=DAY, et=DAY)
    assert bar is not None, "契约 §3.1：窗口内合法麦蕊日线不得丢弃"
    assert bar["volume"] == Decimal(shares), (
        "契约 §2.4、§3.1：麦蕊日线手数必须乘 100 为股"
    )


def test_lc1_day_has_240_end_labels() -> None:
    parse = entry(TDX, "parse_lc_bytes", "§2.2、§2.3")
    result = parse(CODE, lc_bytes(), "lc1")
    expected = [
        dt.datetime(2026, 8, 7, tzinfo=SHANGHAI) + dt.timedelta(minutes=m)
        for m in MINUTES
    ]
    assert not result.rejected, "契约 §2.3：标准完整交易日不得拒绝"
    assert len(result.bars) == 240, "契约 §2.3：完整交易日应有 240 根"
    assert [bar.ts for bar in result.bars] == expected, (
        "契约 §2.2、§2.3：北京时间结束标签须为 09:31–11:30、13:01–15:00"
    )


def test_lc1_relabels_complete_1300_day() -> None:
    parse = entry(TDX, "parse_lc_bytes", "§2.3、§5 C11、§7")
    minutes = tuple(m for m in MINUTES if m != 690) + (780,)
    result = parse(CODE, lc_bytes(minutes), "lc1")
    assert not result.rejected, "契约 §2.3：239 个标准标签加 13:00 可修复"
    assert len(result.bars) == 240, "契约 §2.3：修复不能增删完整交易日记录"
    assert {bar.ts.strftime("%H:%M") for bar in result.bars} == {
        f"{m // 60:02d}:{m % 60:02d}" for m in MINUTES
    }, "契约 §2.3、§5 C11：只将异常 13:00 改记为缺失的 11:30"


def test_lc1_drops_unconfirmed_1300() -> None:
    parse = entry(TDX, "parse_lc_bytes", "§2.3、§5 C11")
    result = parse(CODE, lc_bytes((571, 780)), "lc1")
    assert [bar.ts.strftime("%H:%M") for bar in result.bars] == ["09:31"], (
        "契约 §2.3：不足 240 根时丢弃未经确认的 13:00，不能伪造 11:30"
    )


@pytest.mark.parametrize(
    "minutes", [(690, 780), (571, 571), (570,), (720,), (901,), (1440,)]
)
def test_lc1_refuses_invalid_file_labels(minutes: tuple[int, ...]) -> None:
    parse = entry(TDX, "parse_lc_bytes", "§2.3、§3.2")
    result = parse(CODE, lc_bytes(minutes), "lc1")
    assert not result.bars and result.rejected, (
        "契约 §2.3、§3.2：11:30/13:00 并存、重复、非法标签或分钟数 ≥1440 应拒绝文件"
    )


@pytest.mark.parametrize(
    "raw_date,minute,reason",
    [
        (0, 571, "invalid_date"),
        ((2026 - 2004) * 2048 + 807, 0, "invalid_minute"),
        ((2026 - 2004) * 2048 + 807, 1441, "invalid_minute"),
        ((2026 - 2004) * 2048 + 807, 1440, "invalid_minute"),
    ],
)
def test_minute_rejects_whole_file(raw_date: int, minute: int, reason: str) -> None:
    # 评审 ② 后三例及 1440 边界；从旧记录级参数表迁移，按契约 §3.2 整文件拒绝。
    parse = entry(TDX, "parse_lc_bytes", "§3.2；评审 ②")
    invalid = struct.pack(
        "<HHfffffII", raw_date, minute, 10.0, 10.0, 10.0, 10.0, 7000.0, 700, 0
    )
    # 两侧都有合法记录，既检查清空已解析行，也检查不保留后续行。
    result = parse(CODE, lc_bytes((571,)) + invalid + lc_bytes((572,)), "lc1")
    assert result.file_rejected, "契约 §3.2；评审 ②：日期或分钟非法须标记整文件拒绝"
    assert result.bars == [], "契约 §3.2；评审 ②：整文件拒绝不能留下任何合法行"
    assert result.rejected == Counter({reason: 1}), (
        "契约 §3.2；评审 ②：拒绝原因及次数须准确"
    )


@pytest.mark.parametrize("kind", ["lc1", "lc5"])
def test_minute_price_uses_decimal_half_up(kind: str) -> None:
    parse = entry(TDX, "parse_lc_bytes", "§2.4、§3.2、§5 C6、§7")
    # 10.125 可用 float32 精确表示，排除二进制近似引入的伪边界。
    with localcontext() as context:
        context.rounding = ROUND_HALF_EVEN
        result = parse(CODE, lc_bytes((575,), price=10.125), kind)
    assert len(result.bars) == 1, "契约 §3.2：合法半分价格记录不得丢失"
    bar = result.bars[0]
    for field in ("open", "high", "low", "close"):
        actual = getattr(bar, field)
        assert isinstance(actual, Decimal), f"契约 §2.4、§5 C6：{field} 用 Decimal 舍入"
        assert actual == Decimal("10.13"), (
            f"契约 §2.4、§5 C6：{field} 的 10.125 应为 10.13，银行家舍入会错误地得 10.12"
        )


@pytest.mark.parametrize(
    "kind,folder,suffix",
    [
        ("lc1", "minline", ".lc1"),
        ("lc5", "fzline", ".lc5"),
    ],
)
def test_bj_minutes_are_not_scanned(
    tmp_path: Path, kind: str, folder: str, suffix: str
) -> None:
    scan = entry(TDX, "scan", "§2.1、§3.2、§5 C7、§7")
    names = {"sh600999": CODE, "sz000999": "000999.SZ", "bj920999": "920999.BJ"}
    for filename in names:
        directory = tmp_path / filename[:2] / folder
        directory.mkdir(parents=True)
        (directory / (filename + suffix)).write_bytes(lc_bytes((575,)))
    result = scan(
        tmp_path,
        kind,
        normalize=lambda name: names[name.lower()],
        security_of=lambda _code: ("stock", "listed"),
        scope_codes=None,
    )
    assert {item.code for item in result.files} == {CODE, "000999.SZ"}, (
        "契约 §3.2、§5 C7：默认只扫描沪深分钟文件，.BJ 不导入，无需手工 exclude"
    )


def test_hf_bj_minutes_are_not_registered() -> None:
    register = entry(CATALOG, "hf_entries_from_manifest", "§3.2、§5 C7")
    # 未验证：清单输入的字段拼写沿用 origin/be/T-B143，契约未定义清单函数签名。
    base = {
        "rows": "240",
        "first_ts": "2026-08-06T09:31:00+08:00",
        "last_ts": "2026-08-06T15:00:00+08:00",
        "sha256": "a" * 64,
    }
    rows = [
        dict(base, exchange="SH", symbol="600999", is_bj="false"),
        dict(base, exchange="BJ", symbol="920999", is_bj="true"),
        dict(base, exchange="BJ", symbol="830999", is_bj="false"),
    ]
    entries, _counts = register(rows, generator="合成夹具")
    assert [item.code for item in entries] == [CODE], (
        "契约 §3.2、§5 C7：HF 的 is_bj=true 或 exchange=BJ 均不得登记"
    )


def test_existing_mairui_is_append_only(tmp_path: Path) -> None:
    run = entry(TDX, "run_import", "§4、§7")
    existing_type = entry(TDX, "ExistingBar", "§4")
    root, audit = tmp_path / "合成行情", tmp_path / "合成对账"
    audit.mkdir()
    for market in ("sh", "sz", "bj"):
        (root / market / "lday").mkdir(parents=True)
    (root / "sh/lday/sh600999.day").write_bytes(day_bytes())
    existing = existing_type(
        "mairui", *(Decimal("12.00"),) * 4, Decimal(700), Decimal(8400)
    )
    writer = Mock(return_value=1)
    # 未验证：这些注入参数取自 main 的 run_import，不是契约新增的 API 要求。
    options = dict(
        root=root,
        audit_dir=audit,
        kind="day",
        start=None,
        until_for=lambda _code: DAY,
        normalize=lambda _name: CODE,
        security_of=lambda _code: ("stock", "listed"),
        scope_codes=None,
        existing_for=lambda _code, _bars: {DAY: existing},
        writer=writer,
        now=dt.datetime(2026, 8, 8, tzinfo=dt.UTC),
        compare_amount=True,
    )
    first = run(**options, run_id="首次")
    second = run(**options, run_id="复跑")
    assert writer.call_count == 0, "契约 §4：任何通达信冲突行均不得送入写入器"
    assert first.inserted == second.inserted == 0, (
        "契约 §4、§7：已有麦蕊键不可追加或覆盖"
    )
    records = [
        json.loads(line)
        for line in (audit / first.reconcile_name).read_text().splitlines()
    ]
    assert any(
        row.get("kind") == "mismatch" and row.get("existing_source") == "mairui"
        for row in records
    ), "契约 §4：通达信冲突必须留下对账差异"


@pytest.fixture
def mairui_tdx_collision():
    """未验证：#141 的日线类型与 SQLAlchemy 响应接缝；只回放同键数据库响应。"""
    module = "app.marketdata.daily_bars"
    upsert = entry(module, "upsert_daily_bars", "§4、§5 C1、§7")
    make_bar = entry(module, "DailyBar", "§3.1、§4")
    make_result = entry(module, "DailyBarsResult", "§4")
    incoming = make_bar(
        CODE,
        DAY,
        "none",
        *(Decimal("12.01"),) * 4,
        None,
        Decimal(700),
        Decimal(8407),
        False,
    )
    existing = dict(vars(incoming), source="tdx_local", close=Decimal("12.00"))
    # 仅回放数据库响应，不解释 SQL，不在替身内实现冲突合并或来源优先级。
    insert_response = Mock()
    insert_response.all.return_value = []
    select_response = Mock()
    select_response.mappings.return_value = [existing]
    update_response = Mock()
    update_response.mappings.return_value = [{"code": CODE}]
    connection = Mock()
    connection.execute.side_effect = [insert_response, select_response, update_response]
    return upsert, connection, make_result(bars=(incoming,))


def test_mairui_late_arrival_requires_replacement(mairui_tdx_collision) -> None:
    upsert, connection, result = mairui_tdx_collision
    records = []
    stats = upsert(
        connection,
        result,
        source="mairui",
        licence_id=None,
        fetched_at=dt.datetime(2026, 8, 8, tzinfo=dt.UTC),
        reconcile_sink=records.append,
    )
    assert getattr(stats, "replaced", None) == 1, (
        "契约 §4、§5 C1：麦蕊后到应替换 tdx_local；UpsertStats.replaced 应计 1"
    )
    assert stats.conflicts == 0, "契约 §4：合法替换不计 conflict"
    assert any(
        row.get("kind") == "replaced_tdx_local"
        and row.get("code") == CODE
        and row.get("trade_date") == DAY.isoformat()
        and row.get("field") == "close"
        and row.get("existing_source") == "tdx_local"
        and row.get("incoming_source") == "mairui"
        and Decimal(row["existing_value"]) == Decimal("12.00")
        and Decimal(row["incoming_value"]) == Decimal("12.01")
        for row in records
    ), "契约 §4 第 1 步、§7；评审 ① B1：替换必须先留下旧值、新值及来源的对账行"


def test_mairui_without_reconcile_sink_does_not_update(mairui_tdx_collision) -> None:
    upsert, connection, result = mairui_tdx_collision
    # 评审 ① B1：故意不传 sink，覆盖生产入口实际采用的默认路径。
    stats = upsert(
        connection,
        result,
        source="mairui",
        licence_id=None,
        fetched_at=dt.datetime(2026, 8, 8, tzinfo=dt.UTC),
    )
    assert all(
        "UPDATE" not in str(call.args[0]).upper()
        for call in connection.execute.call_args_list
    ), "契约 §4 第 1 步；评审 ① B1：未配置对账落盘不得 UPDATE（含冲突更新）"
    assert stats.inserted == 0 and stats.conflicts == 1, (
        "评审 ① B1：未配 sink 时保留 DO NOTHING / conflict；差异同键计 1 次冲突"
    )
    assert getattr(stats, "replaced", 0) == 0, "评审 ① B1：未配 sink 不得计为替换"
    parameter = inspect.signature(upsert).parameters.get("reconcile_sink")
    assert parameter is not None and parameter.default is None, (
        "评审 ① B1：reconcile_sink 参数默认必须为 None"
    )


def test_mairui_reconcile_sink_failure_does_not_update(mairui_tdx_collision) -> None:
    upsert, connection, result = mairui_tdx_collision
    failure = OSError("合成对账落盘失败")
    sink = Mock(side_effect=failure)
    # 契约 §4 第 1 步、§7；评审 ① B1：落盘失败必须向事务边界抛出，且不能先 UPDATE。
    with pytest.raises(OSError, match="合成对账落盘失败") as caught:
        upsert(
            connection,
            result,
            source="mairui",
            licence_id=None,
            fetched_at=dt.datetime(2026, 8, 8, tzinfo=dt.UTC),
            reconcile_sink=sink,
        )
    assert caught.value is failure, "评审 ① B1：sink 的异常须原样向上抛"
    assert sink.call_count == 1, "契约 §4 第 1 步：首笔落盘失败即终止替换"
    assert all(
        "UPDATE" not in str(call.args[0]).upper()
        for call in connection.execute.call_args_list
    ), "契约 §4 第 1 步；评审 ① B1：sink 异常前后均不得执行 UPDATE"


def test_minute_sources_use_disjoint_date_segments() -> None:
    make_entry = entry(CATALOG, "CatalogEntry", "§3.3、§4、§5 C2")
    effective = entry(CATALOG, "effective_range", "§3.3、§4")
    overlap = entry(CATALOG, "check_overlap", "§3.3、§4")
    # 未验证：目录函数名与构造签名取自 origin/be/T-B143；目录列与规则见 §3.3。
    common = dict(
        code=CODE,
        kind="1m",
        date_from=dt.date(2026, 8, 6),
        date_to=DAY,
        sha256="a" * 64,
        row_count=480,
        generator="合成夹具",
    )
    hf = make_entry(
        **common, source="hf_1min", splice_segment="hf_1m", rel_path="hf/a.parquet"
    )
    tdx = make_entry(
        **common,
        source="tdx_local",
        splice_segment="vipdoc_1m",
        rel_path="tdx/a.parquet",
    )
    assert effective(hf) == (dt.date(2026, 8, 6), dt.date(2026, 8, 6)), (
        "契约 §3.2、§3.3、§4：HF 有效区间截止 2026-08-06"
    )
    assert effective(tdx) == (DAY, DAY), "契约 §3.3、§4：08-07 同日只取 tdx_local"
    overlap([hf], tdx)
    duplicate = make_entry(
        **common,
        source="tdx_local",
        splice_segment="vipdoc_1m",
        rel_path="tdx/重复.parquet",
    )
    with pytest.raises(ValueError, match="重叠"):
        overlap([hf, tdx], duplicate)


def test_gbbq_reference_price() -> None:
    reference = entry(GBBQ, "ref_price", "§2.5、§3.4、§5 C5、§7")
    # 假权息表已按 §3.4 映射为每股值；期望为 §7 的手算常量。
    event = dict(
        cash=Decimal("0.2"),
        rights_price=Decimal("8"),
        bonus=Decimal("0.1"),
        rights=Decimal("0.1"),
    )
    actual = reference(pc_raw=Decimal("12"), **event)
    assert actual == Decimal("10.50"), "契约 §2.5、§7：按 gbbq 计算除权参考价 10.50"


@pytest.mark.parametrize("scenario", ["单一快照且不偷看未来", "缺少前收", "参考价非正"])
def test_gbbq_adjustment_factors(scenario: str) -> None:
    calculate = entry(GBBQ, "compute_adjust_factors", "§2.5、§5 C5、§7（签名未验证）")
    # 未验证：函数名、参数、事件字典及结果结构对齐 #141@4f11f81，契约未定义 API。
    # 契约 §2.5 的算法：每股红利 2 元，12 元前收对应 10 元参考价，后复权因子为 1.2。
    snapshot = "a" * 64
    event = dict(
        code=CODE,
        ex_date=DAY,
        snapshot_sha256=snapshot,
        cash_per_share=Decimal(2),
        rights_price=Decimal(0),
        bonus_ratio=Decimal(0),
        rights_ratio=Decimal(0),
    )
    events = [
        event,
        dict(event, snapshot_sha256="b" * 64),
        dict(event, ex_date=dt.date(2026, 8, 10)),
    ]
    previous = {dt.date(2026, 8, 6): Decimal(12)}
    if scenario == "缺少前收":
        previous = {}
    elif scenario == "参考价非正":
        events[0] = dict(event, cash_per_share=Decimal(12))
    result = calculate(
        code=CODE,
        trade_dates=[dt.date(2026, 8, 6), DAY],
        raw_closes=previous,
        events=events,
        snapshot_sha256=snapshot,
    )
    assert result.snapshot_sha256 == snapshot, "契约 §2.5：结果必须记下唯一 gbbq 快照"
    if scenario == "单一快照且不偷看未来":
        assert result.factors == {
            dt.date(2026, 8, 6): Decimal(1),
            DAY: Decimal("1.2"),
        }, "契约 §2.5：最早因子为 1；仅一次计入选定快照的当日事件，未来事件不得参与"
    else:
        assert result.factors.get(DAY) is None, (
            "契约 §2.5：前收缺失或参考价非正不得补因子 1"
        )
        assert "adjust_factor_missing:2026-08-07" in result.issues, (
            "契约 §2.5：无效事件必须记除权日缺口"
        )


@pytest.fixture
def local_minutes(monkeypatch, tmp_path):
    import uuid

    from app.marketdata import offline_minutes as reader

    monkeypatch.setattr(reader, "PREFIXES", {"SH": {"999"}, "SZ": {"999"}})
    return reader, reader.LocalMinutes(uuid.uuid4(), tmp_path, ())


def _local_file(reader, access, code, raw, days, count, *, hf=True, original=False):
    import hashlib

    digest = hashlib.sha256(raw).hexdigest()
    symbol, exchange = code.split(".")
    root = "hf-1min" if hf else "tdx-min"
    path = (f"hf-1min/2022plus/{exchange}/{symbol}.parquet" if original
            else f"{root}/checked-v1/{exchange}/{symbol}.{digest}.parquet")
    file = access.root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(raw)
    return reader.CatalogEntry(
        "hf_1min" if hf else "tdx_local", code, "1m", min(days), max(days), path, digest, count,
        "hf_1m" if hf else "vipdoc_1m", ("hf-checked-v1:" if hf else "tdx-checked-v1:") + digest,
    )


def test_local_minutes_auth_and_catalog(local_minutes, monkeypatch):
    import csv
    import uuid
    from dataclasses import asdict, replace

    r, a = local_minutes
    code = "999991.SH"
    day = DAY - dt.timedelta(days=1)
    e = _local_file(r, a, code, b"synthetic", [day], 1, original=True)
    with pytest.raises(r.MinuteReadError, match="access_denied"):
        r.read_day(a.owner_id, code, day)
    with pytest.raises(r.MinuteReadError, match="access_denied"):
        r.read_day(uuid.uuid4(), code, day, access=replace(a, entries=(e,)))

    def read(*entries):
        return r.read_day(a.owner_id, code, day, access=replace(a, entries=entries))

    for bad in ("999991.BJ", "../999991.SH", "999991.SH/../", "099991.SH"):
        with pytest.raises(r.MinuteReadError, match="query_invalid"):
            r.read_day(a.owner_id, bad, day, access=a)
    assert read().source is None and len(read().missing) == 240
    assert read(replace(e, kind="5m")).state == "missing"
    out = io.StringIO()
    table = csv.DictWriter(out, list(asdict(e)))
    table.writeheader()
    table.writerow(asdict(e))
    assert r.catalog_entries(out.getvalue().encode()) == (e,)
    for bad in (b"", b"code,kind", b"\xff", out.getvalue().encode() + b"partial"):
        with pytest.raises(r.MinuteReadError, match="catalog_invalid"):
            r.catalog_entries(bad)
    for bad in (replace(e, rel_path="../outside"), replace(e, generator="not-checked"),
                replace(e, splice_segment="vipdoc_1m"), replace(e, row_count=0)):
        with pytest.raises(r.MinuteReadError, match="catalog_invalid"):
            read(bad)
    with pytest.raises(r.MinuteReadError, match="catalog_overlap"):
        read(e, e)

    monkeypatch.setitem(sys.modules, "pyarrow", None)
    with pytest.raises(r.MinuteReadError, match="reader_unavailable"):
        read(e)
    file = a.root / e.rel_path
    file.write_bytes(b"modified")
    with pytest.raises(r.MinuteReadError, match="file_changed"):
        read(e)
    file.unlink()
    with pytest.raises(r.MinuteReadError, match="file_unavailable"):
        read(e)
    with pytest.raises(r.MinuteReadError, match="file_unsafe"):
        r.read_day(a.owner_id, code, day, access=replace(a, root=Path("."), entries=(e,)))
    if os.name == "posix":
        target = a.root / "other"
        target.write_bytes(b"synthetic")
        file.symlink_to(target)
        with pytest.raises(r.MinuteReadError, match="file_unsafe"):
            read(e)


def test_local_minutes_original_values(local_minutes):
    r, _ = local_minutes
    stamp = dt.datetime.combine(DAY, dt.time(9, 31), SHANGHAI)
    valid = [1.001, 2, 1, 1.009, 0, 0]
    assert r._minute(stamp, valid).close == 1.009
    for index, n in [(0, 3), (2, 0), (3, float("nan")), (4, -.1), (4, .5),
                     (4, 2**53+1), (5, float("inf")), (5, -1)]:
        values = valid.copy()
        values[index] = n
        with pytest.raises(r.MinuteReadError, match="bar_invalid"):
            r._minute(stamp, values)


def test_local_minutes_file_limits_and_replacement(local_minutes, monkeypatch):
    r, a = local_minutes
    with pytest.raises(r.MinuteReadError, match="catalog_invalid"):
        r.catalog_entries(b" " * (16 * 1024 * 1024 + 1))
    e = _local_file(r, a, "999991.SH", b"data", [DAY], 1, hf=False)
    with pytest.raises(r.MinuteReadError, match="file_unsafe"):
        r._verified_bytes(a.root, e.rel_path, e.sha256, limit=3)

    # Equal bytes and size do not prove this is the file stat() checked.
    other = a.root / "replacement"
    other.write_bytes(b"data")
    original_open = Path.open

    def replace_before_open(path, *args, **kwargs):
        if path == a.root / e.rel_path:
            other.replace(path)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", replace_before_open)
    with pytest.raises(r.MinuteReadError, match="file_changed"):
        r._verified_bytes(a.root, e.rel_path, e.sha256)


def test_local_minutes_validate_across_batches(local_minutes, monkeypatch):
    """Exercise the reader's checks on two record batches even without Parquet installed."""
    from contextlib import nullcontext
    from dataclasses import replace
    from math import floor, isfinite
    from operator import eq, ge, gt, le
    from types import SimpleNamespace as NS

    r, a = local_minutes
    e = _local_file(r, a, "999991.SH", b"two batches", [DAY], 2, hf=False)
    stamp = dt.datetime.combine(DAY, dt.time(11, 30), SHANGHAI)
    first = {"symbol": "999991", "exchange": "SH", "is_bj": False,
             "timestamp": int(stamp.timestamp()) * 1_000_000, "volume": 0, "turnover": 0.0,
             "open": 9.0, "high": 11.0, "low": 8.0, "close": 10.003}
    last = dict(first, timestamp=first["timestamp"] + 91 * 60_000_000, close=10.007)
    types = {k: type(v) for k, v in first.items()}
    types["timestamp"] = ("us", "Asia/Shanghai")

    class Column(list):
        def __init__(self, value):
            super().__init__([NS(as_py=lambda: value)])
            self.null_count = int(value is None)
            self.type = type(value)

        def cast(self, kind):
            assert kind is int
            return NS(to_pylist=lambda: [self[0].as_py()])

    def batches(**_):
        for row in (first, last):
            if row is None:
                raise OSError("damaged trailing batch")
            cols = {k: Column(v) for k, v in row.items()}
            yield NS(columns=cols.values(), column=cols.__getitem__)

    def parquet(data):
        assert data == b"two batches"
        schema = NS(names=list(types), field=lambda k: NS(type=types[k]))
        return nullcontext(NS(schema_arrow=schema, metadata=NS(num_rows=2), iter_batches=batches))

    def compare(op):
        def kernel(col, other):
            rhs = other[0].as_py() if isinstance(other, Column) else other
            return [op(item.as_py(), rhs) for item in col]
        return kernel

    arrow = NS(
        BufferReader=bytes, parquet=NS(ParquetFile=parquet),
        string=lambda: str, large_string=lambda: "large", bool_=lambda: bool,
        timestamp=lambda unit, tz: (unit, tz), int64=lambda: int, float64=lambda: float,
        types=NS(is_floating=lambda kind: kind is float),
        compute=NS(equal=compare(eq), greater=compare(gt), greater_equal=compare(ge),
                   less_equal=compare(le), floor=lambda col: Column(floor(col[0].as_py())),
                   is_finite=lambda col: [isfinite(item.as_py()) for item in col],
                   all=lambda flags: NS(as_py=lambda: all(flags))),
    )
    monkeypatch.setitem(sys.modules, "pyarrow", arrow)

    def read(entry=e):
        return r.read_day(a.owner_id, e.code, DAY, access=replace(a, entries=(entry,)))

    result = read()
    assert result.source == "tdx_local" and result.state == "partial"
    assert len(result.missing) == 238 and "13:00" not in result.missing
    assert [(m.timestamp, m.close, m.volume) for m in result.bars] == [
        (stamp, 10.003, 0), (stamp + dt.timedelta(minutes=91), 10.007, 0),
    ]
    with pytest.raises(r.MinuteReadError, match="schema_invalid"):
        read(replace(e, row_count=3))
    with pytest.raises(r.MinuteReadError, match="catalog_mismatch"):
        read(replace(e, date_to=DAY + dt.timedelta(days=1)))
    # Registration checks *all* rows, also when the bad value is in a later batch.
    assert r.verify_reference_file(a.root, e) == r.file_stamp(a.root / e.rel_path)
    types["volume"] = float
    first["volume"], last["volume"] = 0., 1.
    assert r.verify_reference_file(a.root, e) == r.file_stamp(a.root / e.rel_path)
    valid_last = last
    for change in ({"volume": .5}, {"close": 12.}, {"low": 0.}, {"turnover": float("inf")}):
        last = dict(valid_last, **change)
        with pytest.raises(r.MinuteReadError, match="^bar_invalid$"):
            r.verify_reference_file(a.root, e)
    last = valid_last
    for bad, reason in [
        (dict(last, timestamp=first["timestamp"]), "timestamp_invalid"),
        (dict(last, timestamp=first["timestamp"] - 60_000_000), "timestamp_invalid"),
        (dict(last, symbol="999992"), "identity_invalid"),
        (dict(last, close=None), "bar_invalid"),
        (None, "file_invalid"),
    ]:
        last = bad
        with pytest.raises(r.MinuteReadError, match=f"^{reason}$"):
            read()


def test_local_minutes_pyarrow_original_and_checked(local_minutes, capsys, monkeypatch):
    from dataclasses import replace

    pa = pytest.importorskip("pyarrow", reason="optional local Parquet reader")
    pq = importlib.import_module("pyarrow.parquet")
    r, a = local_minutes
    hf_end = DAY - dt.timedelta(days=1)

    def make(code, stamps, *, hf=True, original=False, change=None):
        symbol, exchange = code.split(".")
        n = len(stamps)
        data = {
            "symbol": [symbol] * n, "exchange": [exchange] * n, "is_bj": [False] * n,
            "timestamp": pa.array(stamps, pa.timestamp("us", tz="Asia/Shanghai")),
            "open": [10.01] * n, "high": [10.03] * n, "low": [10.01] * n,
            "close": [10.02] * n, "volume": [100 if hf else 100.0] * n,
            "turnover": [1001.765] * n,
        }
        data.update(change or {})
        buf = pa.BufferOutputStream()
        pq.write_table(pa.table(data), buf, row_group_size=32)
        return _local_file(r, a, code, buf.getvalue().to_pybytes(),
                           [s.date() for s in stamps], n, hf=hf, original=original)

    times = [dt.datetime.combine(hf_end, dt.time(*divmod(n, 60)), SHANGHAI) for n in MINUTES]
    first = times[0] + dt.timedelta(days=1)

    def read(code, day, *entries):
        return r.read_day(a.owner_id, code, day, access=replace(a, entries=entries))

    for code in ("999991.SH", "999995.SZ"):
        hf = make(code, [*times, first], original=True)
        tdx = make(code, [times[-1], first, first + dt.timedelta(days=3)], hf=False)
        full = read(code, hf_end, hf, tdx)
        assert full.state == "full" and full.source == "hf_1min" and not full.missing
        assert len(full.bars) == 240 and full.bars[-1].timestamp == times[-1]
        assert read(code, DAY, hf).source is None
        assert read(code, hf_end, tdx).state == "missing"
        short = read(code, DAY, hf, tdx)
        assert short.source == "tdx_local" and short.state == "partial"
        assert len(short.missing) == 239 and short.missing[-1] == "15:00"
        assert short.bars[0].volume == 100 and short.bars[0].turnover == 1001.765
        empty = read(code, DAY + dt.timedelta(days=1), hf, tdx)
        assert empty.state == "missing" and empty.expected_source == "tdx_local"
        assert empty.source is None and not empty.bars
    code = "999991.SH"
    day = hf_end
    e = make(code, times[:1])
    assert read(code, day, e).source == "hf_1min"
    for bad in [replace(e, row_count=2), replace(e, date_to=DAY)]:
        with pytest.raises(r.MinuteReadError, match="schema_invalid|catalog_mismatch"):
            read(code, day, bad)
    for stamps in ([times[0]]*2, times[1::-1], [times[0].replace(hour=13, minute=0)],
                   [times[0].replace(second=1)]):
        with pytest.raises(r.MinuteReadError, match="timestamp_invalid"):
            read(code, day, make(code, stamps))
    for change in ({"exchange": ["SZ"]}, {"symbol": ["999992"]}, {"is_bj": [True]},
                   {"open": [1]}, {"volume": [1.5]}, {"timestamp": [times[0].replace(tzinfo=None)]}):
        with pytest.raises(r.MinuteReadError, match="identity_invalid|schema_invalid|bar_invalid"):
            read(code, day, make(code, times[:1], change=change))

    import csv
    import hashlib
    from dataclasses import asdict

    path = Path(__file__).resolve().parents[3] / "scripts/offline/minute_view.py"
    spec = importlib.util.spec_from_file_location("local_view", path)
    view = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(view)
    monkeypatch.setattr(r, "PREFIXES", {"SH": {"999"}, "SZ": set()})
    monkeypatch.setattr(view, "show", lambda *_: pytest.fail("must not open GUI"))

    def catalog(relative, entry):
        buf = io.StringIO()
        writer = csv.DictWriter(buf, list(asdict(entry)))
        writer.writeheader()
        writer.writerow(asdict(entry))
        raw = buf.getvalue().encode()
        file = a.root / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    no_trades = {"volume": [0], "turnover": [0.0], "open": [10.02],
                 "low": [10.02], "high": [10.02]}
    cli = ["--root", str(a.root), "--code", code[:6], "--check", "--hf-sha",
           catalog(view.HF, e), "--tdx-sha",
           catalog(view.TDX, make(code, [first], hf=False, change=no_trades))]
    assert view.main([*cli, "--day", str(DAY)]) == 0
    check = json.loads(capsys.readouterr().out)
    assert check["source"] == "tdx_local" and check["count"] == 1
    assert check["missing"] == 239 and "成交未核实" in check["note"]
    assert not {"volume", "turnover", "vwap"} & check.keys()
    assert list(view.segments([571, 572, 574, 690, 781, 782])) == [
        [571, 572], [574], [690], [781, 782],
    ]
    assert view.main([*cli, "--day", str(hf_end)]) == 0
    assert json.loads(capsys.readouterr().out)["source"] == "hf_1min"
    assert view.main([*cli, "--day", "20260807"]) == 1
    (a.root / view.HF).write_bytes(b"replaced")
    assert view.main([*cli, "--day", str(DAY)]) == 1
