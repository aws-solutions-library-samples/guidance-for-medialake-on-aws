"""Configurable authorization-decision severity + emission threshold."""

from __future__ import annotations

import importlib

import pytest

import severity_policy as sp


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    monkeypatch.delenv("AUDIT_SEVERITY_OVERRIDES", raising=False)
    monkeypatch.delenv("AUDIT_MIN_SEVERITY", raising=False)
    yield


# --- default severity mapping (original behavior preserved) ------------


def test_deny_is_at_least_warning():
    assert sp.compute_severity(True, "assets:read") == sp.SEVERITY_WARNING


def test_sensitive_permit_is_warning():
    assert sp.compute_severity(False, "assets:delete") == sp.SEVERITY_WARNING
    assert sp.compute_severity(False, "tenants:manage") == sp.SEVERITY_WARNING


def test_ordinary_permit_is_info():
    assert sp.compute_severity(False, "assets:read") == sp.SEVERITY_INFO
    assert sp.compute_severity(False, "me:list") == sp.SEVERITY_INFO


# --- configurable overrides (AC #1) ----------------------------------------


def test_override_raises_permit_severity(monkeypatch):
    monkeypatch.setenv("AUDIT_SEVERITY_OVERRIDES", '{"export": "critical"}')
    assert sp.compute_severity(False, "assets:export") == sp.SEVERITY_CRITICAL


def test_override_can_lower_a_sensitive_permit(monkeypatch):
    # An operator may downgrade a normally-sensitive verb's PERMIT.
    monkeypatch.setenv("AUDIT_SEVERITY_OVERRIDES", '{"create": "info"}')
    assert sp.compute_severity(False, "collections:create") == sp.SEVERITY_INFO


def test_override_never_lowers_a_deny_below_warning(monkeypatch):
    # A deny is always audit-relevant; an override can only RAISE it.
    monkeypatch.setenv("AUDIT_SEVERITY_OVERRIDES", '{"read": "info"}')
    assert sp.compute_severity(True, "assets:read") == sp.SEVERITY_WARNING
    monkeypatch.setenv("AUDIT_SEVERITY_OVERRIDES", '{"read": "critical"}')
    assert sp.compute_severity(True, "assets:read") == sp.SEVERITY_CRITICAL


def test_malformed_overrides_ignored(monkeypatch):
    monkeypatch.setenv("AUDIT_SEVERITY_OVERRIDES", "not-json")
    assert sp.compute_severity(False, "assets:read") == sp.SEVERITY_INFO


# --- emission threshold (AC #2 — retained/surfaced adjusts) ----------------


def test_default_min_severity_emits_everything():
    assert sp.min_severity() == sp.SEVERITY_INFO
    assert sp.should_emit(sp.SEVERITY_INFO) is True
    assert sp.should_emit(sp.SEVERITY_WARNING) is True
    assert sp.should_emit(sp.SEVERITY_CRITICAL) is True


def test_raising_min_severity_drops_info(monkeypatch):
    monkeypatch.setenv("AUDIT_MIN_SEVERITY", "warning")
    assert sp.should_emit(sp.SEVERITY_INFO) is False  # routine read permit dropped
    assert sp.should_emit(sp.SEVERITY_WARNING) is True
    assert sp.should_emit(sp.SEVERITY_CRITICAL) is True


def test_critical_floor_keeps_only_critical(monkeypatch):
    monkeypatch.setenv("AUDIT_MIN_SEVERITY", "critical")
    assert sp.should_emit(sp.SEVERITY_INFO) is False
    assert sp.should_emit(sp.SEVERITY_WARNING) is False
    assert sp.should_emit(sp.SEVERITY_CRITICAL) is True


def test_unknown_min_severity_defaults_to_info(monkeypatch):
    monkeypatch.setenv("AUDIT_MIN_SEVERITY", "bogus")
    assert sp.min_severity() == sp.SEVERITY_INFO


def test_module_reimport_is_side_effect_free():
    # No module-level AWS SDK / env capture — safe to reimport.
    importlib.reload(sp)
