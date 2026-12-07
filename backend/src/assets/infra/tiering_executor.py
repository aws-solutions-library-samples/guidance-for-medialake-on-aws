"""Carry out one representation's placement decision — the claim, the command, the event.

Shared by the single and asset-level ``/tier`` routes and the bulk worker, so guards and
outcomes are identical whichever door a request came through.
Infra layer: it reads the repository, resolves the root, calls the connectors API and
publishes events; the decision itself is pure (``domain.tiering_service.decide_item``).
"""

from __future__ import annotations

import os
import uuid

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain import placement_requests
from domain.events import StorageTierRequested
from domain.placement_requests import RequestKind, TierChangeConflictError, current_locations
from domain.tiering_service import (
    Direction,
    ItemDecision,
    Outcome,
    TierMapping,
    decide_item,
    tiering_error,
)
from infra import tier_commands
from infra.repositories import AssetRepository
from infra.root_directory import RootDirectory
from infra.storage_root_repository import StorageRootRepository

from shared_utilities.events import publish_event
from shared_utilities.exceptions import MediaLakeError
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_roots = RootDirectory(StorageRootRepository(os.environ.get("ASSETS_TABLE_NAME", "")))


def root_for(tenant_id: str, locations: list[dict], rep_id: str | None = None):
    """``(root_id, root)`` of the connector holding these Locations.

    With ``rep_id`` the root is that representation's own: an asset's Locations span
    several roots (a source in a connector bucket, its proxies in ``managed:derived``),
    and the first Location in catalog order is as likely to be a proxy as the source.
    Found live on a test deployment: an asset-level request read the Derived root's
    (absent) tiering block and refused the source with ``TIERING_NOT_ENABLED``.
    """
    chosen = current_locations(rep_id, locations) if rep_id else locations
    root_id = str(chosen[0].get("root_id") or "") if chosen else ""
    return root_id, (_roots.get(tenant_id, root_id) if root_id else None)


def source_root_for(tenant_id: str, locations: list[dict], reps: list[dict] | None = None):
    """The root a tier NAME resolves against for an asset: its source representation's.

    A proxy's root (``managed:derived``) carries no tier mapping, so resolving
    ``nearline`` against it would ignore the connector's settings. Falls back to the
    first Location when no representation is a source.
    """
    for rep in reps or []:
        if any(str(p).startswith("source/") for p in (rep.get("purposes") or [])):
            rep_id = str(rep.get("representation_id") or "")
            if current_locations(rep_id, locations):
                return root_for(tenant_id, locations, rep_id)
    return root_for(tenant_id, locations)


def decide_representation(
    tenant_id: str,
    asset_id: str,
    rep: dict,
    locations: list[dict],
    root,
    mapping: TierMapping,
    target: str,
    now: str,
) -> ItemDecision:
    """The placement decision for one representation (shared by single, asset-level and bulk).

    ``root`` and ``mapping`` are the caller's view of the asset; the decision is made
    against the representation's OWN root, which may differ (see :func:`root_for`).
    """
    rep_id = str(rep.get("representation_id") or "")
    own_root_id, own_root = root_for(tenant_id, locations, rep_id)
    if own_root_id and (root is None or getattr(root, "root_id", None) != own_root_id):
        root, mapping = own_root, TierMapping.from_root(own_root)
    return decide_item(
        asset_id=asset_id,
        rep_id=rep_id,
        target_class=target,
        locations=locations,
        root=root,
        mapping=mapping,
        placement=_repository.get_placement_request(tenant_id, asset_id, rep_id),
        restore=_repository.get_restore_request(tenant_id, asset_id, rep_id),
        versions=_repository.list_representation_versions(tenant_id, asset_id, rep_id),
        current=rep,
        now_iso=now,
        components=_repository.get_components(tenant_id, asset_id, rep_id),
    )


def execute_decision(ctx, asset_id: str, decision: ItemDecision, now: str, *, bulk_id: str | None):
    """Claim the row and send the command for a ``queued`` decision; refusals come back
    as the item's outcome rather than as an exception, so a bulk keeps going."""
    rep_id = decision.representation_id
    request_id = f"tp-{uuid.uuid4().hex[:20]}"
    request = {
        "request_id": request_id,
        "kind": RequestKind.TIER.value,
        "requested_by": ctx.user_id,
        "connector_id": decision.root_id,
        "from_storage_class": decision.current_class,
        "target_class": decision.target_class,
        "direction": decision.direction.value if decision.direction else None,
        "key": decision.key,
        "object_version_id": decision.object_version_id,
        "bulk_id": bulk_id,
    }
    try:
        claim = claim_request(ctx.tenant_id, asset_id, rep_id, request, now)
    except MediaLakeError as exc:
        return ItemDecision(
            asset_id,
            rep_id,
            Outcome.REFUSED,
            decision.current_class,
            decision.target_class,
            direction=decision.direction,
            reason=exc.error_code,
            message=exc.message,
        )
    if claim.send:
        try:
            send_command(
                ctx.tenant_id,
                asset_id,
                rep_id,
                claim.request_id,
                connector_id=str(decision.root_id),
                body={
                    "command": "set_tier"
                    if decision.direction is Direction.COLDER
                    else "copy_class",
                    "key": decision.key,
                    "objectVersionId": decision.object_version_id,
                    "storageClass": decision.target_class,
                    "assetId": asset_id,
                    "representationId": rep_id,
                    "requestId": claim.request_id,
                },
            )
        except MediaLakeError as exc:
            return ItemDecision(
                asset_id,
                rep_id,
                Outcome.REFUSED,
                decision.current_class,
                decision.target_class,
                direction=decision.direction,
                reason=exc.error_code,
                message=exc.message,
            )
        publish_event(
            StorageTierRequested(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=rep_id,
                request_id=claim.request_id,
                connector_id=str(decision.root_id),
                from_storage_class=decision.current_class,
                target_storage_class=decision.target_class,
                direction=decision.direction.value if decision.direction else "",
                requested_by=ctx.user_id,
                bulk_id=bulk_id,
            )
        )
    view = placement_requests.request_view(
        _repository.get_placement_request(ctx.tenant_id, asset_id, rep_id),
        current_locations(rep_id, _repository.list_locations(ctx.tenant_id, asset_id)),
        now_iso=now,
    )
    return ItemDecision(
        asset_id,
        rep_id,
        Outcome.QUEUED,
        decision.current_class,
        decision.target_class,
        direction=decision.direction,
        warnings=decision.warnings,
        root_id=decision.root_id,
        key=decision.key,
        object_version_id=decision.object_version_id,
        in_flight=view,
    )


