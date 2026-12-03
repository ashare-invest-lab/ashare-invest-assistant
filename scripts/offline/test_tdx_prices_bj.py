"""Only invented files and prices. Exercise the unchanged v1 writer and v2 CLI."""

import gzip
import json
import subprocess
import sys
from pathlib import Path

import pytest
import tdx_prices_bj as bj
from test_tdx_day_reference import A, B, C, row


@pytest.fixture
def args(tmp_path, monkeypatch):
    monkeypatch.setattr(bj.ref.minute_catalog, "PREFIXES", {"SH": {"999"}, "SZ": {"999"}})
    src, out = tmp_path / "vipdoc", tmp_path / "out"
    out.mkdir()
    for ex in ("sh", "sz", "bj"):
        (src / ex / "lday").mkdir(parents=True)
    (src / "sh/lday/sh999991.day").write_bytes(row(B))
    snapshot = bj.ref.build(src, out, A, C)["sha256"]
    bj.ref.build(src, out, A, C, snapshot)
    key = bj.v1.export(out, snapshot)["sha256"]
    pack = out / bj.ref.AREA / (key + ".json.gz")
    (src / "bj/lday/bj920999.day").write_bytes(row(A) * 2 + row(B) + row(C, amount=0, vol=0))
    path = tmp_path / "approved.csv"
    path.write_text(f"trade_date,code\n{A},920999.BJ\n{C},920999.BJ\n", encoding="utf-8-sig")
    return dict(base_pack=pack, base_sha=key, vipdoc=src, whitelist=path,
                whitelist_sha=bj.ref.sha(path.read_bytes()), output=tmp_path / "v2")


def test_cli(args):
    cli = [sys.executable, "-B", str(Path(bj.__file__))]
    for k, v in args.items():
        cli.extend(["--" + k.replace("_", "-"), str(v)])
    result = json.loads(subprocess.check_output(cli))
    assert not args["output"].exists()
    assert result["bj_prices"] == result["bj_missing"] == 1
    assert result["issues"] == dict(duplicate_identical=1, outside_approved_days=1, no_positive_print=1)
    key = result["sha256"]
    assert json.loads(subprocess.check_output([*cli, "--apply", key]))["written"]
    assert not bj.build(**args, apply=key)["written"]
    raw = (args["output"] / (key + ".json.gz")).read_bytes()
    assert bj.ref.sha(raw) == key
    base = args["base_pack"].read_bytes()
    old = json.loads(gzip.decompress(base))
    doc = json.loads(gzip.decompress(raw))
    assert doc["schema"] == "tdx-price-v2" and doc["dates"] == old["dates"]
    assert doc["bj"]["base_sha256"] == bj.ref.sha(base) == args["base_sha"]
    assert doc["bj"]["whitelist_sha256"] == args["whitelist_sha"]
    assert doc["symbols"].pop("920999.BJ") == [[0, 1001, 1111, 1000, 1010]]
    assert doc["symbols"] == old["symbols"]
    source = args["vipdoc"] / "bj/lday/bj920999.day"
    assert doc["bj"]["files"]["920999.BJ"] == dict(days=[0, 2], sha256=bj.ref.sha(source.read_bytes()))
    source.write_bytes(row(A))
    with pytest.raises(bj.ref.Refused, match="preview_changed"):
        bj.build(**args, apply=key)


def test_materials_and_approval(args):
    for field in ("base_sha", "whitelist_sha"):
        with pytest.raises(bj.ref.Refused, match="digest"):
            bj.build(**{**args, field: "0" * 64})
    path = args["whitelist"]
    for extra in (f"{A},999991.BJ", f"{A},920999.SH", f"{A},920999.BJ", "2026-08-08,920999.BJ"):
        path.write_text(f"trade_date,code\n{A},920999.BJ\n{extra}\n", encoding="utf-8")
        with pytest.raises(bj.ref.Refused, match="approval"):
            bj.build(**{**args, "whitelist_sha": bj.ref.sha(path.read_bytes())})
    assert not args["output"].exists()


@pytest.mark.parametrize("bad", [
    row(A) + row(A, c=1020), row(A) + b"x", row(A, vol=1), row(A, h=999), row(A, amount=float("nan")),
])
def test_no_usable_bj(args, bad):
    (args["vipdoc"] / "bj/lday/bj920999.day").write_bytes(bad)
    with pytest.raises(bj.ref.Refused, match="coverage"):
        bj.build(**args)
    assert not args["output"].exists()
