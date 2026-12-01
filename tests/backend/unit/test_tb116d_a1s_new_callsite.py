"""Run A1s S5 against source fixtures without importing the scanned modules."""

# ruff: noqa: S101
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

from selfchecks import test_tb116d_a1s_static as a1s

DAILY_LISTS = "app/ingest/daily_lists.py"
NEW_MODULE = "app/ingest/new_callsite.py"


def _s5_hits(root: Path, relative: str, source: str) -> Counter[str]:
    # tmp_path can outlive the test, so remove the synthetic module explicitly.
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    try:
        return Counter(
            detail
            for rule, path, _, detail in a1s.scan_tree(root)
            if rule in {"S5", "PARSE"} and path == relative
        )
    finally:
        target.unlink()


def _wrapped_call(function: str) -> str:
    # Match the reviewed AST pair so only the module or function changes.
    return (
        f"def {function}(upstream):\n"
        "    get_kwargs = {}\n"
        "    try:\n"
        "        if upstream is not None:\n"
        '            get_kwargs["transport"] = upstream\n'
        "        result = mairui_get(**get_kwargs)\n"
        "    finally:\n"
        "        pass\n"
        "    return result\n"
    )


def test_s5_blocks_direct_transport_in_new_module(tmp_path: Path) -> None:
    source = "def new_fetch(sender):\n    return mairui_get(transport=sender)\n"
    assert _s5_hits(tmp_path, NEW_MODULE, source) == Counter(transport_kw=1)


def test_s5_blocks_wrapped_transport_in_new_module(tmp_path: Path) -> None:
    assert _s5_hits(tmp_path, NEW_MODULE, _wrapped_call("process")) == Counter(
        mairui_get_kwargs=1, transport_key=1
    )


def test_s5_blocks_wrapped_transport_in_new_daily_lists_function(
    tmp_path: Path,
) -> None:
    assert _s5_hits(tmp_path, DAILY_LISTS, _wrapped_call("new_fetch")) == Counter(
        mairui_get_kwargs=1, transport_key=1
    )


def test_s5_allows_relocated_registered_daily_lists_process(tmp_path: Path) -> None:
    tree = ast.parse((a1s.BACKEND / DAILY_LISTS).read_text(encoding="utf-8"))
    process = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "process"
    )
    assert _s5_hits(tmp_path, DAILY_LISTS, ast.unparse(process)) == Counter()
