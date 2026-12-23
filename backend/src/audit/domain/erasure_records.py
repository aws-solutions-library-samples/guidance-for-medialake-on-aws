"""Which audit rows outlive a tenant wipe, and what a kept row may still say.

The wipe keeps the tenant's deletion, erasure events and acks: they are the proof the wipe
happened, and the record of who deleted the tenant. A kept row holds no name, email or free
text. Its ``detail`` is cut to the fields below and any numeric counter; every other field
(names, emails, user ids, free text, whatever a producer added) is dropped.
``requested_by`` and ``performed_by`` stay only when they name the platform itself
(``system:...``); a person's id, name or email there is blanked to an empty string.
The ``activity`` block stays with its labels blanked: the actor is kept by its pseudonymous
id (``user:<sub>``), which is how the Activity log shows who acted.

Pure Python, no AWS imports.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

#: Detail types kept after a wipe.
KEPT_DETAIL_TYPES: tuple[str, ...] = (
    # The deletion itself: who deleted the tenant must outlive it (actor id only).
    "TenantDeleted",
    "TenantDeletionRequested",
    "TenantDataErased",
    "TenantErasureVerified",
)

#: Fields of a kept row's detail that carry no personal data.
_KEPT_FIELDS = frozenset(
    {
        "tenant_id",
        "tenant_generation",
        "event_id",
        "at",
        "erased_at",
        "correlation_id",
        "domain",
        "action",
        "records_deleted",
        "erasure_contract_version",
        "verified",
        "acked_domains",
        "missing_domains",
        "counts",
    }
)
#: Fields that name who acted: kept only when the actor is the platform.
_ACTOR_FIELDS = ("requested_by", "performed_by")
_SYSTEM_ACTOR_PREFIX = "system:"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def is_kept(detail_type: str) -> bool:
    return detail_type in KEPT_DETAIL_TYPES


def scrub_detail(detail: Any) -> dict[str, Any]:
    """The detail of a kept row with every personal field removed or blanked."""
    if not isinstance(detail, dict):
        return {}
    cleaned: dict[str, Any] = {k: v for k, v in detail.items() if k in _KEPT_FIELDS}
    # A domain's own counters (``items_deleted``, ``teams_deleted``, ...) differ per domain.
    # A number holds no name, email or id, so any numeric field is kept.
    cleaned.update({k: v for k, v in detail.items() if _is_number(v)})
    counts = cleaned.get("counts")
    if isinstance(counts, dict):
        # Totals only: a count is a number, never text.
        cleaned["counts"] = {str(k): v for k, v in counts.items() if _is_number(v)}
    elif "counts" in cleaned:
        del cleaned["counts"]
    for name in _ACTOR_FIELDS:
        if name in detail:
            actor = detail[name]
            cleaned[name] = (
                actor if isinstance(actor, str) and actor.startswith(_SYSTEM_ACTOR_PREFIX) else ""
            )
    activity = _scrub_activity(detail.get("activity"))
    if activity is not None:
        cleaned["activity"] = activity
    return cleaned


def _scrub_activity(activity: Any) -> dict[str, Any] | None:
    """A kept row's activity block with every label blanked.

    The Activity log lists the row by this block, so it must survive the wipe. It keeps
    the action, the resource type and id (the erased tenant), the severity, and the actor
    by id and type: a pseudonymous id of the platform operator or service that acted, never
    a name or an email. Labels are emit-time names and are blanked. ``None`` when absent or
    malformed.
    """
    if not isinstance(activity, dict):
        return None
    out: dict[str, Any] = {
        "action": str(activity.get("action") or ""),
        "severity": str(activity.get("severity") or ""),
    }
    resource = activity.get("resource")
    if isinstance(resource, dict):
        out["resource"] = {
            "type": str(resource.get("type") or ""),
            "id": str(resource.get("id") or ""),
            "label": "",
        }
    actor = activity.get("actor")
    if isinstance(actor, dict) and actor.get("id"):
        out["actor"] = {"id": str(actor["id"]), "type": str(actor.get("type") or ""), "label": ""}
    return out


#: The audit table's own record that a tenant's erasure has started. It sits in the
#: ``ERASURE#<tenant>`` partition next to the acks and is never deleted.
ERASURE_MARKER_SK = "STARTED"


def erasure_marker_key(tenant_id: str) -> dict[str, str]:
    """Table key of the tenant's erasure-started marker."""
    return {"PK": f"ERASURE#{tenant_id}", "SK": ERASURE_MARKER_SK}


def admit_after_erasure(detail_type: str, detail: Any) -> dict[str, Any] | None:
    """What an audit writer may still store for a tenant whose erasure has started.

    ``None`` for every event except the erasure events, which are stored scrubbed.
    """
    return scrub_detail(detail) if is_kept(detail_type) else None
