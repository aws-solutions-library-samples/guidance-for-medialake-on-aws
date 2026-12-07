"""Tests for the cold-tier direct-reference read."""

from __future__ import annotations

import pytest
from infra.cold_read import ColdReadError, resolve_cold_execution


class _Fetcher:
    def __init__(self, execution, steps):
        self._execution = execution
        self._steps = steps

    def fetch_execution(self, location):
        return self._execution

    def fetch_steps(self, location):
        return self._steps


def _pointer(tenant="t1", expected=None):
    p = {
        "tenant_id": tenant,
        "execution_id": "e1",
        "cold_location": {"tenant_id": tenant, "execution_id": "e1"},
    }
    if expected is not None:
        p["expected_step_count"] = expected
    return p


def test_no_pointer_returns_none():
    assert resolve_cold_execution("t1", "e1", cold_pointer=None, fetcher=_Fetcher({}, [])) is None


def test_resolves_complete_record():
    fetcher = _Fetcher({"execution_id": "e1", "status": "succeeded"}, [{"step_name": "s1"}])
    result = resolve_cold_execution("t1", "e1", cold_pointer=_pointer(expected=1), fetcher=fetcher)
    assert result is not None
    assert result.read_only is True
    assert result.complete is True
    assert result.partial is False
    assert result.to_dict()["_cold"] is True
    assert result.to_dict()["_read_only"] is True


def test_signals_partial_record():
    # Pointer expects 3 steps but only 1 archived so far → partial, not complete.
    fetcher = _Fetcher({"execution_id": "e1"}, [{"step_name": "s1"}])
    result = resolve_cold_execution("t1", "e1", cold_pointer=_pointer(expected=3), fetcher=fetcher)
    assert result.complete is False
    assert result.partial is True
    assert result.to_dict()["_complete"] is False


def test_tenant_mismatch_raises():
    fetcher = _Fetcher({"execution_id": "e1"}, [])
    # Caller tenant t1, but pointer belongs to t2 → defence-in-depth error.
    with pytest.raises(ColdReadError, match="tenant mismatch"):
        resolve_cold_execution("t1", "e1", cold_pointer=_pointer(tenant="t2"), fetcher=fetcher)


def test_missing_cold_record_raises():
    fetcher = _Fetcher(None, [])
    with pytest.raises(ColdReadError, match="not found"):
        resolve_cold_execution("t1", "e1", cold_pointer=_pointer(), fetcher=fetcher)


def test_no_expected_count_is_complete():
    fetcher = _Fetcher({"execution_id": "e1"}, [])
    result = resolve_cold_execution("t1", "e1", cold_pointer=_pointer(), fetcher=fetcher)
    assert result.complete is True
