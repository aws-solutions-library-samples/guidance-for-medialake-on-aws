"""The service-identity enforcement record: migrating until the migration says enforcing."""

from __future__ import annotations

from unittest.mock import MagicMock

from enforcement import ENFORCEMENT_KEY, EnforcementMode


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _table(*modes):
    """A table whose successive reads return each mode (None = no record)."""
    table = MagicMock()
    table.get_item.side_effect = [{"Item": {"mode": m}} if m else {} for m in modes]
    return table


def test_no_record_means_migrating():
    assert EnforcementMode(_table(None)).enforcing() is False


def test_the_record_is_read_by_its_key():
    table = _table("enforcing")
    EnforcementMode(table).enforcing()
    table.get_item.assert_called_once_with(Key=ENFORCEMENT_KEY)


def test_an_enforcing_record_enforces():
    assert EnforcementMode(_table("enforcing")).enforcing() is True


def test_a_read_error_fails_closed():
    table = MagicMock()
    table.get_item.side_effect = RuntimeError("boom")
    assert EnforcementMode(table).enforcing() is True


def test_no_table_enforces():
    assert EnforcementMode(None).enforcing() is True


def test_migrating_is_cached_briefly_then_reread():
    clock = _Clock()
    table = _table(None, "enforcing")
    mode = EnforcementMode(table, clock=clock)
    assert mode.enforcing() is False
    clock.now = 10
    assert mode.enforcing() is False
    assert table.get_item.call_count == 1
    clock.now = 31
    assert mode.enforcing() is True
    assert table.get_item.call_count == 2


def test_enforcing_is_final():
    clock = _Clock()
    table = _table("enforcing")
    mode = EnforcementMode(table, clock=clock)
    assert mode.enforcing() is True
    clock.now = 10_000
    assert mode.enforcing() is True
    assert table.get_item.call_count == 1
