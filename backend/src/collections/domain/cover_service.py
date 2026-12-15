"""Cover use cases — pure Python, no AWS imports.

Design: ``openwiki/records/specs/collections-redesign/design.md`` (Cover).

Order of every write, and why:

1. Read the collection and decide ``edit`` with the one access rule. Nothing has been decoded,
   fetched or stored yet, and nothing has been tagged. (The old route stored the bytes first and
   tagged the live cover for deletion when the check then failed.)
2. Check the source: an asset through Assets, an upload's bytes through the image check.
3. Store the upload (content-addressed, so a retry writes the same object).
4. Write ``cover.<slot>`` on the row.
5. Only after the row update succeeded, tag the replaced upload key for reclamation, and only
   when no slot still references it.

A failure after step 3 leaves an object nothing references; it is tagged too, unless another
request made it live in the meantime.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from domain import cover as cv
from domain.access import Caller, can_edit, can_read
from domain.errors import CollectionNotFoundError, CollectionStateError, CollectionValidationError
from domain.models import Collection
from domain.ports import AssetChecker, CoverImageStore, CoverReclaimer
from domain.services import Resolved

from shared_utilities.exceptions import ForbiddenError, NotFoundError

logger = logging.getLogger(__name__)


class CoverRows(Protocol):
    """The part of ``infra.repositories.CollectionRepository`` the cover uses."""

    def get(self, collection_id: str, *, consistent: bool = True) -> Collection | None: ...

    def set_cover_slot(
        self, collection_id: str, slot: str, entry: dict[str, Any], *, updated_by: str
    ) -> tuple[Collection, dict[str, Any] | None]: ...


class Loader(Protocol):
    """``CollectionService.load``: the collection and the caller's access, or not found."""

    def load(self, caller: Caller, collection_id: str) -> Resolved: ...


def setter_of(ctx: Any) -> str:
    """``user:<id>`` for a person, ``service:<id>`` or ``api_key:<id>`` for a pipeline or key."""
    kind = getattr(ctx, "principal_type", "user") or "user"
    if kind in ("service", "api_key"):
        principal = getattr(ctx, "principal_id", "") or getattr(ctx, "user_id", "")
        return f"{kind}:{principal}"
    return f"user:{getattr(ctx, 'user_id', '')}"


