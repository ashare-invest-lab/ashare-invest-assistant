"""【虚构】当前卡候选信号离线逐规则核查。参数与表达式只从仓内卡文读取。"""
import sys

sys.dont_write_bytecode = True

import argparse
import copy
import hashlib
import re
import subprocess
from datetime import date
from importlib.util import find_spec
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
STRATEGIES = HERE.parent
ROOT = STRATEGIES.parents[1]
sys.path.insert(0, str(ROOT / "src/backend"))
from app.strategy.cards.dsl import Interpreter, parse

S01_IDS = "E1 E2 E3 E4 F1 F2 V1 C1 C2 I1 X1 X2 X3".split()
S02_IDS = "E1 E2 E3 F1 V1 C1 I1 X1 X1b X2 X3 X4".split()
MUTATIONS = (
    "s01-rule", "s01-age", "s02-rsi", "s02-stop",
    "s01-expr-e1", "s02-expr-e2", "s02-expr-x4",
)


def equal(actual, expected, where):
    if actual != expected:
        raise ValueError(f"{where}: got {actual!r}, expected {expected!r}")


def block(text, name):
    body, = re.findall(rf"^```yaml {name}\n(.*?)^```$", text, re.M | re.S)
    return yaml.safe_load(body)


def pullback(pack, tamper=None):
    text = (STRATEGIES / "cards/st_pullback_ma.md").read_text(encoding="utf-8")
    if tamper == "s01-expr-e1":
        text = text.replace('>= p.rs_min"', '>= p.rs_min - 0.001"')
    card, spec, validation = (block(text, k) for k in ("strategy-card", "strategy-spec", "validation"))
    for document in (card, spec):
        equal((document["key"], document["version_no"]), ("st_pullback_ma", 4), "S-01 identity")
    equal(pack["version"], spec["version_no"], "S-01 version")
    equal({k: row["default"] for k, row in spec["params_schema"].items()}, pack["defaults"], "S-01 defaults")
    equal([r["id"] for r in spec["rules"]], S01_IDS, "S-01 rules")
    for rule in spec["rules"]:
        key = rule["id"]
        equal(rule.get("expr"), pack["expressions"][key], f"S-01 strategy-spec {key} expression drift")
    cases = validation["fixtures"]
    equal([c["id"] for c in cases], [f"S01-FX{i}" for i in range(1, 11)], "S-01 fixtures")
    for case in cases:
        case["unknowns"] = pack["unknowns"].get(case["id"], [])
    extra = pack["extra"]
    base, = [c for c in cases if c["id"] == extra["base"]]
    extended = copy.deepcopy(base) | extra
    extended["features"] = base["features"] | extra["features"]
    for key, value in extra["last"].items():
        extended["series"][key][-1] = value
    cases.append(extended)
    return card, spec, cases


def rebound(pack, keys, tamper=None):
    name = "S-02_st_oversold_rebound.md"
    draft = (STRATEGIES / "T-R71" / name).read_text(encoding="utf-8")
    design = (STRATEGIES / "T-R16" / name).read_text(encoding="utf-8")
    section = draft.split("## 7. 规则清单\n")[1].split("## 8. 入场\n")[0].strip()
    equal(pack["draft"], "T-R71", "S-02 identity")
    equal(hashlib.sha256(section.encode()).hexdigest(), pack["rules_sha256"], "S-02 draft rules")
    params = {
        key: {"default": yaml.safe_load(value)}
        for key, value in re.findall(r"^\| (\w+) \| (?:float|int) \| ([\d.]+) \|", draft, re.M)
    }
    equal({k: row["default"] for k, row in params.items()}, pack["defaults"], "S-02 defaults")
    design_section = re.search(r"^## 7 规则[^\n]*\n(.*?)(?=^## |\Z)", design, re.M | re.S)
    if design_section is None:
        raise ValueError("S-02 T-R16 §7 missing rules: " + ", ".join(S02_IDS))
    design_rules = design_section[1]
    if tamper == "s02-expr-e2":
        design_rules = design_rules.replace("<= -p.drop_5d`", "<= -p.drop_5d + 0.001`")
    elif tamper == "s02-expr-x4":
        design_rules = design_rules.replace(">= p.max_hold`", ">= p.max_hold - 1`")
    rows = re.findall(r"^\| ([A-Z]\d+b?) \| ([a-z]+)[^|]* \| `([^`]+)` \|", design_rules, re.M)
    equal([row[0] for row in rows], S02_IDS, "S-02 T-R16 §7 rule IDs")
    rules = []
    for key, role, expr in rows:
        equal(expr, pack["expressions"][key], f"S-02 T-R16 §7 {key} expression drift")
        if key == "X1b":
            try:
                parse(expr, keys, set(params), role, "daily_close")
            except ValueError as exc:
                equal(str(exc), "dsl_unknown_symbol", "S-02 X1b")
                continue
            raise ValueError("X1b is now parseable: revisit the frozen structural-stop cases")
        rules.append({
            "id": key, "role": role, "expr": expr, "eval_time": "daily_close",
            "dimension": "sector_market" if key == "V1" else "technical",
        })
    # In-memory fixture harness for the draft's supported expressions.
    spec = {
        "params_schema": params,
        "rules": rules,
        "action_map": {"entry_all_core_pass": "buy", "held_hold": "hold", "exit": "sell", "else": "wait"},
    }
    cases = []
    for patch in pack["cases"]:
        base = copy.deepcopy(pack["inputs"])
        case = base | patch
        case.update(as_of="2026-10-30", security={"board": "main"})
        case["features"] = base["features"] | patch.get("features", {})
        case["series"] = base["series"] | patch.get("series", {})
        for key, series in patch.get("series", {}).items():
            if series is None:
                del case["series"][key]  # scalar-only source, no prior offsets
        for key, value in patch.get("last", {}).items():
            case["series"][key][-1] = value
        cases.append(case)
    equal([c["id"] for c in cases], ["S02-" + suffix for suffix in
          "ENTRY EQUAL MISSING VETO ENV-GAP SUSPENDED UP DOWN TP".split()], "S-02 fixtures")
    return {}, spec, cases


