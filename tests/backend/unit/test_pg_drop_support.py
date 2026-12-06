"""Retry behavior with a fake admin connection and clock."""

# ruff: noqa: S101
from unittest.mock import Mock, call

import psycopg
import pytest

from tests.backend import pg_drop_support


def test_drop_succeeds_after_three_object_in_use_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    admin = Mock(spec=psycopg.Connection)
    sleep = Mock()
    monkeypatch.setattr(pg_drop_support, "sleep", sleep)
    admin.execute.side_effect = [psycopg.errors.ObjectInUse()] * 3 + [None]

    pg_drop_support.drop_database(admin, 'fixture_"synthetic')

    assert admin.execute.call_count == 4
    for invocation in admin.execute.call_args_list:
        (statement,) = invocation.args
        assert statement.as_string() == 'DROP DATABASE "fixture_""synthetic" WITH (FORCE)'
    assert sleep.call_args_list == [call(1.0)] * 3


def test_drop_reraises_the_last_object_in_use_error(monkeypatch: pytest.MonkeyPatch) -> None:
    admin = Mock(spec=psycopg.Connection)
    sleep = Mock()
    monkeypatch.setattr(pg_drop_support, "sleep", sleep)
    last = psycopg.errors.ObjectInUse("fourth attempt")
    admin.execute.side_effect = [psycopg.errors.ObjectInUse()] * 3 + [last]

    with pytest.raises(psycopg.errors.ObjectInUse) as caught:
        pg_drop_support.drop_database(admin, "fixture_synthetic")

    assert caught.value is last
    assert admin.execute.call_count == 4
    assert sleep.call_args_list == [call(1.0)] * 3


def test_drop_does_not_retry_other_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    admin = Mock(spec=psycopg.Connection)
    sleep = Mock()
    monkeypatch.setattr(pg_drop_support, "sleep", sleep)
    denied = psycopg.errors.InsufficientPrivilege()
    admin.execute.side_effect = denied

    with pytest.raises(psycopg.errors.InsufficientPrivilege) as caught:
        pg_drop_support.drop_database(admin, "fixture_synthetic")

    assert caught.value is denied
    admin.execute.assert_called_once()
    sleep.assert_not_called()
