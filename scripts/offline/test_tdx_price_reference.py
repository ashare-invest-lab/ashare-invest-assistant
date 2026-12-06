"""Only synthetic local files; no PG, network or GUI."""

from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
import minute_view as view  # noqa: E402
import tdx_price_reference as ref  # noqa: E402


@pytest.fixture
def packet(tmp_path, monkeypatch):
    monkeypatch.setattr(ref.reader, "PREFIXES", {"SH": {"999"}})
    code = "999991.SH"
    root = tmp_path
    vip = root / "vip"
    batch = root / ref.BATCH
    batch.mkdir(parents=True)
    catalog = b"code\n999992.SH\n"
    (batch / "minute_file_catalog.csv").write_bytes(catalog)
    (batch / "rejected.csv").write_text("code,issue\n999991.SH,unit_suspect\n")
    (root / "full-states.csv").write_text(
        "code,day,status\n999991.SH,2026-08-07,price_match_flow_outlier\n"
        "999991.SH,2026-08-10,unverified\n"
    )
    one = np.zeros(240, ref.LC)
    one["d"] = (2026 - 2004) * 2048 + 807
    one["t"] = ref.GRID
    one["p"] = [12, 13, 11.99, 12.01]
    one["a"], one["v"] = 2700, 100
    five = one[4::5].copy()
    day = np.zeros(1, ref.DAY)
    day["d"] = 20260807
    day["p"] = [1200, 1300, 1199, 1201]
    day["v"] = 2000
    day["a"] = 24000
    hashes = []
    for kind, sub, x in [("lc1", "minline", one), ("lc5", "fzline", five), ("day", "lday", day)]:
        f = vip / "sh" / sub / ("sh999991." + kind)
        f.parent.mkdir(parents=True)
        f.write_bytes(x.tobytes())
        hashes.append(ref.sha(x.tobytes()))
    (root / "full-receipts.csv").write_text(
        "kind,code,lc1_sha256,lc5_sha256,day_sha256\n"
        + "denied,"
        + code
        + ","
        + (",".join(hashes))
        + "\n"
    )
    return root, vip, ref.sha(catalog), (one, five, day)


def test_preview_lookup_and_corruption(packet, monkeypatch):
    root, vip, catalog, _ = packet
    proof = ref.proof_of(ref.inputs(root, root))
    blob, report = ref.build(vip, root, root, proof)
    assert report["days"] == 1 and report["sha256"] == ref.sha(blob)
    assert ref.build(vip, root, root, proof)[0] == blob
    kept = root / "test.tdx5"
    kept.write_bytes(blob)
    index = ref.load(kept, ref.sha(blob), catalog, ())
    got = view.query(root, (), "999991", "2026-08-07", index)
    assert got.source == "tdx_5m_reference" and got.state != "full" and len(got.bars) == 48
    assert got.bars[0].low == 11.99 and not hasattr(got.bars[0], "volume")
    assert [len(part) for part in view.segments(ref.GRID[4::5], 5)] == [24, 24]
    assert view.query(root, (), "999991", "2026-08-10", index).state == "missing"
    overlap = (SimpleNamespace(code="999991.SH", source="tdx_local"),)
    with pytest.raises(ValueError):
        ref.load(kept, ref.sha(blob), catalog, overlap)
    with pytest.raises(ValueError):
        ref.load(kept, ref.sha(blob), "d" * 64, ())
    with pytest.raises(ValueError):
        ref.load(kept, "b" * 64, catalog, ())
    with pytest.raises(ValueError):
        ref.build(vip, root, root, "c" * 64)
    f = vip / "sh/minline/sh999991.lc1"
    f.write_bytes(f.read_bytes()[:-1] + b"X")
    with pytest.raises(ValueError):
        ref.build(vip, root, root, proof)

    def fail(*args):
        raise ref.reader.MinuteReadError("file_changed")

    monkeypatch.setattr(ref.reader, "_local_day", fail)
    with pytest.raises(ValueError, match="file_changed"):
        view.query(root, (), "999991", "2026-08-07", index)


