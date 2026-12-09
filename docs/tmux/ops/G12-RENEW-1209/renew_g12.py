#!/usr/bin/env python3
"""G12-RENEW-1209：F4 个人收盘分时 / F7 六指数 回执续签（在一次性 root 容器内运行，由 renew-g12.sh 经 stdin 传入）。
默认 dry-run（只读，不写任何东西）；--apply 才写；--verify 只读核验；--rollback <备份名> 回退（同样默认 dry-run）。

与先例 reports/UI-PATROL-TRIAGE-1209/sql/renew_receipt.py 的区别（本单要求「其他字段一律不改」）：
  - 只把 expires_at 的值 "2026-12-15T17:58:00+08:00" 字节级换成 "2027-09-11T00:00:00+08:00"（两串等长 25 字节）；
    不改 not_before，不重新序列化 JSON（键顺序、空白、结尾换行原样保留）。先例会把 not_before 改成当前时刻，故不直接复用。
  - 不做「剩余 > 3 天拒绝」：本单是到期前的计划续签（编排者 12-09 10:35 MST 裁定，tasks/ROOT-r2-RULING-1209.md:21-22）。
出处（origin/main@e2fc16e4，只读）：
  - 字段集合恰为 9 个、root:root 0444、≤8192B、not_before <= now < expires_at：src/backend/app/ingest/rate_grant.py:39-50,56-70,82-83
  - digest = 整文件 sha256，读取时现算，文件内无签名字段，无需重签：rate_grant.py:85-90
  - F4 固定文件名 personal-minute-close.json，kind personal.close.minute：ingest/personal_minute_close.py:39-40
  - F7 扫 index-benchmark-close-*.json，cap 恰为 7，文件名须 = index-benchmark-close-<licence>.json：ingest/benchmark_close.py:50,52,56-59,239
  - 写入方式：deploy/runbooks/receipts.md「用一次性 root 容器写入」
脱敏：user_id/licence_id/quota_reference 只显示前 8 位；F7 文件名中的 licence 显示为 <licence>；sha256 只显示前 8 位。不联网。
"""
import argparse, datetime as dt, hashlib, json, os, re, shutil, stat, sys, uuid
from pathlib import Path

OLD_EXP = "2026-12-15T17:58:00+08:00"   # 现值：collect3.out.txt:50（F7）、:112（F4）
NEW_EXP = "2027-09-11T00:00:00+08:00"   # 目标：tasks/ROOT-r2-RULING-1209.md:22；同口径 F1/F5/F9：collect3.out.txt:94,62,124
FIELDS = {"kind", "endpoint", "user_id", "licence_id", "not_before", "expires_at",
          "quota_basis", "quota_reference", "max_calls_per_licence_day"}   # rate_grant.py:56-66
INDEX_SCOPE = ",".join(["/hsindex/list/"] + [f"/hsindex/history/{c}/d/" for c in
    ("000001.SH", "399001.SZ", "399006.SZ", "000300.SH", "000905.SH", "000688.SH")])  # benchmark_close.py:42-51；index_bars.py:43-44
TARGETS = {
    "f4": {"kind": "personal.close.minute", "cap": 6, "endpoint": "mairui.hsstock.today.1m",
           "fixed": "personal-minute-close.json"},
    "f7": {"kind": "index.benchmark.close", "cap": 7, "endpoint": INDEX_SCOPE,
           "prefix": "index-benchmark-close-"},
}
SENS = ("user_id", "licence_id", "quota_reference", "receipt_id")
UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

ap = argparse.ArgumentParser()
ap.add_argument("--dir", default="/r")
ap.add_argument("--target", choices=["f4", "f7"], required=True)
ap.add_argument("--apply", action="store_true")
ap.add_argument("--verify", action="store_true", help="只读核验：当前文件 + 本单备份 + 残留临时文件")
ap.add_argument("--rollback", help="用 <dir>/<备份名> 原子覆盖回当前回执（需 --apply 才写）")
a = ap.parse_args()
if a.verify and a.rollback:
    ap.error("--verify 与 --rollback 不能同时使用")
