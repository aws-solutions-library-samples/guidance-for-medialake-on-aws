"""Placement and retrieval requests: one in flight per representation — pure.

A **placement request** asks for one representation's bytes to sit in another storage
class (colder: tag + lifecycle rule; warmer: restore-then-copy). A **retrieval** asks
for an offline representation to be readable for a number of days. Both answer 202
before anything happens in S3, and both are *completed by the storage events the
connector Worker already turns into Location PATCHes*, so the request row never
records completion itself: it is derived when read, from the representation's
Locations.

The row is ``{rep}#TIER`` on the asset's ``REPSTATE`` partition. Its stored status is ``requested`` or ``failed``;
``completed`` and ``stalled`` are derived. A ``requested`` row older than
:data:`PLACEMENT_STALL_SECONDS` without completion reads as ``stalled`` and no longer
holds the slot: S3 applies lifecycle rules within about two days, so a request that
has not landed in three is visible as such rather than "in progress" forever. The
version-restore window (``restore_requests``, 5 minutes) is deliberately different —
a copy is immediate, a lifecycle rule is not — and the two constants stay separate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from domain.restore_requests import iso_before
from domain.storage_tier import (
    RetrievalTier,
    StorageTier,
    Tier,
    classify_location,
    storage_tier_for,
)

#: How long a ``requested`` placement or retrieval holds the representation's slot.
PLACEMENT_STALL_SECONDS = 72 * 3600

REQUESTED = "requested"
COMPLETED = "completed"
FAILED = "failed"
STALLED = "stalled"
#: The object was moved to a class that is neither the request's source nor its target
#: (a customer copy, another tool, a lifecycle rule of their own). The request can no
#: longer complete by its own means, so it must not hold the slot.
SUPERSEDED = "superseded"
#: A retrieval whose readable copy S3 has dropped (written by the expiry follow-up).
EXPIRED = "expired"

#: Location statuses whose bytes are the representation's current bytes.
_CURRENT_STATUSES = frozenset(
    {"available", "restore_initiated", "restore_completed", "restore_expired"}
)


class RequestKind(StrEnum):
    #: Change the storage class (colder or warmer).
    TIER = "tier"
    #: Make offline bytes readable for a while.
    RETRIEVE = "retrieve"


def current_locations(rep_id: str, locations: list[dict]) -> list[dict]:
    """The representation's Locations whose bytes are current (never superseded or gone)."""
    return [
        loc
        for loc in locations
        if loc.get("representation_id") == rep_id
        and str(loc.get("storage_status") or "available") in _CURRENT_STATUSES
    ]


def completed_by_locations(request: dict, locations: list[dict], *, now_iso: str) -> bool:
    """Whether the Locations say ``request`` has been carried out.

    A ``tier`` request completes when every current Location reports the target class
    (a representation's Locations are expected to move together: one key per component,
    one rule per class). A ``retrieve`` request completes when a Location reads as
    restored with an unexpired expiry. Nothing to judge from (no current Location)
    is not completion.
    """
    if not locations:
        return False
    kind = str(request.get("kind") or RequestKind.TIER)
    if kind == RequestKind.RETRIEVE:
        return any(
            classify_location(loc, now_iso=now_iso).tier is Tier.RESTORED for loc in locations
        )
    target = str(request.get("target_class") or "").upper()
    if not target:
        return False
    return all(str(loc.get("storage_class") or "STANDARD").upper() == target for loc in locations)


def superseded_by_locations(request: dict, locations: list[dict]) -> bool:
    """Whether the object was moved somewhere this ``tier`` request cannot account for.

    A placement that is still pending has its Locations in the class it started from
    (nothing has happened yet) or in the target (done, handled above). Any other class
    means someone else moved the bytes: waiting for the original change would hold the
    slot for the full stall window and refuse the user a retrieval of a file they need
    NOW. Found live: a queued move to STANDARD_IA, then the object was put in GLACIER by
    another tool, and a Retrieve was refused ``TIER_CHANGE_CONFLICT`` for three days.

    Only ``tier`` requests carrying their source class are judged; a request without one
    (rows written before the field existed) falls through to the stall window.
    """
    if str(request.get("kind") or RequestKind.TIER) != RequestKind.TIER or not locations:
        return False
    source = str(request.get("from_storage_class") or "").upper()
    target = str(request.get("target_class") or "").upper()
    if not source or not target:
        return False
    return all(
        str(loc.get("storage_class") or "STANDARD").upper() not in (source, target)
        for loc in locations
    )


