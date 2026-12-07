"""Storage tiering: where a representation's bytes sit, and asking to change it.

Routes:

* ``GET  /assets/{id}/storage`` — per representation: class, access tier, derived storage
  tier, readability, restore expiry, the in-flight request and the retrieval options.
* ``POST /assets/{id}/representations/{rep}/retrieve`` — make offline bytes readable for
  a number of days at a retrieval speed (``assets:restore``).
* ``POST /assets/{id}/tier`` and ``POST /assets/{id}/representations/{rep}/tier`` — move
  bytes to a storage tier or exact class, previewable with ``dryRun`` (``assets:tier``).
* ``GET  /assets/retrievals`` — the caller's own retrievals, newest first (the ``/me`` card).

Every write goes through the owning connector's Worker (``POST /connectors/{id}/tier-object``
→ queue command): this service holds no S3 write grant on connector buckets. The request row is claimed first and
released (marked failed) when the connector refuses, so a refusal never leaves a phantom
"in progress" behind.
"""

from __future__ import annotations

import os
import uuid

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain import tier_bulk
from domain.events import ArchiveRetrievalStarted
from domain.placement_requests import RequestKind, current_locations, user_retrieval_purge_at
from domain.restore_requests import iso_before
from domain.tier_bulk import BulkRequestError
from domain.tiering_service import (
    Outcome,
    TierMapping,
    guard_asset,
    guard_no_conflict,
    guard_root,
    plan_retrieval,
    representation_storage,
    resolve_target_class,
    select_representations,
    tiering_error,
)
from handler import app, logger, tracer
from infra import tier_bulk_queue, tiering_executor
from infra.repositories import AssetRepository
from infra.root_directory import RootDirectory
from infra.storage_root_repository import StorageRootRepository
from pydantic import Field, model_validator

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_roots = RootDirectory(StorageRootRepository(os.environ.get("ASSETS_TABLE_NAME", "")))


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class RetrieveRequest(BaseRequest):
    retrieval_tier: str | None = None
    days: int | None = Field(default=None, ge=1, le=365)


class BulkTierItem(BaseRequest):
    asset_id: str = Field(..., min_length=1)
    representation_id: str | None = None


class BulkTierRequest(BaseRequest):
    request_id: str = Field(..., min_length=1, max_length=128)
    items: list[BulkTierItem] = Field(..., min_length=1, max_length=tier_bulk.MAX_BULK_ITEMS)
    tier: str | None = None
    storage_class: str | None = None
    include_derived: bool = False
    dry_run: bool = False

    @model_validator(mode="after")
    def _one_of(self) -> BulkTierRequest:
        if bool(self.tier) == bool(self.storage_class):
            raise ValueError("name exactly one of tier or storageClass")
        return self


class TierRequest(BaseRequest):
    tier: str | None = None
    storage_class: str | None = None
    include_derived: bool = False
    dry_run: bool = False

    @model_validator(mode="after")
    def _one_of(self) -> TierRequest:
        if bool(self.tier) == bool(self.storage_class):
            raise ValueError("name exactly one of tier or storageClass")
        return self


# ---------------------------------------------------------------------------
# Shared reads
# ---------------------------------------------------------------------------


def _tree(tenant_id: str, asset_id: str) -> tuple[dict, list[dict], list[dict]]:
    """``(core, representations, locations)``; 404 / 409 per :func:`guard_asset`."""
    core = _repository.find_meta_core(tenant_id, asset_id)
    guard_asset(core, asset_id)
    reps = _repository.list_representations(tenant_id, asset_id)
    locations = [
        loc
        for loc in _repository.list_locations(tenant_id, asset_id)
        if loc.get("storage_status") != "superseded"
    ]
    return core, reps, locations


def _representation(reps: list[dict], rep_id: str, asset_id: str) -> dict:
    rep = next((r for r in reps if r.get("representation_id") == rep_id), None)
    if rep is None:
        raise NotFoundError(f"representation {rep_id} not found on asset {asset_id}")
    return rep


def _root_for(tenant_id: str, locations: list[dict]):
    root_id = str(locations[0].get("root_id") or "") if locations else ""
    return root_id, (_roots.get(tenant_id, root_id) if root_id else None)


# ---------------------------------------------------------------------------
# GET /assets/{id}/storage
# ---------------------------------------------------------------------------


