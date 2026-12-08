# ruff: noqa: S101
"""PGPORT isolation for the TB90 container helper with fake containers."""

import os
from contextlib import nullcontext

import pytest

from tests.backend.unit import test_ta91_a28_a32_t_t55 as ta91


@pytest.mark.parametrize("original_port", ["55431", None], ids=["set", "unset"])
@pytest.mark.parametrize(
    "failure", [None, "start", "body", "stop"], ids=["normal", "start", "body", "stop"]
)
def test_tb90_containers_restores_pgport(
    monkeypatch: pytest.MonkeyPatch, original_port: str | None, failure: str | None
) -> None:
    # Record the previous state even when PGPORT starts absent and the helper leaks it.
    monkeypatch.setenv("PGPORT", "55431")
    if original_port is None:
        monkeypatch.delenv("PGPORT")

    def fake_start() -> tuple[str, str]:
        assert os.environ["PGPORT"] == "5432"
        if failure == "start":
            raise RuntimeError("start")
        return "pg", "rd"

    def fake_stop(pg_id: str, rd_id: str) -> None:
        assert (pg_id, rd_id) == ("pg", "rd")
        assert os.environ["PGPORT"] == "5432"
        if failure == "stop":
            raise RuntimeError("stop")

    monkeypatch.setattr(ta91, "_docker_start_tb90", fake_start)
    monkeypatch.setattr(ta91, "_docker_stop", fake_stop)

    expected_exit = (
        nullcontext() if failure is None else pytest.raises(RuntimeError, match=f"^{failure}$")
    )
    with expected_exit, ta91._tb90_containers() as ids:
        assert ids == ("pg", "rd")
        assert os.environ["PGPORT"] == "5432"
        if failure == "body":
            raise RuntimeError("body")

    assert os.environ.get("PGPORT") == original_port