def check_rules(spec, cases, keys):
    params = {key: row["default"] for key, row in spec["params_schema"].items()}
    parsed = [(r, parse(r["expr"], keys, set(params), r["role"], r["eval_time"])) for r in spec["rules"]]
    covered = set()
    for case in cases:
        if not case["desc"].startswith("【虚构】"):
            raise ValueError(case["id"] + " missing synthetic label")
        context = case.get("ctx", {}) | case.get("plan", {})
        passed, unknowns = [], []
        for rule, tree in parsed:
            if not case.get("holding") and any(prefix in rule["expr"] for prefix in ("ctx.", "plan.")):
                continue
            engine = Interpreter(case["features"], case["series"], context, params)
            result = engine.evaluate(tree)
            if result is True:
                passed.append(rule["id"])
                covered.add(rule["id"])
            elif result is None:
                unknowns.append(rule["id"])
        equal(passed, case["expect"]["rule_ids_passed"], case["id"] + " true")
        equal(unknowns, case.get("unknowns", []), case["id"] + " null")
    equal(covered, {r["id"] for r, _ in parsed}, "rule positive coverage")


def check_outcomes(groups, keys):
    from app.config_files import MarketRulesConfig
    from app.strategy.cards.fixtures import calculate

    rules = MarketRulesConfig.model_validate(yaml.safe_load((ROOT / "config/market_rules.yaml").read_text()))
    for card, spec, cases in groups:
        for case in cases:
            actual = calculate(card, spec, features=case["features"], series=case["series"],
                               holding=case.get("holding", {}), context=case.get("ctx", {}) | case.get("plan", {}),
                               as_of=date.fromisoformat(case["as_of"]), security=case["security"],
                               market_rules=rules, feature_keys=keys)
            expected = case["expect"]
            for field in ("state", "action", "rule_ids_passed", "reason_codes", "reason_details"):
                equal(actual[field], expected.get(field, {}) if field == "reason_details" else expected[field],
                      case["id"] + " " + field)


def main():
    golden_path = HERE / "golden.yaml"
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--fixture", type=Path, default=golden_path)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--engine-python", help="本机已有后端依赖的 Python，补验状态及执行边界")
    mode.add_argument("--outcomes", action="store_true", help="在当前解释器内强制核对完整求值器输出")
    cli.add_argument("--tamper", choices=MUTATIONS, help="篡改内存中的单项，预期 exit 1")
    args = cli.parse_args()
    pack = yaml.safe_load(args.fixture.read_text(encoding="utf-8"))
    if args.fixture != golden_path:
        frozen = yaml.safe_load(golden_path.read_text(encoding="utf-8"))
        for card in ("s01", "s02"):
            pack[card]["expressions"] = frozen[card]["expressions"]
    registry = (STRATEGIES / "feature_spec.md").read_text(encoding="utf-8")
    keys = set(re.findall(r"^  - \{feature_key: (f\.\w+),", registry, re.M))
    one = pullback(pack["s01"], args.tamper)
    two = rebound(pack["s02"], keys, args.tamper)
    if args.tamper == "s01-rule":
        one[2][0]["expect"]["rule_ids_passed"].remove("E3")
    elif args.tamper == "s01-age":
        one[2][0]["features"]["f.list_days"] = 59
    elif args.tamper == "s02-rsi":
        two[2][0]["series"]["f.rsi14"][0] = 30
    elif args.tamper == "s02-stop":
        two[2][-1]["expect"]["rule_ids_passed"].remove("X2")
    for _, spec, cases in (one, two):
        check_rules(spec, cases, keys)
    backend = args.engine_python
    if not backend and not args.outcomes and find_spec("pydantic") is None:
        # The docs-check environment has PyYAML. Its optional sibling has the backend dependencies.
        sibling = Path(sys.prefix).with_name("codex-backend-venv") / Path(sys.executable).parent.name / Path(sys.executable).name
        if sibling.is_file():
            backend = str(sibling)
    if backend:
        flags = ["-O"] if sys.flags.optimize else []
        command = [backend, "-B", *flags, __file__, "--outcomes", "--fixture", str(args.fixture)]
        if args.tamper:
            command.extend(["--tamper", args.tamper])
        return subprocess.run(command, check=False).returncode
    check_outcomes((one, two), keys)
    print("业务状态、动作、阻断方向及原因一致（S-02 仅可执行子集）")
    print("S-01 v4: 11 例，13/13；S-02 T-R71: 9 例，11/12，X1b 拒绝 dsl_unknown_symbol")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, IndexError, ImportError, OSError, yaml.YAMLError) as exc:
        sys.exit(f"FAIL {exc}")