@app.get("/assets/<asset_id>/storage")
@tracer.capture_method
def get_storage(asset_id: str):
    """Per-representation storage facts, from the one classification every reader uses."""
    ctx = get_current_context()
    now = utc_iso()
    core, reps, locations = _tree(ctx.tenant_id, asset_id)
    items = [
        representation_storage(
            rep,
            locations=locations,
            placement=_repository.get_placement_request(
                ctx.tenant_id, asset_id, str(rep.get("representation_id") or "")
            ),
            now_iso=now,
        )
        for rep in reps
    ]
    rank = {"offline": 0, "nearline": 1, "online": 2}
    asset_tier = min((i["storage_tier"] for i in items), key=rank.__getitem__, default="online")
    root_id, root = _root_for(ctx.tenant_id, locations)
    mapping = TierMapping.from_root(root)
    return json_response(
        data={
            "asset_id": asset_id,
            "storage_tier": asset_tier,
            "effective_storage_class": core.get("effective_storage_class") or "STANDARD",
            "effective_storage_status": core.get("effective_storage_status") or "available",
            "connector_id": root_id or None,
            "tiering": {
                "enabled": mapping.enabled,
                "classes": dict(mapping.classes),
                "writable": bool(root is not None and root.upload_permission == "read_write"),
            },
            "representations": items,
        }
    )


# ---------------------------------------------------------------------------
# POST /assets/{id}/representations/{rep}/retrieve
# ---------------------------------------------------------------------------


@app.post("/assets/<asset_id>/representations/<rep_id>/retrieve")
@tracer.capture_method
def retrieve_representation(asset_id: str, rep_id: str):
    """Make an offline representation readable for ``days`` at ``retrievalTier``.

    202 with the request once the ``restore_archived`` command is on the connector's
    queue; 200 ``already_readable`` when nothing needs retrieving. A retrieval writes no
    bytes, so it is allowed on ``read_only`` connectors.
    """
    ctx = get_current_context()
    body = parse_request_body(app, RetrieveRequest)
    now = utc_iso()
    _core, reps, locations = _tree(ctx.tenant_id, asset_id)
    _representation(reps, rep_id, asset_id)
    rep_locations = current_locations(rep_id, locations)
    plan = plan_retrieval(
        rep_locations, retrieval_tier=body.retrieval_tier, days=body.days, now_iso=now
    )
    if plan.already_readable:
        return json_response(
            data={
                "asset_id": asset_id,
                "representation_id": rep_id,
                "status": Outcome.ALREADY_READABLE.value,
                "storage_class": plan.info.storage_class,
                "storage_tier": plan.info.storage_tier.value,
                "restore_expiry": plan.info.restore_expiry,
            }
        )
    root_id, root = _root_for(ctx.tenant_id, rep_locations)
    guard_root(root, root_id, writes_bytes=False)
    guard_no_conflict(
        placement=_repository.get_placement_request(ctx.tenant_id, asset_id, rep_id),
        restore=_repository.get_restore_request(ctx.tenant_id, asset_id, rep_id),
        rep_id=rep_id,
        locations=locations,
        versions=_repository.list_representation_versions(ctx.tenant_id, asset_id, rep_id),
        current=_repository.get_representation(ctx.tenant_id, asset_id, rep_id),
        now_iso=now,
    )

    request_id = f"tr-{uuid.uuid4().hex[:20]}"
    request = {
        "request_id": request_id,
        "kind": RequestKind.RETRIEVE.value,
        "requested_by": ctx.user_id,
        "connector_id": root_id,
        "storage_class": plan.info.storage_class,
        "retrieval_tier": plan.retrieval_tier.value,
        "days": plan.days,
        "key": rep_locations[0].get("key"),
        "object_version_id": rep_locations[0].get("object_version_id") or None,
        "wait_minutes_high": plan.wait_minutes[1] if plan.wait_minutes else None,
    }
    claim = tiering_executor.claim_request(ctx.tenant_id, asset_id, rep_id, request, now)
    if not claim.send:
        logger.info(
            "retrieval already requested",
            extra={"asset_id": asset_id, "representation_id": rep_id},
        )
        _remember_retrieval(ctx, asset_id, rep_id, claim, plan.days)
        return _retrieve_accepted(asset_id, rep_id, plan, claim, root_id, duplicate=True)

    tiering_executor.send_command(
        ctx.tenant_id,
        asset_id,
        rep_id,
        claim.request_id,
        connector_id=root_id,
        body={
            "command": "restore_archived",
            "key": rep_locations[0].get("key"),
            "objectVersionId": rep_locations[0].get("object_version_id"),
            "retrievalTier": plan.retrieval_tier.value,
            "days": plan.days,
            "assetId": asset_id,
            "representationId": rep_id,
            "requestId": claim.request_id,
        },
    )
    publish_event(
        ArchiveRetrievalStarted(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            representation_id=rep_id,
            request_id=claim.request_id,
            connector_id=root_id,
            storage_class=plan.info.storage_class,
            retrieval_tier=plan.retrieval_tier.value,
            days=plan.days,
            requested_by=ctx.user_id,
        )
    )
    _remember_retrieval(ctx, asset_id, rep_id, claim, plan.days)
    return _retrieve_accepted(asset_id, rep_id, plan, claim, root_id, duplicate=False)


