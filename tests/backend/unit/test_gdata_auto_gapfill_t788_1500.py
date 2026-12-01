"""收集 t788 夹具的取数时间窗口自检。仅使用虚构样例，无外部 IO。"""

import datetime as dt

import pytest

from tests.backend.unit import gdata_auto_gapfill_t788_1113_fixtures as fixture


def _set_fetched_at(monkeypatch: pytest.MonkeyPatch, hour: int, minute: int) -> None:
    stamp = dt.datetime(2026, 11, 13, hour, minute, tzinfo=fixture.BEIJING)
    monkeypatch.setattr(fixture, "FETCHED_AT", stamp)
    monkeypatch.setattr(fixture, "FETCHED_AT_MST", stamp.astimezone(fixture.MST))


def test_current_fixture_fetched_at_passes_self_check() -> None:
    fixture.assert_fetched_before_snapshot()


def test_fetched_at_beijing_1500_is_included(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fetched_at(monkeypatch, 15, 0)
    fixture.assert_fetched_before_snapshot()


def test_fetched_at_beijing_1459_fails_lower_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fetched_at(monkeypatch, 14, 59)
    with pytest.raises(AssertionError):
        fixture.assert_fetched_before_snapshot()


def test_fetched_at_at_snapshot_1710_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fetched_at(monkeypatch, 17, 10)
    with pytest.raises(AssertionError):
        fixture.assert_fetched_before_snapshot()


def test_fetched_at_after_snapshot_1711_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fetched_at(monkeypatch, 17, 11)
    with pytest.raises(AssertionError):
        fixture.assert_fetched_before_snapshot()