@dataclass(frozen=True)
class RequestView:
    """What a client is told about a representation's placement or retrieval request."""

    status: str
    kind: str
    request_id: str
    requested_at: str
    requested_by: str = ""
    target_class: str | None = None
    retrieval_tier: str | None = None
    days: int | None = None
    retrieval_tier_downgraded: bool = False
    bulk_id: str | None = None
    error: str | None = None
    failed_at: str | None = None

    @property
    def in_flight(self) -> bool:
        return self.status == REQUESTED

    def as_dict(self) -> dict:
        out = {
            "status": self.status,
            "kind": self.kind,
            "request_id": self.request_id,
            "requested_at": self.requested_at,
            "requested_by": self.requested_by or None,
            "target_class": self.target_class,
            "target_tier": storage_tier_for(self.target_class).value if self.target_class else None,
            "retrieval_tier": self.retrieval_tier,
            "days": self.days,
            "retrieval_tier_downgraded": self.retrieval_tier_downgraded or None,
            "bulk_id": self.bulk_id,
            "error": self.error,
            "failed_at": self.failed_at,
        }
        return {k: v for k, v in out.items() if v is not None}


def request_view(
    request: dict | None, locations: list[dict], *, now_iso: str
) -> RequestView | None:
    """The effective state of ``request`` given the representation's current Locations."""
    if not request or not request.get("request_id"):
        return None
    base = {
        "kind": str(request.get("kind") or RequestKind.TIER),
        "request_id": str(request["request_id"]),
        "requested_at": str(request.get("requested_at") or ""),
        "requested_by": str(request.get("requested_by") or ""),
        "target_class": request.get("target_class"),
        "retrieval_tier": request.get("retrieval_tier"),
        "days": int(request["days"]) if request.get("days") is not None else None,
        "retrieval_tier_downgraded": bool(request.get("retrieval_tier_downgraded")),
        "bulk_id": request.get("bulk_id"),
    }
    if request.get("status") == FAILED:
        return RequestView(
            status=FAILED,
            error=str(request.get("error") or "") or None,
            failed_at=request.get("failed_at"),
            **base,
        )
    if request.get("status") == EXPIRED:
        return RequestView(status=EXPIRED, **base)
    # Completion is sticky once stamped. The Locations are re-read on every view, and
    # an object the customer, a lifecycle rule or another tool moved AGAIN after this
    # request completed would otherwise flip it back to ``requested``: the slot locks,
    # the next genuine request is answered from this finished one (``send=False``)
    # and the UI shows a move in flight that ended long ago. Found live: a warmer
    # placement completed, the object was copied to STANDARD_IA by hand, and the
    # second warmer request was deduped against the first and never sent.
    if request.get("completed_at") or completed_by_locations(request, locations, now_iso=now_iso):
        return RequestView(status=COMPLETED, **base)
    if superseded_by_locations(request, locations):
        return RequestView(status=SUPERSEDED, **base)
    if base["requested_at"] < iso_before(now_iso, PLACEMENT_STALL_SECONDS):
        return RequestView(status=STALLED, **base)
    return RequestView(status=REQUESTED, **base)


#: Slack past the last moment a retrieval pointer can still describe readable bytes.
USER_RETRIEVAL_GRACE_SECONDS = 24 * 3600


def user_retrieval_purge_at(requested_at: str, days: int | None) -> int:
    """When the user's pointer to a retrieval may expire (epoch seconds, DynamoDB TTL).

    A retrieval can wait up to the stall window before it completes and then stays
    readable for ``days``; past both (plus a day's grace) the card has nothing left to
    say, so the pointer goes by TTL instead of by a cleanup job.
    """
    started = datetime.fromisoformat(requested_at.replace("Z", "+00:00"))
    held = PLACEMENT_STALL_SECONDS + int(days or 0) * 86400 + USER_RETRIEVAL_GRACE_SECONDS
    return int(started.timestamp()) + held


class TierChangeConflictError(Exception):
    """Another placement or retrieval of this representation is in flight."""

    def __init__(self, view: RequestView) -> None:
        super().__init__(
            f"a {view.kind} request ({view.request_id}) is in progress on this representation "
            f"(requested {view.requested_at})"
        )
        self.view = view


