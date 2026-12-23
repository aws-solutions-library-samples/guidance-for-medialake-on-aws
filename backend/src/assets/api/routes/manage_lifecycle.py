"""Asset lifecycle commands: archive, unarchive, trash, restore and holds.

* ``POST /assets/<asset_id>/archive``    ``{expectedRev, reason?}``   — ``assets:update``
* ``POST /assets/<asset_id>/unarchive``  ``{expectedRev}``            — ``assets:update``
* ``POST /assets/<asset_id>/trash``      ``{expectedRev, reason?}``   — ``assets:delete``
* ``POST /assets/<asset_id>/restore``    ``{expectedRev}``            — ``assets:delete``
* ``GET  /assets/<asset_id>/holds``                                   — ``assets:read``
* ``POST /assets/<asset_id>/holds``      ``{holdId, kind, reason, reference?, expectedRev}``
                                                                       — ``assets:hold``
* ``POST /assets/<asset_id>/holds/<hold_id>/release`` ``{expectedRev}`` — ``assets:hold``;
  a service caller is 403 ``HOLD_RELEASE_HUMAN_ONLY`` (pipelines place holds only)

Every command names the ``rev`` the caller read: missing → 400, stale → 409
``REVISION_CONFLICT`` (re-read and retry). A command the current state does not allow is
409 ``INVALID_STATE`` with ``details.state``. Permissions are enforced by the custom
authorizer (``route_permissions``); every read and write is keyed by ``ctx.tenant_id``.

``holdId`` is the caller's idempotency key: placing the same hold twice is a no-op.
Hold reasons and references are returned only to callers holding ``assets:hold``.
"""

from __future__ import annotations

import os
import re

from domain.lifecycle import (
    HoldKind,
    HoldNotFound,
    LifecycleRefused,
    RevisionConflict,
    lifecycle_view,
)
from domain.services import (
    AssetNotFoundForTrash,
    TrashResult,
    archive_asset,
    move_to_trash,
    place_hold,
    release_hold,
    restore_from_trash,
    unarchive_asset,
)
from handler import app, tracer
from infra.event_outbox import publish_committed
from infra.repositories import AssetRepository
from pydantic import Field, field_validator

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import MediaLakeError, NotFoundError
from shared_utilities.models import BaseRequest

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))

_HOLD_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
HOLD_PERMISSION = "assets:hold"


class _RevBody(BaseRequest):
    expected_rev: int = Field(ge=0)


class _ReasonBody(_RevBody):
    reason: str | None = Field(default=None, max_length=500)


class PlaceHoldRequest(_RevBody):
    hold_id: str
    kind: HoldKind
    reason: str = Field(min_length=1, max_length=1024)
    reference: str | None = Field(default=None, max_length=512)

    @field_validator("hold_id")
    @classmethod
    def _hold_id_shape(cls, value: str) -> str:
        if not _HOLD_ID.match(value):
            raise ValueError("holdId must be 1-64 letters, digits, '_' or '-'")
        return value


def lifecycle_error(exc: Exception, asset_id: str) -> MediaLakeError:
    """Map a domain refusal to the API error envelope (shared with bulk trash)."""
    if isinstance(exc, RevisionConflict):
        return MediaLakeError(
            str(exc),
            error_code="REVISION_CONFLICT",
            status_code=409,
            details={"assetId": asset_id, "expectedRev": exc.expected_rev},
        )
    if isinstance(exc, LifecycleRefused):
        return MediaLakeError(
            str(exc),
            error_code="INVALID_STATE",
            status_code=409,
            details={"assetId": asset_id, "state": exc.state, "command": exc.command},
        )
    raise exc


def _can_see_hold_details(ctx) -> bool:
    check = getattr(ctx, "has_permission", None)
    try:
        return bool(check(HOLD_PERMISSION)) if callable(check) else False
    except Exception:  # noqa: BLE001 — unknown authority sees the summary only
        return False


def _respond(asset_id: str, result: TrashResult, ctx):
    publish_committed(result)
    show = _can_see_hold_details(ctx)
    rows = _repository.list_holds(ctx.tenant_id, asset_id) if show else None
    view = lifecycle_view(result.core, include_hold_details=show, hold_rows=rows)
    return json_response(data={"assetId": asset_id, "changed": result.changed, **view})