def claim_request(tenant_id: str, asset_id: str, rep_id: str, request: dict, now: str):
    try:
        return placement_requests.claim(
            _repository,
            tenant_id=tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            request=request,
            now_iso=now,
        )
    except TierChangeConflictError as exc:
        raise tiering_error(
            "TIER_CHANGE_CONFLICT",
            str(exc),
            409,
            representationId=rep_id,
            requestId=exc.view.request_id,
            kind=exc.view.kind,
            requestedAt=exc.view.requested_at,
        ) from exc


def send_command(
    tenant_id: str, asset_id: str, rep_id: str, request_id: str, *, connector_id: str, body: dict
) -> None:
    """``POST /connectors/{id}/tier-object``; on refusal, release the claim and raise."""
    try:
        status, answer = tier_commands.request_tier_object(
            tenant_id, connector_id=connector_id, body=body
        )
    except Exception:
        _release(tenant_id, asset_id, rep_id, request_id, "CONNECTOR_UNREACHABLE")
        raise
    if status < 400:
        return
    detail = (answer.get("error") or {}) if isinstance(answer, dict) else {}
    code = str(detail.get("code") or ("CONNECTOR_NOT_FOUND" if status == 404 else "TIER_REFUSED"))
    _release(tenant_id, asset_id, rep_id, request_id, code)
    if status == 404:
        raise NotFoundError(f"connector {connector_id} not found")
    raise MediaLakeError(
        str(detail.get("message") or "the connector refused the request"),
        error_code=code,
        status_code=422 if status < 500 else 502,
        details={"connectorId": connector_id, **(detail.get("details") or {})},
    )


def _release(tenant_id: str, asset_id: str, rep_id: str, request_id: str, error: str) -> None:
    try:
        placement_requests.mark_failed(
            _repository,
            tenant_id=tenant_id,
            asset_id=asset_id,
            rep_id=rep_id,
            request_id=request_id,
            error=error,
            now_iso=utc_iso(),
        )
    except Exception:  # noqa: BLE001 — the caller's error is the one to report
        logger.exception("could not record the refused tiering request")


# ---------------------------------------------------------------------------
# Bulk items: the one function the fan-out worker runs per item
# ---------------------------------------------------------------------------


def decide_bulk_item(
    ctx,
    *,
    item: dict,
    target: str,
    include_derived: bool,
    now: str,
    bulk_id: str | None,
    dry_run: bool,
) -> list[ItemDecision]:
    """Decide (and, unless ``dry_run``, execute) one bulk item.

    An item naming a representation yields one decision; an item naming only an asset
    yields one per selected representation (sources by default). An unknown or purging
    asset is one refused decision, so the bulk keeps going.
    """
    from domain.tiering_service import guard_asset, select_representations  # noqa: PLC0415

    asset_id = str(item.get("asset_id") or "")
    rep_id = str(item.get("representation_id") or "") or None
    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    try:
        guard_asset(core, asset_id)
    except MediaLakeError as exc:
        return [
            ItemDecision(
                asset_id,
                rep_id or "",
                Outcome.REFUSED,
                "",
                target,
                reason=exc.error_code,
                message=exc.message,
            )
        ]
    reps = _repository.list_representations(ctx.tenant_id, asset_id)
    locations = [
        loc
        for loc in _repository.list_locations(ctx.tenant_id, asset_id)
        if loc.get("storage_status") != "superseded"
    ]
    if rep_id:
        selected = [r for r in reps if r.get("representation_id") == rep_id]
        if not selected:
            return [
                ItemDecision(
                    asset_id,
                    rep_id,
                    Outcome.REFUSED,
                    "",
                    target,
                    reason="REPRESENTATION_NOT_FOUND",
                    message=f"representation {rep_id} not found on asset {asset_id}",
                )
            ]
    else:
        selected = select_representations(reps, include_derived=include_derived)
    root_id, root = source_root_for(ctx.tenant_id, locations, selected or reps)
    mapping = TierMapping.from_root(root)
    decisions = [
        decide_representation(ctx.tenant_id, asset_id, rep, locations, root, mapping, target, now)
        for rep in selected
    ]
    if dry_run:
        return decisions
    return [
        execute_decision(ctx, asset_id, d, now, bulk_id=bulk_id)
        if d.outcome is Outcome.QUEUED
        else d
        for d in decisions
    ]