def _remember_retrieval(ctx, asset_id: str, rep_id: str, claim, days: int | None) -> None:
    """Point the caller's ``/me`` retrievals at the request.

    Written after the command is sent and the event published, so a failure here costs
    only the pointer: the client sees an error, retries, the retry is answered from the
    claimed request (``duplicate``) and writes the pointer then. A service caller (a
    pipeline node) has no ``/me`` page, so it gets none.
    """
    if getattr(ctx, "is_service", False) or not ctx.user_id:
        return
    _repository.put_user_retrieval(
        ctx.tenant_id,
        ctx.user_id,
        asset_id=asset_id,
        rep_id=rep_id,
        request_id=claim.request_id,
        requested_at=claim.requested_at,
        purge_at=user_retrieval_purge_at(claim.requested_at, days),
    )


def _retrieve_accepted(asset_id, rep_id, plan, claim, connector_id, *, duplicate: bool):
    low, high = plan.wait_minutes or (None, None)
    return json_response(
        data={
            "asset_id": asset_id,
            "representation_id": rep_id,
            "request_id": claim.request_id,
            "connector_id": connector_id,
            "status": "requested",
            "storage_class": plan.info.storage_class,
            "retrieval_tier": plan.retrieval_tier.value,
            "days": plan.days,
            "estimated_wait_minutes": {"low": low, "high": high} if low is not None else None,
            "requested_at": claim.requested_at,
            "duplicate": duplicate,
        },
        status_code=202,
    )


# ---------------------------------------------------------------------------
# POST /assets/{id}/tier and POST /assets/{id}/representations/{rep}/tier
# ---------------------------------------------------------------------------


@app.post("/assets/<asset_id>/tier")
@tracer.capture_method
def tier_asset(asset_id: str):
    """Move an asset's source representations (or all, with ``includeDerived``)."""
    ctx = get_current_context()
    body = parse_request_body(app, TierRequest)
    _core, reps, locations = _tree(ctx.tenant_id, asset_id)
    selected = select_representations(reps, include_derived=body.include_derived)
    return _tier(ctx, asset_id, selected, locations, body)


@app.post("/assets/<asset_id>/representations/<rep_id>/tier")
@tracer.capture_method
def tier_representation(asset_id: str, rep_id: str):
    """Move one representation's bytes, leaving the others where they are."""
    ctx = get_current_context()
    body = parse_request_body(app, TierRequest)
    _core, reps, locations = _tree(ctx.tenant_id, asset_id)
    rep = _representation(reps, rep_id, asset_id)
    return _tier(ctx, asset_id, [rep], locations, body)


def _tier(ctx, asset_id: str, reps: list[dict], locations: list[dict], body: TierRequest):
    now = utc_iso()
    # The tier name resolves against the SELECTED representations' root (the source's
    # connector), never the asset's first Location, which is as likely to be a proxy in
    # the managed Derived bucket; each representation is then decided on its own root.
    root_id, root = tiering_executor.source_root_for(ctx.tenant_id, locations, reps)
    mapping = TierMapping.from_root(root)
    target = resolve_target_class(tier=body.tier, storage_class=body.storage_class, mapping=mapping)
    decisions = [
        tiering_executor.decide_representation(
            ctx.tenant_id, asset_id, rep, locations, root, mapping, target, now
        )
        for rep in reps
    ]
    if not body.dry_run:
        decisions = [
            tiering_executor.execute_decision(ctx, asset_id, d, now, bulk_id=None)
            if d.outcome is Outcome.QUEUED
            else d
            for d in decisions
        ]
    return json_response(
        data={
            "asset_id": asset_id,
            "target_storage_class": target,
            "dry_run": body.dry_run,
            "items": [d.as_dict() for d in decisions],
            "summary": {
                outcome.value: sum(1 for d in decisions if d.outcome is outcome)
                for outcome in Outcome
            },
        },
        status_code=200 if body.dry_run else 202,
    )


