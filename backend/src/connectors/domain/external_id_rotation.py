"""Connector External ID rotation with a grace window.

Rotation issues a fresh External ID while **retaining the previous one** as valid for a
grace window (default 24h), so an in-flight assume that still presents the old ID is not
broken — rotation without downtime. Pure record-building; no I/O. The dual-ID acceptance
during the window is enforced by the customer role's trust policy (the config-domain CF
template's ``sts:ExternalId`` condition); this module records the platform-side grace state.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

#: Default grace window during which the previous External ID remains valid.
DEFAULT_GRACE_HOURS = 24


def new_external_id(tenant_id: str) -> str:
    """Generate a fresh External ID: ``ml-ext-{tenantId}-{random}`` (matches enablement)."""
    return f"ml-ext-{tenant_id}-{uuid.uuid4().hex[:12]}"


def rotation_record(
    *,
    tenant_id: str,
    current_external_id: str | None,
    now: datetime,
    grace_hours: int = DEFAULT_GRACE_HOURS,
) -> dict[str, Any]:
    """Build the persisted rotation record.

    The new ``external_id`` becomes current; ``previous_external_id`` retains the outgoing id
    and stays valid until ``previous_external_id_expires_at`` (``now + grace_hours``). On the
    first rotation (no current id) the previous fields are ``None``.
    """
    has_previous = bool(current_external_id)
    return {
        "external_id": new_external_id(tenant_id),
        "previous_external_id": current_external_id if has_previous else None,
        "previous_external_id_expires_at": (
            (now + timedelta(hours=grace_hours)).isoformat() if has_previous else None
        ),
        "external_id_rotated_at": now.isoformat(),
    }
