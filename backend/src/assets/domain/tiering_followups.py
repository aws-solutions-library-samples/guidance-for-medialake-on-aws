"""What a Location storage change means for the representation's tiering request — pure.

The connector Worker turns S3 events into Location PATCHes; those PATCHes are the only
completion signal placement and retrieval requests have.
After the PATCH lands, :func:`followups_for` says which events to publish and whether a
warmer placement must now be copied (its restore has completed). The route and the
sweep both call it, so the two paths cannot disagree.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from domain.events import (
    ArchiveRetrievalCompleted,
    ArchiveRetrievalExpired,
    StorageTierChanged,
)
from domain.placement_requests import (
    COMPLETED,
    EXPIRED,
    REQUESTED,
    RequestKind,
    request_view,
)
from domain.storage_tier import storage_tier_for


@dataclass(frozen=True)
class Followups:
    """Side effects a Location change asks for."""

    events: list = field(default_factory=list)
    #: ``{"status": …}`` to SET on the request row (None = leave it).
    settle: dict | None = None
    #: Take the row off the open-requests index (it reached a terminal state).
    close: bool = False
    #: Re-send ``copy_class`` for a warmer placement whose restore just completed.
    resend_copy: bool = False


def followups_for(
    request: dict | None,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    rep_locations: list[dict],
    change: str,
    status: str | None,
    now_iso: str,
) -> Followups:
    """Decide the follow-ups for ``request`` after ``change`` landed on the representation.

    ``change`` is the PATCH discriminator (``storage-class`` / ``storage-status`` / …) and
    ``status`` the new storage status when it is a status change.
    """
    if not request or request.get("status") not in (None, REQUESTED):
        return Followups()
    view = request_view(request, rep_locations, now_iso=now_iso)
    if view is None:
        return Followups()
    kind = view.kind
    if kind == RequestKind.RETRIEVE:
        if change == "storage-status" and status == "restore_expired":
            return Followups(
                events=[
                    ArchiveRetrievalExpired(
                        asset_id=asset_id,
                        tenant_id=tenant_id,
                        representation_id=rep_id,
                        request_id=view.request_id,
                        storage_class=str(request.get("storage_class") or ""),
                        requested_by=view.requested_by,
                    )
                ],
                settle={"status": EXPIRED, "expired_at": now_iso},
                close=True,
            )
        if (
            change == "storage-status"
            and status == "restore_completed"
            and view.status == COMPLETED
        ):
            expiry = next(
                (loc.get("restore_expiry") for loc in rep_locations if loc.get("restore_expiry")),
                None,
            )
            return Followups(
                events=[
                    ArchiveRetrievalCompleted(
                        asset_id=asset_id,
                        tenant_id=tenant_id,
                        representation_id=rep_id,
                        request_id=view.request_id,
                        storage_class=str(request.get("storage_class") or ""),
                        restore_expiry=expiry,
                        requested_by=view.requested_by,
                    )
                ],
                settle={"completed_at": now_iso} if not request.get("completed_at") else None,
                close=True,
            )
        return Followups()
    # kind == tier
    if change == "storage-class" and view.status == COMPLETED:
        target = str(view.target_class or "")
        return Followups(
            events=[
                StorageTierChanged(
                    asset_id=asset_id,
                    tenant_id=tenant_id,
                    representation_id=rep_id,
                    request_id=view.request_id,
                    from_storage_class=str(request.get("from_storage_class") or ""),
                    storage_class=target,
                    storage_tier=storage_tier_for(target).value,
                    requested_by=view.requested_by,
                    bulk_id=view.bulk_id,
                )
            ],
            settle={"completed_at": now_iso} if not request.get("completed_at") else None,
            close=True,
        )
    if (
        change == "storage-status"
        and status == "restore_completed"
        and request.get("direction") == "warmer"
    ):
        return Followups(resend_copy=True)
    return Followups()