# ---------------------------------------------------------------------------
# GET /assets/retrievals (the /me card)
# ---------------------------------------------------------------------------


@app.get("/assets/retrievals")
@tracer.capture_method
def list_my_retrievals():
    """The caller's retrievals, newest first, one page (``?cursor=``, ``?limit=``).

    Each pointer is checked against the representation's request row, which stays the
    one source of truth: a pointer whose request was replaced by a later one, or whose
    asset is gone, is left out. State (retrieving, retrieved with its expiry, stalled,
    failed, expired) is derived the same way ``GET /assets/{id}/storage`` derives it.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    cursor = params.get("cursor") or None
    try:
        limit = max(1, min(int(params.get("limit") or 25), 100))
    except ValueError:
        limit = 25
    now = utc_iso()
    pointers, next_cursor = _repository.list_user_retrievals(
        ctx.tenant_id, ctx.user_id, limit=limit, cursor=cursor
    )
    items = [
        item
        for item in (_retrieval_item(ctx.tenant_id, p, now) for p in pointers)
        if item is not None
    ]
    return json_response(data={"items": items, "next_cursor": next_cursor})


def _retrieval_item(tenant_id: str, pointer: dict, now: str) -> dict | None:
    asset_id = str(pointer.get("asset_id") or "")
    rep_id = str(pointer.get("representation_id") or "")
    placement = _repository.get_placement_request(tenant_id, asset_id, rep_id)
    if not placement or placement.get("request_id") != pointer.get("request_id"):
        return None
    core = _repository.find_meta_core(tenant_id, asset_id)
    if core is None:
        return None
    rep = _repository.get_representation(tenant_id, asset_id, rep_id) or {
        "representation_id": rep_id
    }
    locations = [
        loc
        for loc in _repository.list_locations(tenant_id, asset_id)
        if loc.get("storage_status") != "superseded"
    ]
    storage = representation_storage(rep, locations=locations, placement=placement, now_iso=now)
    wait_high = placement.get("wait_minutes_high")
    requested_at = str(placement.get("requested_at") or "")
    return {
        "asset_id": asset_id,
        "asset_title": core.get("title") or None,
        "representation_id": rep_id,
        "purposes": storage["purposes"],
        "storage_class": storage["storage_class"],
        "readability": storage["readability"],
        "restore_expiry": storage["restore_expiry"],
        "request": storage["request"],
        "estimated_ready_by": (
            iso_before(requested_at, -int(wait_high) * 60)
            if wait_high is not None and requested_at
            else None
        ),
    }


# ---------------------------------------------------------------------------
# POST /assets/bulk/tier and GET /assets/bulk/tier/{id}
# ---------------------------------------------------------------------------

#: A dry run decides every item in the request itself; above this it must be a real
#: request (whose items are decided by the fan-out worker).
BULK_DRY_RUN_MAX_ITEMS = 500


@app.post("/assets/bulk/tier")
@tracer.capture_method
def bulk_tier():
    """Move many assets or representations in one request.

    Writes the bulk row (idempotent on ``requestId``: the same id answers the bulk
    already made) and fans the items out on a queue; a worker decides each one through
    the same function the single route uses. 202 with the bulk id and the counts so far.
    A ``dryRun`` decides every item here and queues nothing (at most 500 items).
    """
    ctx = get_current_context()
    body = parse_request_body(app, BulkTierRequest)
    now = utc_iso()
    try:
        items = tier_bulk.normalise_items([i.model_dump() for i in body.items])
    except BulkRequestError as exc:
        raise tiering_error("INVALID_BULK_REQUEST", str(exc), 400) from exc
    # The class is resolved per connector when a tier is named; the request as a whole
    # is validated against the platform mapping so a typo fails here, not per item.
    target_hint = resolve_target_class(
        tier=body.tier, storage_class=body.storage_class, mapping=TierMapping()
    )

    if body.dry_run:
        if len(items) > BULK_DRY_RUN_MAX_ITEMS:
            raise tiering_error(
                "INVALID_BULK_REQUEST",
                f"a dry run may preview at most {BULK_DRY_RUN_MAX_ITEMS} items",
                400,
                maxItems=BULK_DRY_RUN_MAX_ITEMS,
            )
        decisions = []
        for item in items:
            decisions.extend(
                tiering_executor.decide_bulk_item(
                    ctx,
                    item=item,
                    target=_bulk_target(ctx.tenant_id, item, body),
                    include_derived=body.include_derived,
                    now=now,
                    bulk_id=None,
                    dry_run=True,
                )
            )
        return json_response(
            data={
                "bulk_id": None,
                "request_id": body.request_id,
                "dry_run": True,
                "target_storage_class": target_hint if body.storage_class else None,
                "target_tier": body.tier,
                "items": [d.as_dict() for d in decisions],
                "summary": {o.value: sum(1 for d in decisions if d.outcome is o) for o in Outcome},
            }
        )

    bulk_id = f"tb-{uuid.uuid4().hex[:20]}"
    claimed = _repository.claim_tier_bulk(ctx.tenant_id, body.request_id, bulk_id)
    if claimed != bulk_id:
        existing = _repository.get_tier_bulk(ctx.tenant_id, claimed)
        if existing is not None:
            return json_response(
                data=_bulk_view(ctx.tenant_id, existing, reused=True), status_code=202
            )
    meta = {
        "request_id": body.request_id,
        "requested_by": ctx.user_id,
        "requested_at": now,
        "status": "open",
        "tier": body.tier,
        "storage_class": body.storage_class.upper() if body.storage_class else None,
        "target_storage_class": target_hint if body.storage_class else None,
        "include_derived": body.include_derived,
        "total": len(items),
    }
    _repository.put_tier_bulk(ctx.tenant_id, bulk_id, meta, items)
    tier_bulk_queue.fan_out(ctx.tenant_id, bulk_id, len(items), user_id=ctx.user_id)
    logger.info(
        "bulk placement requested",
        extra={"bulk_id": bulk_id, "items": len(items), "request_id": body.request_id},
    )
    return json_response(
        data=_bulk_view(ctx.tenant_id, {**meta, "bulk_id": bulk_id}, reused=False, items=items),
        status_code=202,
    )


@app.get("/assets/bulk/tier/<bulk_id>")
@tracer.capture_method
def get_bulk_tier(bulk_id: str):
    """The bulk's counts and one page of per-item outcomes (``?cursor=``)."""
    ctx = get_current_context()
    meta = _repository.get_tier_bulk(ctx.tenant_id, bulk_id)
    if meta is None:
        raise NotFoundError(f"bulk placement {bulk_id} not found")
    params = app.current_event.query_string_parameters or {}
    cursor = params.get("cursor") or None
    try:
        limit = max(1, min(int(params.get("limit") or 100), 500))
    except ValueError:
        limit = 100
    rows, next_cursor = _repository.list_tier_bulk_items(
        ctx.tenant_id, bulk_id, limit=limit, cursor=cursor
    )
    view = _bulk_view(ctx.tenant_id, meta, reused=False)
    view["items"] = [_bulk_item_view(r) for r in rows]
    view["next_cursor"] = next_cursor
    return json_response(data=view)