@pytest.mark.parametrize(
    "change",
    [
        "short",
        "duplicate",
        "session",
        "no_price",
        "fraction",
        "conflict",
        "wrong_day",
        "no_print",
        "no_volume",
    ],
)
def test_refuse_partial_or_divergent_day(packet, change):
    one, five, day = packet[-1]
    if change == "short":
        one = one[:-1]
    if change == "duplicate":
        one["t"][3] = one["t"][2]
    if change == "session":
        five["t"][23] = 780
    if change == "no_price":
        one["p"][1, 2] = 0
    if change == "fraction":
        one["p"][1, 0] = 12.00001
    if change == "conflict":
        five["p"][15, 0] = 12.01
    if change == "wrong_day":
        day["p"][0, 1] = 1299
    if change == "no_print":
        one["v"], one["a"] = 0, 0
    if change == "no_volume":
        one["v"][0] = 0
    with pytest.raises(ValueError):
        ref.prices(one, five, day)


def test_safe_python_entry_from_minimal_copy(packet):
    import json
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    root, vip, _, _ = packet
    original = Path(view.__file__).resolve().parents[2]
    pkg = root / "local"
    script = "scripts/offline/minute_view.py"
    catalog = "src/backend/app/ingest/minute_catalog.py"
    cal = "config/trading_calendar.json"
    partner = "scripts/offline/tdx_price_reference.py"
    for rel in (script, partner, catalog, cal, "src/backend/app/marketdata/offline_minutes.py"):
        dst = pkg / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original / rel, dst)
    # Only the temporary interpreter fixture knows this fictional stock prefix.
    with (pkg / catalog).open("a", encoding="utf8") as f:
        f.write("\nPREFIXES['SH'].add('999')\n")
    digests = []
    for name, source, segment, key in [
        (view.HF, "hf_1min", "hf_1m", "hf"),
        (view.TDX, "tdx_local", "vipdoc_1m", "tdx"),
    ]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        value = "a" * 64
        sub = name.split("/")[0] + "/checked-v1/SH/999992." + value + ".parquet"
        path.write_text(
            "source,code,kind,date_from,date_to,rel_path,sha256,row_count,splice_segment,generator\n"
            f"{source},999992.SH,1m,2026-08-06,2026-08-07,{sub},{value},1,{segment},{key}-checked-v1:{value}\n"
        )
        digests.append(ref.sha(path.read_bytes()))
    raw, info = ref.build(vip, root, root, ref.proof_of(ref.inputs(root, root)))
    snap = root / "local.tdx5"
    snap.write_bytes(raw)
    (root / "tdx_price_reference.py").write_text("raise AssertionError('wrong directory')\n")
    args = [
        sys.executable,
        "-E",
        "-P",
        "-X",
        "utf8",
        "-B",
        str(pkg / script),
        "--check",
        "--root",
        str(root),
        "--code",
        "999991",
        "--day",
        "2026-08-07",
        "--hf-sha",
        digests[0],
        "--tdx-sha",
        digests[1],
        "--five-file",
        str(snap),
        "--five-sha",
        info["sha256"],
    ]

    def invoke():
        return subprocess.run(
            args,
            cwd=root,
            env={**os.environ, "PYTHONPATH": str(root)},
            capture_output=True,
            encoding="utf8",
            timeout=15,
        )

    ok = invoke()
    assert ok.returncode == 0, ok.stderr
    assert json.loads(ok.stdout)["count"] == 48
    for missing in (cal, partner):
        (pkg / missing).unlink()
        bad = invoke()
        assert bad.returncode == 1 and "快照校验失败" in bad.stderr
        assert "Traceback" not in bad.stderr
        shutil.copyfile(original / missing, pkg / missing)