T = TARGETS[a.target]
D = a.dir


def _hook(tp, val, tb):
    if issubclass(tp, SystemExit):
        sys.__excepthook__(tp, val, tb); return
    msg = mask_name(str(val))
    print(f"异常：{tp.__name__}: {msg}。如在 --apply 之后发生，请用 --verify 核对，必要时 --rollback latest。")
    sys.exit(1)


sys.excepthook = _hook


def mask_name(n):
    return re.sub(r"(index-benchmark-close-)[^./]+", r"\1<licence>", n)


def s8(v):
    return hashlib.sha256(v).hexdigest()[:8]


def m8(v):
    if isinstance(v, str) and len(v) > 8:
        return f"<长度{len(v)}，前8位 {v[:8]}…>"
    return f"<长度{len(v) if isinstance(v, str) else '?'}，已隐藏>"


def show(o):
    return {k: (m8(v) if k in SENS else v) for k, v in o.items()}


def die(msg, code):
    print(f"中止：{msg}。")
    sys.exit(code)


def perm_state(p):
    """与 rate_grant.py:36-50 同口径：普通文件、root、0444、≤8192B；目录 root 且不可被他人写、非符号链接。"""
    st = os.lstat(p)
    par = os.stat(os.path.dirname(p))
    ok = (stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o444
          and st.st_size <= 8192 and par.st_uid == 0 and not (stat.S_IMODE(par.st_mode) & 0o022)
          and os.path.realpath(os.path.dirname(p)) == os.path.abspath(os.path.dirname(p)))
    return ok, f"file mode={oct(stat.S_IMODE(st.st_mode))} uid={st.st_uid} gid={st.st_gid} size={st.st_size}；dir mode={oct(stat.S_IMODE(par.st_mode))} uid={par.st_uid}"


def find_target():
    if "fixed" in T:
        p = os.path.join(D, T["fixed"])
        if not os.path.isfile(p) or os.path.islink(p):
            die(f"找不到 {T['fixed']}", 3)
        return p
    pre = T["prefix"]
    cands = sorted(n for n in os.listdir(D) if n.startswith(pre) and n.endswith(".json"))
    if len(cands) != 1:
        die(f"{pre}*.json 匹配 {len(cands)} 个（要求恰 1 个）：{[mask_name(c) for c in cands]}", 3)
    return os.path.join(D, cands[0])


class BadReceipt(Exception):
    pass


def load(p):
    raw = open(p, "rb").read()
    try:
        o = json.loads(raw)
    except Exception as e:
        raise BadReceipt(f"{mask_name(os.path.basename(p))} 不是合法 JSON（{type(e).__name__}）")
    if not isinstance(o, dict):
        raise BadReceipt("回执不是 JSON 对象")
    return raw, o


def check_common(p, o):
    """字段集合、kind、endpoint、cap、quota_basis、UUID、F7 文件名=licence。返回错误列表。"""
    errs = []
    if set(o) != FIELDS:
        errs.append(f"字段集合不符：多={sorted(set(o) - FIELDS)} 少={sorted(FIELDS - set(o))}")
        return errs
    if o["kind"] != T["kind"]:
        errs.append(f"kind={o['kind']} ≠ {T['kind']}")
    if o["endpoint"] != T["endpoint"]:
        errs.append("endpoint 与消费方 SCOPE 不一致")
    cap = o["max_calls_per_licence_day"]
    if type(cap) is not int or cap != T["cap"]:
        errs.append(f"cap={cap!r} ≠ 期望 {T['cap']}（本单 cap 不改）")
    if o["quota_basis"] != "rate_only":
        errs.append("quota_basis 不是 rate_only")
    if not isinstance(o["quota_reference"], str) or not o["quota_reference"].strip():
        errs.append("quota_reference 为空")
    ids = {}
    for k in ("user_id", "licence_id"):
        try:
            ids[k] = uuid.UUID(o[k])
        except Exception:
            errs.append(f"{k} 不是 UUID")
    if "prefix" in T and "licence_id" in ids:
        if os.path.basename(p) != f"{T['prefix']}{ids['licence_id']}.json":
            errs.append("F7 文件名与 licence_id 不一致（benchmark_close.py:58 会拒绝）")
    for k in ("not_before", "expires_at"):
        try:
            v = dt.datetime.fromisoformat(o[k])
            if v.tzinfo is None:
                errs.append(f"{k} 无时区")
        except Exception:
            errs.append(f"{k} 不是 ISO 时间")
    return errs