def _command(asset_id: str, run):
    ctx = get_current_context()
    try:
        result = run(ctx)
    except (AssetNotFoundForTrash, HoldNotFound) as exc:
        raise NotFoundError(str(exc)) from exc
    except (RevisionConflict, LifecycleRefused) as exc:
        raise lifecycle_error(exc, asset_id) from exc
    return _respond(asset_id, result, ctx)


@app.post("/assets/<asset_id>/archive")
@tracer.capture_method
def archive(asset_id: str):
    body = parse_request_body(app, _ReasonBody)
    return _command(
        asset_id,
        lambda ctx: archive_asset(
            _repository,
            ctx.tenant_id,
            asset_id,
            ctx.user_id,
            reason=body.reason,
            expected_rev=body.expected_rev,
        ),
    )


@app.post("/assets/<asset_id>/unarchive")
@tracer.capture_method
def unarchive(asset_id: str):
    body = parse_request_body(app, _RevBody)
    return _command(
        asset_id,
        lambda ctx: unarchive_asset(
            _repository, ctx.tenant_id, asset_id, ctx.user_id, expected_rev=body.expected_rev
        ),
    )


@app.post("/assets/<asset_id>/trash")
@tracer.capture_method
def trash(asset_id: str):
    body = parse_request_body(app, _ReasonBody)
    return _command(
        asset_id,
        lambda ctx: move_to_trash(
            _repository,
            ctx.tenant_id,
            asset_id,
            ctx.user_id,
            reason=body.reason,
            expected_rev=body.expected_rev,
        ),
    )


@app.post("/assets/<asset_id>/restore")
@tracer.capture_method
def restore(asset_id: str):
    body = parse_request_body(app, _RevBody)
    return _command(
        asset_id,
        lambda ctx: restore_from_trash(
            _repository, ctx.tenant_id, asset_id, ctx.user_id, expected_rev=body.expected_rev
        ),
    )


@app.get("/assets/<asset_id>/holds")
@tracer.capture_method
def list_holds(asset_id: str):
    ctx = get_current_context()
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    show = _can_see_hold_details(ctx)
    rows = _repository.list_holds(ctx.tenant_id, asset_id) if show else None
    view = lifecycle_view(core, include_hold_details=show, hold_rows=rows)
    history = None
    if show:
        history = [
            {
                "holdId": r.get("hold_id"),
                "kind": r.get("kind"),
                "reason": r.get("reason"),
                "reference": r.get("reference"),
                "placedBy": r.get("placed_by"),
                "placedAt": r.get("placed_at"),
                "releasedBy": r.get("released_by"),
                "releasedAt": r.get("released_at"),
            }
            for r in sorted(rows or [], key=lambda r: str(r.get("placed_at") or ""))
        ]
    data = {"assetId": asset_id, "holds": view["holds"], "rev": view["rev"]}
    if history is not None:
        data["history"] = history
    return json_response(data=data)


@app.post("/assets/<asset_id>/holds")
@tracer.capture_method
def add_hold(asset_id: str):
    body = parse_request_body(app, PlaceHoldRequest)
    return _command(
        asset_id,
        lambda ctx: place_hold(
            _repository,
            ctx.tenant_id,
            asset_id,
            ctx.user_id,
            hold_id=body.hold_id,
            kind=body.kind,
            reason=body.reason,
            reference=body.reference,
            expected_rev=body.expected_rev,
        ),
    )


@app.post("/assets/<asset_id>/holds/<hold_id>/release")
@tracer.capture_method
def remove_hold(asset_id: str, hold_id: str):
    # Pipelines place holds; only a person lifts one (Q2).
    if getattr(get_current_context(), "is_service", False) is True:
        raise MediaLakeError(
            "A hold is released only by a person",
            error_code="HOLD_RELEASE_HUMAN_ONLY",
            status_code=403,
            details={"assetId": asset_id, "holdId": hold_id},
        )
    body = parse_request_body(app, _RevBody)
    return _command(
        asset_id,
        lambda ctx: release_hold(
            _repository,
            ctx.tenant_id,
            asset_id,
            ctx.user_id,
            hold_id=hold_id,
            expected_rev=body.expected_rev,
        ),
    )