@dataclass(frozen=True)
class Claim:
    """The outcome of claiming the representation's slot."""

    #: True when this call must send the command; False when an identical request is
    #: already in flight and this one is answered from it.
    send: bool
    request_id: str
    requested_at: str


def same_request(existing: RequestView, request: dict) -> bool:
    """Whether ``request`` asks for what ``existing`` already asks for."""
    if existing.kind != str(request.get("kind") or RequestKind.TIER):
        return False
    if existing.kind == RequestKind.TIER:
        return (existing.target_class or "").upper() == str(
            request.get("target_class") or ""
        ).upper()
    return True  # a second retrieval of the same bytes is the same wish, whatever the speed


def claim(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    request: dict,
    now_iso: str,
) -> Claim:
    """Claim the representation's slot for ``request``.

    ``request`` carries ``request_id``, ``kind``, ``requested_by`` and the kind's own
    fields (``target_class`` / ``retrieval_tier`` / ``days`` / ``bulk_id`` …).

    Returns ``Claim(send=True)`` when the slot was free (or held by a finished, failed
    or stalled request) and is now this request's. Returns ``Claim(send=False)`` for a
    duplicate: the same change is already in flight, so nothing is sent again. Raises
    :class:`TierChangeConflictError` when a different change holds the slot.
    """
    row = {**request, "status": REQUESTED, "requested_at": now_iso}
    stale_before = iso_before(now_iso, PLACEMENT_STALL_SECONDS)
    for _ in range(3):
        if repo.claim_placement_request(
            tenant_id, asset_id, rep_id, row, replace_requested_at=None, stale_before=stale_before
        ):
            return Claim(send=True, request_id=str(row["request_id"]), requested_at=now_iso)
        existing = repo.get_placement_request(tenant_id, asset_id, rep_id)
        view = request_view(
            existing,
            current_locations(rep_id, repo.list_locations(tenant_id, asset_id)),
            now_iso=now_iso,
        )
        if view is None or not view.in_flight:
            # Completed by its storage event (the stored status is still ``requested``),
            # or finished between the write and the read: replace exactly the row read.
            if existing is not None and repo.claim_placement_request(
                tenant_id,
                asset_id,
                rep_id,
                row,
                replace_requested_at=str(existing.get("requested_at") or ""),
                stale_before=stale_before,
            ):
                return Claim(send=True, request_id=str(row["request_id"]), requested_at=now_iso)
            continue
        if same_request(view, request):
            return Claim(send=False, request_id=view.request_id, requested_at=view.requested_at)
        raise TierChangeConflictError(view)
    existing = repo.get_placement_request(tenant_id, asset_id, rep_id) or {}
    raise TierChangeConflictError(
        RequestView(
            status=REQUESTED,
            kind=str(existing.get("kind") or RequestKind.TIER),
            request_id=str(existing.get("request_id") or ""),
            requested_at=str(existing.get("requested_at") or ""),
        )
    )


def mark_failed(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    request_id: str,
    error: str,
    now_iso: str,
) -> bool:
    """Record that ``request_id`` failed. False when no live request matched."""
    return repo.settle_placement_request(
        tenant_id,
        asset_id,
        rep_id,
        request_id=request_id,
        updates={"status": FAILED, "error": error or "UNKNOWN", "failed_at": now_iso},
    )


def mark_downgraded(repo, *, tenant_id: str, asset_id: str, rep_id: str, request_id: str) -> bool:
    """Record that S3 refused ``Expedited`` and the retrieval went on as ``Standard``."""
    return repo.settle_placement_request(
        tenant_id,
        asset_id,
        rep_id,
        request_id=request_id,
        updates={
            "retrieval_tier": RetrievalTier.STANDARD.value,
            "retrieval_tier_downgraded": True,
        },
    )


def representation_storage_tier(locations: list[dict], *, now_iso: str) -> StorageTier:
    """The coldest storage tier of a representation's current Locations."""
    rank = {StorageTier.OFFLINE: 0, StorageTier.NEARLINE: 1, StorageTier.ONLINE: 2}
    tiers = [classify_location(loc, now_iso=now_iso).storage_tier for loc in locations]
    if not tiers:
        return StorageTier.ONLINE
    return min(tiers, key=lambda t: rank[t])
