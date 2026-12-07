"""Restore requests: one in flight per representation.

A restore answers 202 before anything happens: the connector Worker copies the
object version back, and the storage event it produces registers the copy as a new
version. Without a record of the request, a double-click or a retry sent two copies,
and retention then pruned two older versions to make room for them. A failed copy
(``AssetVersionRestoreFailed``) was invisible to the person who asked.

The request is one row per representation (``{rep}#RESTORE`` on the asset's ``REPSTATE`` partition). Its stored status
is ``requested`` or ``failed``; whether a ``requested`` restore has completed is
derived when it is read, from the version rows: a version stamped ``restored_from``
the requested version and registered at or after the request completed it. That
keeps the registration path free of a second write, and a copy stamped late (its
hash attached afterwards) completes the request the moment the stamp lands.

A ``requested`` row older than :data:`RESTORE_REQUEST_WINDOW_SECONDS` no longer holds
the slot (``expired``): a copy that neither registered nor reported a failure in that
time must not block the representation forever.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

#: How long a ``requested`` restore holds the representation's slot.
RESTORE_REQUEST_WINDOW_SECONDS = 300

REQUESTED = "requested"
COMPLETED = "completed"
FAILED = "failed"
EXPIRED = "expired"


def iso_before(now_iso: str, seconds: int) -> str:
    """``now_iso`` minus ``seconds``, in the same ``utc_iso`` format (lexically ordered)."""
    now = datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
    return (now - timedelta(seconds=seconds)).astimezone(UTC).isoformat().replace("+00:00", "Z")


def completing_version(
    request: dict, versions: list[dict], current: dict | None = None
) -> dict | None:
    """The version row that completed ``request``, or ``None``.

    A version restored from the requested version and registered at or after the
    request. Registered earlier means an older restore of the same version.

    ``current`` (the representation's META) covers a copy of bytes that are already
    current: ingest records it only as the same bytes seen again (``last_seen_at``),
    with no new version. When the requested version's hash is the current one's and
    the bytes were seen again after the request, the current version is the result.
    """
    requested_at = str(request.get("requested_at") or "")
    for row in versions:
        if row.get("restored_from") != request.get("version_id"):
            continue
        if str(row.get("created_at") or "") >= requested_at:
            return row
    # The copy arrives without a hash and is matched to its source when the hash is
    # attached later. At the retention limit, registering the copy can prune the source
    # first (restoring the oldest version), so nothing is left to match and the copy is
    # never stamped `restored_from`. The request records the source's hash, so a
    # version with those bytes registered after the request completes it anyway.
    wanted = request.get("content_hash")
    if wanted:
        for row in versions:
            if (
                row.get("version_id") != request.get("version_id")
                and row.get("content_hash") == wanted
                and str(row.get("created_at") or "") >= requested_at
            ):
                return row
    if current:
        target = next(
            (r for r in versions if r.get("version_id") == request.get("version_id")), None
        )
        now_row = next(
            (r for r in versions if r.get("version_id") == current.get("current_version_id")), None
        )
        target_hash = (target or {}).get("content_hash")
        if (
            target_hash
            and now_row is not None
            and target_hash == now_row.get("content_hash")
            and str(current.get("last_seen_at") or "") >= requested_at
        ):
            return now_row
    return None


@dataclass(frozen=True)
class RequestView:
    """What a client is told about a representation's restore request."""

    status: str
    version_id: str
    requested_at: str
    result_version_id: str | None = None
    error: str | None = None
    failed_at: str | None = None

    @property
    def in_flight(self) -> bool:
        return self.status == REQUESTED

    def as_dict(self) -> dict:
        out = {
            "status": self.status,
            "version_id": self.version_id,
            "requested_at": self.requested_at,
            "result_version_id": self.result_version_id,
            "error": self.error,
            "failed_at": self.failed_at,
        }
        return {k: v for k, v in out.items() if v is not None}


def request_view(
    request: dict | None,
    versions: list[dict],
    *,
    now_iso: str,
    current: dict | None = None,
) -> RequestView | None:
    """The effective state of ``request`` given the version rows (and the representation's
    META, ``current``), at ``now_iso``."""
    if not request or not request.get("version_id"):
        return None
    base = {
        "version_id": str(request["version_id"]),
        "requested_at": str(request.get("requested_at") or ""),
    }
    status = request.get("status")
    if status == FAILED:
        return RequestView(
            status=FAILED,
            error=str(request.get("error") or "") or None,
            failed_at=request.get("failed_at"),
            **base,
        )
    done = completing_version(request, versions, current)
    if done is not None:
        return RequestView(status=COMPLETED, result_version_id=done.get("version_id"), **base)
    if base["requested_at"] < iso_before(now_iso, RESTORE_REQUEST_WINDOW_SECONDS):
        return RequestView(status=EXPIRED, **base)
    return RequestView(status=REQUESTED, **base)


class RestoreInProgressError(Exception):
    """Another version of this representation is being restored."""

    def __init__(self, view: RequestView) -> None:
        super().__init__(
            f"a restore of version {view.version_id} is in progress (requested {view.requested_at})"
        )
        self.view = view


@dataclass(frozen=True)
class Claim:
    """The outcome of claiming the restore slot."""

    #: True when this call must send the copy; False when an identical request is
    #: already in flight and this one is answered from it.
    send: bool
    requested_at: str


def claim(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    version_id: str,
    object_version_id: str,
    connector_id: str,
    user_id: str,
    now_iso: str,
    content_hash: str | None = None,
) -> Claim:
    """Claim the representation's restore slot for ``version_id``.

    Returns ``Claim(send=True)`` when the slot was free (or held by a finished, failed
    or expired request) and is now this request's. Returns ``Claim(send=False)`` for a
    duplicate: the same version is already being restored, so nothing is copied again.
    Raises :class:`RestoreInProgressError` when a different version holds the slot.
    """
    request = {
        "status": REQUESTED,
        "version_id": version_id,
        "object_version_id": object_version_id,
        "connector_id": connector_id,
        "requested_at": now_iso,
        "requested_by": user_id,
        # The source's bytes, so the copy can complete the request by hash (see
        # `completing_version`).
        "content_hash": content_hash,
    }
    stale_before = iso_before(now_iso, RESTORE_REQUEST_WINDOW_SECONDS)
    for _ in range(3):
        if repo.claim_restore_request(
            tenant_id,
            asset_id,
            rep_id,
            request,
            replace_requested_at=None,
            stale_before=stale_before,
        ):
            return Claim(send=True, requested_at=now_iso)
        existing = repo.get_restore_request(tenant_id, asset_id, rep_id)
        view = request_view(
            existing,
            repo.list_representation_versions(tenant_id, asset_id, rep_id),
            now_iso=now_iso,
            current=repo.get_representation(tenant_id, asset_id, rep_id),
        )
        if view is None or not view.in_flight:
            # Completed by its copy (the stored status is still ``requested``), or
            # finished between the write and the read: replace exactly the row read.
            if existing is not None and repo.claim_restore_request(
                tenant_id,
                asset_id,
                rep_id,
                request,
                replace_requested_at=str(existing.get("requested_at") or ""),
                stale_before=stale_before,
            ):
                return Claim(send=True, requested_at=now_iso)
            continue
        if view.version_id == version_id:
            return Claim(send=False, requested_at=view.requested_at)
        raise RestoreInProgressError(view)
    # Three lost races in a row: someone else is restoring right now.
    existing = repo.get_restore_request(tenant_id, asset_id, rep_id) or {}
    raise RestoreInProgressError(
        RequestView(
            status=REQUESTED,
            version_id=str(existing.get("version_id") or ""),
            requested_at=str(existing.get("requested_at") or ""),
        )
    )


def mark_failed(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    version_id: str,
    object_version_id: str | None,
    error: str,
    now_iso: str,
    connector_id: str | None = None,
) -> bool:
    """Record that the copy for ``version_id`` failed. False when no live request matched."""
    return repo.settle_restore_request(
        tenant_id,
        asset_id,
        rep_id,
        version_id=version_id,
        object_version_id=object_version_id,
        connector_id=connector_id,
        updates={"status": FAILED, "error": error or "UNKNOWN", "failed_at": now_iso},
    )
