"""Read-only local viewer, independent of web accounts. Requires PyArrow and optional Tk."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from functools import cache
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "backend"))
from app.marketdata import offline_minutes as reader  # noqa: E402

HF = "hf-1min/checked-v1/catalog.csv"
TDX = "tdx-min/checked-v1/batches/2026-08-07_2026-12-02/minute_file_catalog.csv"
SOURCES = {"hf_1min": "HF", "tdx_local": "通达信", "tdx_5m_reference": "通达信 5 分钟价格参考"}
LABELS = reader._LABELS


@cache
def _five():
    """Load only the sibling of this trusted script, including under Python -P."""
    file = Path(__file__).resolve().with_name("tdx_price_reference.py")
    try:
        if file.resolve(strict=True) != file or not file.is_file():
            raise reader.MinuteReadError("reference_invalid")
        spec = spec_from_file_location("tdx_price_reference", file)
        if spec is None or spec.loader is None:
            raise reader.MinuteReadError("reference_invalid")
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (ImportError, OSError, SyntaxError, RuntimeError):
        raise reader.MinuteReadError("reference_invalid") from None


def load(root, hf_sha, tdx_sha):
    entries = []
    for name, digest, source in [(HF, hf_sha, "hf_1min"), (TDX, tdx_sha, "tdx_local")]:
        raw = reader._verified_bytes(root, name, digest.lower(), 16 * 1024 * 1024)
        part = reader.catalog_entries(raw)
        if not part or any(e.source != source or e.kind != "1m" for e in part):
            raise reader.MinuteReadError("catalog_invalid")
        entries.extend(part)
    return tuple(entries)


def query(root, entries, code, day, reference=None):
    code = code.strip().upper()
    if re.fullmatch(r"[0-9]{6}", code):
        markets = [m for m, p in reader.PREFIXES.items() if code[:3] in p]
        if len(markets) == 1:
            code += "." + markets[0]
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        raise reader.MinuteReadError("query_invalid")
    try:
        date = dt.date.fromisoformat(day)
    except ValueError:
        raise reader.MinuteReadError("query_invalid") from None
    result = reader._local_day(root, entries, code, date)
    if reference is not None and (code, date) in reference:
        if (result.expected_source != "tdx_local" or result.source or result.bars
                or result.state != "missing"
                or any(e.source == "tdx_local" and e.code == code for e in entries)):
            raise reader.MinuteReadError("catalog_overlap")
        return _five().lookup(reference, code, date)
    return result


def notes(result):
    if result.source == "tdx_5m_reference":
        return "1 分钟文件因量额异常隔离。仅供查看 5 分钟原价，已核对同源日线及分钟聚合，不能用于策略。"
    bars = result.bars
    if not bars:
        return "该日未找到分钟记录，无法判断是否开市或停牌。"
    flags = []
    if all(b.volume == 0 for b in bars):
        flags.append("所见分钟成交量全为零")
    if all(b.low == b.high == bars[0].close for b in bars):
        flags.append("所见分钟价格相同")
    return "，".join([*flags, "成交未核实。"]) if flags else ""


def segments(points, step=1):
    """Minute-end labels keep both the midday and missing-minute gaps."""
    group = []
    for minute in sorted(points):
        if group and minute != group[-1] + step:
            yield group
            group = []
        group.append(minute)
    if group:
        yield group


def label(minute):
    return f"{minute // 60:02}:{minute % 60:02}"


def error_message(exc):
    messages = {
        "reference_invalid": "5 分钟参考快照校验失败，未加载。",
        "query_invalid": "请输入沪深六位股票代码和有效日期 YYYY-MM-DD。",
        "reader_unavailable": "本机缺少 PyArrow，无法读取分钟文件。",
        "file_unavailable": "未找到或无法读取本机文件，请检查数据目录。",
        "file_changed": "文件与指定摘要不符，已停止读取。",
        "catalog_overlap": "该股当日有多份重叠记录，已停止读取。",
    }
    return messages.get(str(exc), "目录或文件校验未通过，已停止读取。")


def show(args, entries):
    import tkinter as tk
    from tkinter import ttk

    win = tk.Tk()
    win.title("本机历史分钟 · 只读")
    win.geometry("940x760")
    win.minsize(770, 590)
    frame = ttk.Frame(win, padding=15)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="历史分钟   ·   本机只读", font=("Microsoft YaHei UI", 16, "bold")).pack(anchor="w")
    ttk.Label(frame, text="分钟价格仅作参考，不能认定当日终价或当时已知。量额未核验，不展示成交量、金额或均价。").pack(anchor="w", pady=(5, 12))
    controls = ttk.Frame(frame)
    controls.pack(fill="x")
    code = tk.StringVar(value=args.code or "")
    day = tk.StringVar(value=args.day or "2026-12-02")
    ttk.Label(controls, text="沪深代码").pack(side="left")
    key = ttk.Entry(controls, textvariable=code, width=14)
    key.pack(side="left", padx=6)
    ttk.Label(controls, text="日期").pack(side="left")
    ttk.Entry(controls, textvariable=day, width=13).pack(side="left", padx=6)
    status = tk.StringVar(value="输入六位代码或附 .SH / .SZ。日期按 YYYY-MM-DD 填写。")
    info = ttk.Label(frame, textvariable=status, foreground="#174567")
    info.pack(anchor="w", pady=10)
    plot = tk.Canvas(frame, background="white", height=205, highlightthickness=0)
    plot.pack(fill="both", expand=True)
    hint = tk.StringVar(value="")
    ttk.Label(frame, textvariable=hint, foreground="#90451d").pack(anchor="w", pady=6)
    ttk.Label(frame, text="分钟收价（元） · 北京时间 · 点选图上时间查看下表 · 灰底为午间休市，缺口不连线").pack(anchor="w")
    holder = ttk.Frame(frame)
    holder.pack(fill="both", expand=True, pady=(6, 0))
    fields = ("分钟结束", "开价", "最高", "最低", "收价")
    grid = ttk.Treeview(holder, columns=fields, show="headings", height=8, selectmode="browse")
    for f in fields:
        grid.heading(f, text=f)
        grid.column(f, width=118, anchor="center", stretch=True)
    grid.tag_configure("missing", foreground="#98471f")
    scroll = ttk.Scrollbar(holder, orient="vertical", command=grid.yview)
    grid.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    grid.pack(fill="both", expand=True)
    points = {}
    labels = LABELS

    def x(n):
        return 80 + (plot.winfo_width() - 120) * (n - 571) / 329

    def draw(_event=None):
        plot.delete("all")
        if not points:
            plot.create_text(plot.winfo_width()/2, plot.winfo_height()/2, text="暂无可绘制价格")
            return
        lo = min(b.close for b in points.values())
        hi = max(b.close for b in points.values())
        pad = max((hi-lo)*.08, .005)
        lo -= pad
        hi += pad
        bottom = plot.winfo_height() - 28

        def y(price):
            return 15 + (bottom-15)*(hi-price)/(hi-lo)

        plot.create_rectangle(x(690), 15, x(781), bottom, fill="#eff3f6", outline="")
        for i in range(5):
            price = lo + i*(hi-lo)/4
            plot.create_line(x(571), y(price), x(900), y(price), fill="#e3e9ef")
            plot.create_text(72, y(price), text=f"{price:.3f}", anchor="e")
        for n in (labels[0], 690, labels[len(labels)//2], 900):
            plot.create_text(x(n), bottom+14, text=label(n))
        for group in segments(points, labels[1]-labels[0]):
            xy = [(x(n), y(points[n].close)) for n in group]
            if len(group) == 1:
                a, b = xy[0]
                plot.create_oval(a-2, b-2, a+2, b+2, fill="#17649b", outline="")
            else:
                plot.create_line(*xy, fill="#17649b", width=2)
        if grid.selection():
            at = x(int(grid.selection()[0]))
            plot.create_line(at, 15, at, bottom, fill="#974b19", dash=(3, 3))

    def choose(event):
        if not points or x(690) < event.x < x(781):
            return
        item = str(min(labels, key=lambda n: abs(x(n)-event.x)))
        grid.selection_set(item)
        grid.see(item)

    def view(step=0):
        nonlocal labels
        points.clear()
        grid.delete(*grid.get_children())
        hint.set("")
        try:
            if step:
                day.set((dt.date.fromisoformat(day.get()) + dt.timedelta(days=step)).isoformat())
            result = query(args.root, entries, code.get(), day.get(), args.reference)
        except (ValueError, OverflowError) as exc:
            status.set(error_message(exc if isinstance(exc, reader.MinuteReadError) else "query_invalid"))
            draw()
            return
        source = SOURCES[result.source] if result.source else f"{SOURCES[result.expected_source]} 无记录"
        labels = LABELS[4::5] if result.source == "tdx_5m_reference" else LABELS
        status.set(f"{result.code}     {result.trade_date}     {source}     "
                   f"结束标签 {len(result.bars)} / {len(labels)}     缺 {len(result.missing)} 个")
        hint.set(notes(result))
        points.update({b.timestamp.hour*60 + b.timestamp.minute: b for b in result.bars})
        for n in labels:
            b = points.get(n)
            prices = (b.open, b.high, b.low, b.close) if b else ("缺记录", "—", "—", "—")
            grid.insert("", "end", iid=str(n), values=(label(n), *prices), tags=() if b else ("missing",))
        draw()

    ttk.Button(controls, text="查看", command=view).pack(side="left", padx=4)
    for name, step in [("上一自然日", -1), ("下一自然日", 1)]:
        ttk.Button(controls, text=name, command=lambda s=step: view(s)).pack(side="left", padx=2)
    win.bind("<Return>", lambda _: view())
    grid.bind("<<TreeviewSelect>>", draw)
    plot.bind("<Configure>", draw)
    plot.bind("<Button-1>", choose)
    key.focus_set()
    if args.code:
        win.after_idle(view)
    win.mainloop()


def main(argv=None):
    parser = argparse.ArgumentParser(description="本机只读分钟文件。独立于网站及账户权限。")
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--hf-sha", required=True)
    parser.add_argument("--tdx-sha", required=True)
    parser.add_argument("--five-file", type=Path, help="已核准的本地 5 分钟原价快照")
    parser.add_argument("--five-sha", help="5 分钟快照的独立核准 SHA256")
    parser.add_argument("--code")
    parser.add_argument("--day", "--date")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if (args.five_file is None) != (args.five_sha is None):
        parser.error("--five-file 和 --five-sha 须同时指定")
    if args.check and not (args.code and args.day):
        parser.error("--check 需要 --code 和 --day")
    try:
        entries = load(args.root, args.hf_sha, args.tdx_sha)
        args.reference = None
        if args.five_file is not None:
            args.reference = _five().load(args.five_file, args.five_sha, args.tdx_sha, entries)
        if args.check:
            result = query(args.root, entries, args.code, args.day, args.reference)
            print(json.dumps(dict(state=result.state, source=result.source,
                                  count=len(result.bars), missing=len(result.missing),
                                  note=notes(result)), ensure_ascii=False))
        else:
            show(args, entries)
    except reader.MinuteReadError as exc:
        print(error_message(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