class CoverService:
    """Cover commands and reads for one tenant."""

    def __init__(
        self,
        loader: Loader,
        rows: CoverRows,
        *,
        tenant_id: str,
        assets: AssetChecker,
        images: CoverImageStore,
        reclaimer: CoverReclaimer,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._loader = loader
        self._rows = rows
        self._tenant_id = tenant_id
        self._assets = assets
        self._images = images
        self._reclaimer = reclaimer
        self._clock = clock

    # --- helpers ---

    def _editable(self, caller: Caller, collection_id: str) -> Resolved:
        resolved = self._loader.load(caller, collection_id)
        if resolved.access.deleted:
            raise CollectionStateError("Collection is deleted", error_code="COLLECTION_DELETED")
        if not can_edit(resolved.access):
            raise ForbiddenError("Not allowed to edit this collection")
        return resolved

    def _now(self) -> str:
        return self._clock().isoformat().replace("+00:00", "Z")

    def _reclaim(self, keys: list[str]) -> None:
        if not keys:
            return
        try:
            self._reclaimer.reclaim(self._tenant_id, keys)
        except Exception:  # noqa: BLE001 - bookkeeping never fails the request
            logger.exception("Cover reclaim failed", extra={"keys": len(keys)})

    # --- writes ---

    def set_cover(
        self,
        caller: Caller,
        collection_id: str,
        slot: str,
        request: cv.CoverRequest,
        *,
        set_by: str,
    ) -> Resolved:
        """Set ``slot`` from an asset, an upload or the automatic choice.

        Raises ``CollectionNotFoundError`` when the caller cannot see the collection, 403 when
        they can see it and may not edit, and 409 when it is deleted: all before anything else.
        """
        resolved = self._editable(caller, collection_id)
        cv.validate_slot(slot)
        now = self._now()

        stored_key: str | None = None
        if request.source == cv.SOURCE_ASSET:
            assert request.asset_id is not None
            if not self._assets.exists(self._tenant_id, request.asset_id):
                raise CollectionValidationError(
                    "The asset does not exist", error_code="ASSET_NOT_FOUND", field="assetId"
                )
            entry = cv.asset_entry(
                request.asset_id, request.representation, set_by=set_by, set_at=now
            )
        elif request.source == cv.SOURCE_UPLOAD:
            assert request.image_base64 is not None
            data = cv.decode_image(request.image_base64)
            info = self._images.inspect(data)
            stored_key = self._images.put(self._tenant_id, collection_id, data, info)
            entry = cv.upload_entry(
                stored_key,
                credit=request.credit,
                content_type=info.content_type,
                width=info.width,
                height=info.height,
                size_bytes=info.size_bytes,
                set_by=set_by,
                set_at=now,
            )
        else:
            entry = cv.auto_entry(set_by=set_by, set_at=now)

        try:
            updated, previous = self._rows.set_cover_slot(
                collection_id, slot, entry, updated_by=caller.user_id
            )
        except Exception:
            if stored_key is not None:
                self._release_unreferenced(collection_id, stored_key)
            raise
        self._release_replaced(updated, previous)
        return Resolved(updated, resolved.access, resolved.ancestors)

    def reset_cover(
        self, caller: Caller, collection_id: str, slot: str, *, set_by: str
    ) -> Resolved:
        """Reset ``slot`` to the automatic cover."""
        return self.set_cover(
            caller, collection_id, slot, cv.CoverRequest(cv.SOURCE_AUTO), set_by=set_by
        )

    def _release_replaced(self, updated: Collection, previous: dict[str, Any] | None) -> None:
        """Tag the replaced upload, now that the row no longer references it."""
        if not previous or previous.get("source") != cv.SOURCE_UPLOAD or not previous.get("key"):
            return
        if previous["key"] in cv.upload_keys(updated.cover):
            return  # same bytes again, or another slot still shows it
        self._reclaim([previous["key"]])

    def _release_unreferenced(self, collection_id: str, key: str) -> None:
        """After a failed write: tag the new object unless the row references it now."""
        try:
            current = self._rows.get(collection_id)
        except Exception:  # noqa: BLE001 - leave the object; a later purge reclaims by prefix
            logger.exception("Cover cleanup could not read the collection")
            return
        if current is not None and key in cv.upload_keys(current.cover):
            return
        self._reclaim([key])

    # --- reads ---

    def credits(self, caller: Caller, collection_id: str) -> list[dict[str, Any]]:
        """Upload credits and asset references of the collection's slots."""
        resolved = self._loader.load(caller, collection_id)
        if not can_read(resolved.access):
            raise CollectionNotFoundError()
        return cv.credits_view(resolved.collection)

    def image_url(self, caller: Caller, collection_id: str, slot: str) -> str:
        """A short-lived URL for the upload in ``slot``, after a read check."""
        return self.image_url_with_expiry(caller, collection_id, slot)[0]

    def image_url_with_expiry(
        self, caller: Caller, collection_id: str, slot: str
    ) -> tuple[str, str]:
        """The short-lived URL and the instant (ISO 8601, UTC) after which it stops working."""
        resolved = self._loader.load(caller, collection_id)
        if not can_read(resolved.access):
            raise CollectionNotFoundError()
        cv.validate_slot(slot)
        entry = resolved.collection.cover.get(slot) or {}
        if entry.get("source") != cv.SOURCE_UPLOAD or not entry.get("key"):
            raise NotFoundError("The slot has no uploaded image")
        issued = self._clock()
        url = self._images.presign(entry["key"])
        expires = issued + timedelta(seconds=self._images.presign_seconds)
        return url, expires.isoformat().replace("+00:00", "Z")