def _bulk_target(tenant_id: str, item: dict, body: BulkTierRequest) -> str:
    """The exact class for one item: the named class, or the item's connector mapping."""
    if body.storage_class:
        return body.storage_class.upper()
    locations = [
        loc
        for loc in _repository.list_locations(tenant_id, item["asset_id"])
        if loc.get("storage_status") != "superseded"
    ]
    _root_id, root = tiering_executor.source_root_for(
        tenant_id, locations, _repository.list_representations(tenant_id, item["asset_id"])
    )
    return TierMapping.from_root(root).class_for(str(body.tier))


def _bulk_item_view(row: dict) -> dict:
    return {
        k: row.get(k)
        for k in (
            "index",
            "asset_id",
            "representation_id",
            "status",
            "reason",
            "message",
            "request_ids",
            "target_storage_class",
            "updated_at",
        )
        if row.get(k) is not None
    }


def _bulk_view(
    tenant_id: str, meta: dict, *, reused: bool, items: list[dict] | None = None
) -> dict:
    counts = tier_bulk.summarise(
        items
        if items is not None
        else list(_repository.iter_tier_bulk_items(tenant_id, meta["bulk_id"]))
    )
    return {
        "bulk_id": meta["bulk_id"],
        "request_id": meta.get("request_id"),
        "status": meta.get("status"),
        "requested_by": meta.get("requested_by"),
        "requested_at": meta.get("requested_at"),
        "completed_at": meta.get("completed_at"),
        "tier": meta.get("tier"),
        "target_tier": meta.get("tier"),
        "target_storage_class": meta.get("target_storage_class"),
        "include_derived": meta.get("include_derived", False),
        "reused": reused,
        "summary": counts.as_dict(),
    }
