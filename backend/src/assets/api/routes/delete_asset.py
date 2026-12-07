"""Bulk trash — ``POST /assets/bulk/trash``.

Body ``{"items": [{"assetId", "expectedRev"}, ...], "reason"?}`` (up to 500 items). Each
item runs the same per-asset command as ``POST /assets/<id>/trash``
(:func:`domain.services.move_to_trash` with that item's ``expectedRev``), and the route
reports every item's outcome in request order. The single-asset command lives in
``manage_lifecycle``; ``DELETE /assets/<id>`` and ``POST /assets/bulk/delete`` were
replaced by these explicit trash commands.

**Why a trash was refused travels as data, not just prose.** Every refusal carries a
machine ``code`` — ``NOT_FOUND``, ``INVALID_STATE`` (with the asset's current
``status``) or ``REVISION_CONFLICT`` — beside the English ``message``, so a client can
explain the refusal in the user's language.

Gated on ``assets:delete`` by the custom authorizer. Every read and write is keyed by
``ctx.tenant_id``, so an id belonging to another tenant is simply not found.
"""

import contextvars
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal

from domain.lifecycle import LifecycleRefused, RevisionConflict
from domain.services import AssetNotFoundForTrash, move_to_trash
from handler import app, logger, tracer
from infra.event_outbox import publish_committed
from infra.repositories import AssetRepository
from pydantic import Field, field_validator

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

#: Most ids one bulk request may name — what one "Delete selected" press can carry.
#:
#: Bounded by TIME, not by the id count itself: API Gateway gives a request 29 seconds,
#: and each id costs a read, a conditional write and an event publish. Run in parallel
#: (``_BULK_WORKERS``) 500 ids fit comfortably; and if a slow dependency makes them not
#: fit, ``_BULK_TIME_BUDGET_SECONDS`` stops starting new ones and reports the rest as
#: ``notAttempted`` for the client to resubmit, instead of the gateway timing out with
#: an unknown subset deleted.
MAX_BULK_DELETE = 500

#: Parallel deletes per bulk request. Each one is three short I/O round trips, so threads
#: overlap the waiting; the bound keeps one request from monopolising the table's write
#: capacity. Same width the list route already uses against this repository.
_BULK_WORKERS = 8

#: Wall-clock budget for STARTING deletes in one bulk request, well inside API Gateway's
#: 29s integration timeout so the response (and the ids not attempted) always arrives.
_BULK_TIME_BUDGET_SECONDS = 20.0

#: Longest accepted asset id; real ids are far shorter. Bounds what a 400 can echo.
_MAX_ASSET_ID_LENGTH = 128

#: Machine codes for a refused delete — shared by the single route's envelope and the
#: bulk results, so a client reads one vocabulary for both.
CODE_NOT_FOUND = "NOT_FOUND"
CODE_NOT_DELETABLE = "INVALID_STATE"
CODE_REVISION_CONFLICT = "REVISION_CONFLICT"
CODE_NOT_ATTEMPTED = "NOT_ATTEMPTED"
CODE_INTERNAL = "INTERNAL_ERROR"

Result = Literal["deleted", "notFound", "rejected", "notAttempted"]


@dataclass(frozen=True)
class _Outcome:
    asset_id: str
    result: Result
    code: str | None = None
    status: str | None = None
    scheduled_purge_at: int | None = None
    message: str | None = None

    def as_result(self) -> dict:
        out: dict = {"assetId": self.asset_id, "result": self.result}
        for key, value in (
            ("code", self.code),
            ("status", self.status),
            ("scheduledPurgeAt", self.scheduled_purge_at),
            ("message", self.message),
        ):
            if value is not None:
                out[key] = value
        return out


