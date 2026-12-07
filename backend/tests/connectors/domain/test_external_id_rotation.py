"""Connector External ID rotation with a grace window."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from connectors.domain.external_id_rotation import (
    DEFAULT_GRACE_HOURS,
    new_external_id,
    rotation_record,
)

_NOW = datetime(2026, 7, 9, 12, 0, 0, tzinfo=UTC)


def test_new_external_id_format():
    ext = new_external_id("tenant-1")
    assert ext.startswith("ml-ext-tenant-1-")
    assert len(ext.rsplit("-", 1)[1]) == 12


def test_rotation_retains_previous_with_24h_grace():
    rec = rotation_record(tenant_id="t1", current_external_id="ml-ext-t1-oldoldoldold", now=_NOW)
    # a fresh id is issued...
    assert rec["external_id"].startswith("ml-ext-t1-")
    assert rec["external_id"] != "ml-ext-t1-oldoldoldold"
    # ...while the previous stays valid for the grace window (default 24h) — no downtime.
    assert rec["previous_external_id"] == "ml-ext-t1-oldoldoldold"
    assert (
        rec["previous_external_id_expires_at"]
        == (_NOW + timedelta(hours=DEFAULT_GRACE_HOURS)).isoformat()
    )
    assert rec["external_id_rotated_at"] == _NOW.isoformat()


def test_rotation_honors_custom_grace_hours():
    rec = rotation_record(
        tenant_id="t1", current_external_id="ml-ext-t1-prev", now=_NOW, grace_hours=48
    )
    assert rec["previous_external_id_expires_at"] == (_NOW + timedelta(hours=48)).isoformat()


def test_first_rotation_has_no_previous():
    rec = rotation_record(tenant_id="t1", current_external_id=None, now=_NOW)
    assert rec["previous_external_id"] is None
    assert rec["previous_external_id_expires_at"] is None
    assert rec["external_id"].startswith("ml-ext-t1-")