def field_diff(old, new):
    keys = sorted(set(old) | set(new))
    changed = [k for k in keys if old.get(k, KeyError) != new.get(k, KeyError)]
    return changed


EXP_KEY = re.compile(rb'"expires_at"\s*:\s*"([^"]*)"')


def split_expiry(raw):
    """按 "expires_at" 键定位其值，返回 (值之前的字节, 值, 值之后的字节)；键不是恰 1 次则返回 None。"""
    ms = list(EXP_KEY.finditer(raw))
    if len(ms) != 1:
        return None
    s0, e0 = ms[0].span(1)
    return raw[:s0], raw[s0:e0], raw[e0:]


def bytes_outside_expiry_same(a_raw, b_raw):
    """两份文件除 expires_at 的值以外逐字节一致（键顺序、空白、结尾换行都算）。"""
    x, y = split_expiry(a_raw), split_expiry(b_raw)
    return x is not None and y is not None and x[0] == y[0] and x[2] == y[2]


def write_atomic(p, data):
    d = os.path.dirname(p)
    tmp = os.path.join(d, f".{os.path.basename(p)}.g12tmp-{dt.datetime.now(dt.timezone.utc):%Y%m%d-%H%M%S}")
    published = False
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            view = memoryview(data)
            while view:
                n = os.write(fd, view)
                view = view[n:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chown(tmp, 0, 0)
        os.chmod(tmp, 0o444)
        os.replace(tmp, p)   # 同目录 rename，原子替换
        published = True
    finally:
        if not published and os.path.lexists(tmp):
            os.remove(tmp)   # 替换前失败：清掉临时文件，原文件未动
    try:
        dfd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass   # 目录同步失败不影响已完成的替换；后续写后核验会检查内容


def code_check(p):
    """用镜像内真实代码只读判定（若可导入）：rate_grant.read_rate_grant(now)。F7 另核文件名=licence、cap==7。"""
    for cand in ("/app/src/backend", "/app"):
        if os.path.isdir(cand) and cand not in sys.path:
            sys.path.insert(0, cand)
    try:
        from app.ingest.rate_grant import read_rate_grant
    except Exception as e:
        print(f"  代码判定：镜像内无法导入 rate_grant（{type(e).__name__}），跳过；以上结构化核验为准")
        return None
    now = dt.datetime.now(dt.timezone.utc)
    g = read_rate_grant(now, receipt=Path(p), requester=T["kind"], endpoint=T["endpoint"])
    if g is None:
        print(f"  代码判定 read_rate_grant(now={now:%F %T}Z)：None（不接受）")
        return False
    ok = g.cap == T["cap"]
    extra = ""
    if "prefix" in T:
        name_ok = os.path.basename(p) == f"{T['prefix']}{g.licence}.json"
        ok = ok and name_ok
        extra = f"；文件名=licence：{name_ok}"
    print(f"  代码判定 read_rate_grant(now={now:%F %T}Z)：Grant cap={g.cap}{extra} → {'接受' if ok else '不接受'}")
    return ok


def list_baks(fname):
    pat = re.compile(re.escape(fname) + r"\.bak-g12-\d{8}-\d{6}")
    return sorted(n for n in os.listdir(D) if pat.fullmatch(n))


def list_tmps():
    return sorted(n for n in os.listdir(D) if ".g12tmp-" in n)


# ---------------- 回退 ----------------
if a.rollback:
    cur = find_target()
    fname = os.path.basename(cur)
    bak = os.path.basename(a.rollback)
    if bak == "latest":   # 免去在命令行敲含 licence 的 F7 备份名
        g = list_baks(fname)
        if not g:
            die("没有本单备份（*.bak-g12-*）", 5)
        bak = g[-1]
    if not re.fullmatch(re.escape(fname) + r"\.bak-g12-\d{8}-\d{6}", bak):
        die(f"备份名 {mask_name(bak)} 不是本单（{mask_name(fname)}.bak-g12-<UTC时间戳>）的备份", 5)
    src = os.path.join(D, bak)
    if not os.path.isfile(src) or os.path.islink(src):
        die(f"备份不存在：{mask_name(bak)}", 5)
    braw, bo = load(src)
    berrs = check_common(cur, bo)
    if bo.get("expires_at") != OLD_EXP:
        berrs.append(f"备份 expires_at={bo.get('expires_at')} 不是续签前旧值 {OLD_EXP}")
    if berrs:
        die(f"备份内容不是本目标续签前的回执：{berrs}", 5)
    craw = open(cur, "rb").read()
    print(f"[回退] {a.target} 文件={mask_name(fname)}；备份={mask_name(bak)} sha前8={s8(braw)} expires_at={bo.get('expires_at')}")
    print(f"[回退] 当前文件 sha前8={s8(craw)}")
    if braw == craw:
        print("[回退] 当前文件与备份逐字节相同，无需回退。")
        sys.exit(0)
    if not a.apply:
        print("[回退] dry-run，未写入；加 --apply 才执行")
        sys.exit(0)
    write_atomic(cur, braw)
    ok_b = open(cur, "rb").read() == braw
    ok_p, ps = perm_state(cur)
    print(f"[回退] 已写入；与备份逐字节相同={ok_b}；权限合规={ok_p}（{ps}）")
    sys.exit(0 if ok_b and ok_p else 9)

path = find_target()
fname = os.path.basename(path)
raw, old = load(path)
ok_perm, pdesc = perm_state(path)
print(f"== {a.target} 文件={mask_name(fname)}；sha256前8={s8(raw)}；权限合规={ok_perm}（{pdesc}）")
print("当前内容（脱敏）：", json.dumps(show(old), ensure_ascii=False, sort_keys=True))
errs = check_common(path, old)
exp = old.get("expires_at")

# ---------------- 只读核验 ----------------
if a.verify:
    print(f"expires_at={exp}；目标={NEW_EXP}；已续签={exp == NEW_EXP}")
    baks = list_baks(fname)
    print("本单备份：", [mask_name(b) for b in baks] or "无")
    bak_ok = bool(baks)
    for b in baks:
        braw, bo = load(os.path.join(D, b))
        ch = field_diff(bo, old)
        same = bytes_outside_expiry_same(braw, raw)
        this_ok = bo.get("expires_at") == OLD_EXP and ch == ["expires_at"] and same
        bak_ok = bak_ok and this_ok
        print(f"  备份 {mask_name(b)} sha前8={s8(braw)} expires_at={bo.get('expires_at')}；"
              f"与当前逐字段差异={ch}；除 expires_at 外逐字节一致={same}；备份合规={this_ok}")
    print("残留临时文件：", [mask_name(t) for t in list_tmps()] or "无")
    if errs:
        print("结构化校验失败：", errs)
    cc = code_check(path)
    good = exp == NEW_EXP and not errs and ok_perm and cc is not False and bak_ok and not list_tmps()
    print("核验结论：", "通过" if good else "不通过")
    sys.exit(0 if good else 8)

# ---------------- 续签（dry-run / --apply） ----------------
if exp == NEW_EXP:
    bad = errs + ([] if ok_perm else ["权限/属主不合规"])
    print("已是目标 expires_at，无需续签。" + (f"但校验不通过：{bad}" if bad else ""))
    sys.exit(0 if not bad else 2)
if exp != OLD_EXP:
    errs.append(f"当前 expires_at={exp} 既不是预期旧值 {OLD_EXP} 也不是目标值，拒绝")
n_old = raw.count(OLD_EXP.encode())
if n_old != 1:
    errs.append(f"旧 expires_at 字符串在文件中出现 {n_old} 次（要求恰 1 次）")
if not ok_perm:
    errs.append("权限/属主不合规（rate_grant.py:39-50），拒绝")
if errs:
    print("校验失败，不写：", errs)
    sys.exit(2)

sp = split_expiry(raw)
if sp is None or sp[1] != OLD_EXP.encode():
    print("校验失败，不写：expires_at 键不是恰 1 次，或其值不是预期旧值")
    sys.exit(2)
new_raw = sp[0] + NEW_EXP.encode() + sp[2]
new = json.loads(new_raw)
ch = field_diff(old, new)
same = bytes_outside_expiry_same(raw, new_raw)
print(f"计划变更：expires_at {OLD_EXP} → {NEW_EXP}（字节级替换，等长 25 字节）")
print(f"逐字段差异={ch}（应恰为 ['expires_at']）；除 expires_at 外逐字节一致={same}")
print(f"新文件 sha256前8={s8(new_raw)}；大小 {len(raw)}B → {len(new_raw)}B")
if ch != ["expires_at"] or not same or check_common(path, new):
    print("临时内容校验失败，不写：", check_common(path, new))
    sys.exit(2)
if not a.apply:
    print("DRY-RUN：未写入。编排者批准后加 --apply。")
    sys.exit(0)

ts = dt.datetime.now(dt.timezone.utc)
bak = f"{fname}.bak-g12-{ts:%Y%m%d-%H%M%S}"
bpath = os.path.join(D, bak)
if os.path.exists(bpath):
    die("同名备份已存在", 6)
write_atomic(bpath, raw)           # 同卷备份：先写临时文件再 rename，不会留下半截备份
shutil.copystat(path, bpath)
if open(bpath, "rb").read() != raw:
    os.remove(bpath)
    die("备份与原文件不一致，已删备份", 6)
print(f"备份={mask_name(bak)}（同卷，sha前8={s8(raw)}）")

write_atomic(path, new_raw)


def restore():
    write_atomic(path, open(bpath, "rb").read())
    print(f"已从备份原子恢复；当前 sha前8={s8(open(path, 'rb').read())}")


# 写后只读核验
try:
    praw, post = load(path)
    ok_perm2, pdesc2 = perm_state(path)
    ch2 = field_diff(old, post)
    same2 = bytes_outside_expiry_same(raw, praw)
    errs2 = check_common(path, post)
    print(f"== 写后：sha256前8={s8(praw)}；expires_at={post.get('expires_at')}；权限合规={ok_perm2}（{pdesc2}）")
    print(f"逐字段差异（备份 vs 新）={ch2}；除 expires_at 外逐字节一致={same2}；残留临时文件={[mask_name(t) for t in list_tmps()] or '无'}")
    cc = code_check(path)
    if post.get("expires_at") != NEW_EXP or ch2 != ["expires_at"] or not same2 or errs2 or not ok_perm2 or cc is False:
        print("写后核验不通过 →", errs2)
        restore()
        sys.exit(9)
except Exception as e:
    print(f"写后核验异常（{type(e).__name__}）→")
    restore()
    sys.exit(9)
print("写后核验通过。")
print(f"回退（默认 dry-run）：bash renew-g12.sh --target {a.target} --rollback latest")
print(f"回退（执行）：      bash renew-g12.sh --target {a.target} --rollback latest --apply")
print(f"  latest = 本单最新备份 {mask_name(bak)}；也可显式写备份名")