def _trash_one(
    tenant_id: str, user_id: str, asset_id: str, expected_rev: int, reason: str | None
) -> _Outcome:
    """Move one asset to trash and publish its events. Never raises for a domain refusal."""
    try:
        result = move_to_trash(
            _repository, tenant_id, asset_id, user_id, reason=reason, expected_rev=expected_rev
        )
    except AssetNotFoundForTrash as exc:
        return _Outcome(asset_id, "notFound", code=CODE_NOT_FOUND, message=str(exc))
    except RevisionConflict as exc:
        return _Outcome(asset_id, "rejected", code=CODE_REVISION_CONFLICT, message=str(exc))
    except LifecycleRefused as exc:
        return _Outcome(
            asset_id, "rejected", code=CODE_NOT_DELETABLE, status=exc.state, message=str(exc)
        )
    publish_committed(result)
    purge_after = (result.core.get("lifecycle") or {}).get("purge_after")
    return _Outcome(
        asset_id,
        "deleted",
        status=result.core.get("status"),
        scheduled_purge_at=int(purge_after) if purge_after is not None else None,
    )


class BulkTrashItem(BaseRequest):
    asset_id: str = Field(min_length=1, max_length=_MAX_ASSET_ID_LENGTH)
    expected_rev: int = Field(ge=0)

    @field_validator("asset_id")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("assetId must be non-empty")
        return value


class BulkTrashAssetsRequest(BaseRequest):
    """Body of ``POST /assets/bulk/trash``."""

    items: list[BulkTrashItem] = Field(min_length=1, max_length=MAX_BULK_DELETE)
    reason: str | None = Field(default=None, max_length=500)

    @field_validator("items")
    @classmethod
    def _unique(cls, value: list[BulkTrashItem]) -> list[BulkTrashItem]:
        # Order-preserving de-duplication by asset id: naming an id twice trashes it
        # once and reports it once.
        seen: dict[str, BulkTrashItem] = {}
        for item in value:
            seen.setdefault(item.asset_id, item)
        return list(seen.values())


@app.post("/assets/bulk/trash")
@tracer.capture_method
def bulk_trash_assets():
    """Soft-delete many assets; report each one's outcome, in request order.

    Partial success is the normal case, not an error: one quarantined asset must not block
    deleting the other 499. So the route answers 200 with per-asset ``results`` (each with
    a ``code`` when it did not delete) and the totals. ``notAttempted`` ids — the time
    budget ran out before they started — were not touched and are safe to resubmit.
    """
    ctx = get_current_context()
    body = parse_request_body(app, BulkTrashAssetsRequest)
    deadline = time.monotonic() + _BULK_TIME_BUDGET_SECONDS

    def _one(item: BulkTrashItem) -> _Outcome:
        asset_id = item.asset_id
        if time.monotonic() > deadline:
            return _Outcome(
                asset_id,
                "notAttempted",
                code=CODE_NOT_ATTEMPTED,
                message="time budget exhausted before this asset was attempted; resubmit it",
            )
        try:
            return _trash_one(ctx.tenant_id, ctx.user_id, asset_id, item.expected_rev, body.reason)
        except Exception:  # noqa: BLE001 — one asset's infra failure must not hide the rest
            logger.exception("bulk delete: asset failed", extra={"asset_id": asset_id})
            return _Outcome(asset_id, "rejected", code=CODE_INTERNAL, message="internal error")

    # Each task runs in a COPY of the request's context: recording an event stamps the
    # correlation id and actor from contextvars, which a worker thread would not otherwise
    # inherit — the events would lose their audit trail. One copy per task, because a
    # Context cannot be entered by two threads at once.
    with ThreadPoolExecutor(
        max_workers=min(_BULK_WORKERS, len(body.items)), thread_name_prefix="bulk-trash"
    ) as pool:
        futures = [pool.submit(contextvars.copy_context().run, _one, item) for item in body.items]
        outcomes = [f.result() for f in futures]

    deleted = sum(1 for o in outcomes if o.result == "deleted")
    not_attempted = sum(1 for o in outcomes if o.result == "notAttempted")
    return json_response(
        data={
            "deleted": deleted,
            "failed": len(outcomes) - deleted - not_attempted,
            "notAttempted": not_attempted,
            "results": [o.as_result() for o in outcomes],
        }
    )
