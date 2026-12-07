"""Duplicate-review store API — list / inspect quarantined dedup candidates.

The dedicated duplicate-review store is **distinct** from the DLQ Human Review store:
this one holds pending *duplicates* awaiting a mint decision; the other holds failed *events*
awaiting replay/discard. Listing is tenant-isolated and served from the review store
(DynamoDB GSI1), never the search index. Quarantined candidates are invisible to every other
app surface (Explorer, search, collections, listings) until a resolution promotes one — they
are not Assets and hold only a pending identity pointer.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.duplicate_resolution import (
    ResolutionAction,
    ResolutionError,
    parse_action,
    validate_resolution,
)
from domain.events import ComponentLocationAdded, DuplicateReviewResolved, ObjectIngested
from domain.register_request import RegisterAssetRequest
from domain.relationship_service import new_relationship
from domain.representation_request import location_fields
from handler import app, tracer
from infra.location_resolver import LocationResolver
from infra.repositories import AssetRepository
from infra.review_repository import ReviewRepository
from infra.root_directory import RootDirectory
from infra.storage_root_repository import StorageRootRepository
from routes.create_asset import _mint_and_emit

from shared_utilities import (
    decode_cursor,
    encode_cursor,
    get_current_context,
    json_response,
    new_id,
    paginated_response,
    parse_request_body,
)
from shared_utilities.events import publish_event
from shared_utilities.models import BaseRequest
from shared_utilities.pagination import parse_page_size
from shared_utilities.time_utils import utc_iso

_review_repository = ReviewRepository(os.environ.get("DUPLICATE_REVIEW_TABLE_NAME", ""))
_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_locations = LocationResolver(
    RootDirectory(StorageRootRepository(os.environ.get("ASSETS_TABLE_NAME", "")))
)


def _snapshot_request(ctx, snapshot: dict) -> RegisterAssetRequest:
    """The frozen registration, its Location resolved again against the tenant's root.

    A resolution is not a new intake (the candidate was already admitted), so only the
    root's existence and scope are checked, not whether it accepts intake.
    """
    req = RegisterAssetRequest.model_validate(snapshot)
    _locations.bind(ctx.tenant_id, req.storage_location)
    return req


class ResolveDuplicateRequest(BaseRequest):
    """POST body for resolving a duplicate-review candidate."""

    action: str  # confirm_link | keep_independent | within_connector_merge | discard
    reason: str | None = None


# Business fields surfaced to operators; structural keys (PK/SK/GSI*) are never returned.
_CANDIDATE_FIELDS = (
    "candidate_id",
    "status",
    "scope",
    "connector_id",
    "provider",
    "candidate_uri",
    "content_hash",
    "checksum_algorithm",
    "canonical_asset_id",
    "canonical_sk",
    "effective_strategy",
    "dedup_config_snapshot",
    "resolution",
    "resolved_by",
    "resolved_at",
    "resolution_reason",
    "resulting_asset_id",
    "created_at",
)


def _view(row: dict) -> dict:
    return {k: row.get(k) for k in _CANDIDATE_FIELDS if k in row}


@app.get("/assets/duplicate-review")
@tracer.capture_method
def list_duplicate_review():
    """List the tenant's duplicate-review candidates newest-first (default: pending only)."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    status: str | None = params.get("status", "pending")
    if status in ("all", ""):
        status = None
    limit = parse_page_size(params, "limit", "pageSize", default=50, maximum=100)
    cursor_param = params.get("cursor")
    start_key = decode_cursor(cursor_param) if cursor_param else None

    items, last_key = _review_repository.list_candidates(
        ctx.tenant_id, status=status, limit=limit, cursor=start_key
    )
    next_cursor = encode_cursor(last_key) if last_key else None

    return paginated_response(
        items=[_view(row) for row in items],
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=limit,
    )


@app.get("/assets/duplicate-review/<candidate_id>")
@tracer.capture_method
def get_duplicate_review(candidate_id: str):
    """Fetch one duplicate-review candidate (the side-by-side review detail)."""
    ctx = get_current_context()
    candidate = _review_repository.get_candidate(ctx.tenant_id, candidate_id)
    if candidate is None:
        raise NotFoundError(f"Duplicate-review candidate {candidate_id} not found")
    return json_response(data=_view(candidate))


def _merge_into_canonical(
    ctx, req: RegisterAssetRequest, canonical_asset_id: str, canonical_sk: str
) -> None:
    """Within-connector merge: add this copy as another Location of the canonical Component.

    Mirrors the create_asset ``strategy == "merge"`` path — adds the Location, registers the
    identity pointer for the merged URI (so a re-ingest resolves no_op against the canonical
    Component), and emits ComponentLocationAdded. Only reachable for a same-connector candidate.
    """
    parts = canonical_sk.split("#")  # REP#{rep}#COMP#{comp}
    rep_id, comp_id = parts[1], parts[3]
    loc_id = f"loc-{new_id()[:8]}"
    content_hash = req.checksum.value if req.checksum else None
    _repository.put_location(
        ctx.tenant_id,
        canonical_asset_id,
        rep_id,
        comp_id,
        {
            "location_id": loc_id,
            "component_id": comp_id,
            **location_fields(req.storage_location),
            "content_hash": content_hash,
            "storage_class": req.storage_location.storage_class or "STANDARD",
            "storage_status": "available",
            "connector_id": req.connector_id,
        },
    )
    _repository.put_locptr(
        ctx.tenant_id,
        req.storage_location.provider,
        req.storage_location.uri,
        asset_id=canonical_asset_id,
        rep_id=rep_id,
        comp_id=comp_id,
        loc_id=loc_id,
        content_hash=content_hash,
        checksum_algorithm=req.checksum.algorithm if req.checksum else None,
        connector_id=req.connector_id,
    )
    publish_event(
        ComponentLocationAdded(
            asset_id=canonical_asset_id,
            tenant_id=ctx.tenant_id,
            representation_id=rep_id,
            component_id=comp_id,
            location_id=loc_id,
            root_id=req.storage_location.root_id,
            key=req.storage_location.key,
            uri=req.storage_location.uri,
            origin="duplicate_review_merge",
        )
    )


@app.post("/assets/duplicate-review/<candidate_id>/resolve")
@tracer.capture_method
def resolve_duplicate_review(candidate_id: str):
    """Resolve a pending duplicate through an audited, deterministic, final outcome.

    Outcomes: ``confirm_link`` (promote as a real Asset + DUPLICATE_OF -> canonical),
    ``keep_independent`` (promote as a standalone Asset), ``within_connector_merge`` (add a
    Location to the canonical Component; same-connector only), ``discard`` (release the held
    LOCPTR/HASHCLAIM so a future re-ingest is not suppressed). Only a promotion makes the Asset
    real/visible/indexed. Every resolution emits an audited DuplicateReviewResolved event.
    """
    ctx = get_current_context()
    body = parse_request_body(app, ResolveDuplicateRequest)

    candidate = _review_repository.get_candidate(ctx.tenant_id, candidate_id)
    if candidate is None:
        raise NotFoundError(f"Duplicate-review candidate {candidate_id} not found")

    scope = candidate.get("scope", "")
    snapshot = candidate.get("register_request_snapshot")
    try:
        action = parse_action(body.action)
        validate_resolution(
            action,
            scope=scope,
            candidate_status=candidate.get("status", ""),
            has_request_snapshot=bool(snapshot),
        )
    except ResolutionError as exc:
        raise BadRequestError(str(exc)) from exc

    canonical_asset_id = candidate.get("canonical_asset_id") or ""
    resulting_asset_id = ""

    if action in (ResolutionAction.CONFIRM_LINK, ResolutionAction.KEEP_INDEPENDENT):
        req = _snapshot_request(ctx, snapshot)
        content_hash = req.checksum.value if req.checksum else None
        # Release the pending guards first so the mint's own LOCPTR/HASHCLAIM writes commit.
        _repository.release_quarantine_hold(
            ctx.tenant_id,
            req.storage_location.provider,
            req.storage_location.uri,
            connector_id=req.connector_id,
            content_hash=content_hash,
        )
        # Intentional duplicate mint — content already claimed by the canonical.
        ids = _mint_and_emit(ctx, req, claim_content=False)
        resulting_asset_id = ids["asset_id"]
        if action == ResolutionAction.CONFIRM_LINK:
            _repository.put_relationship(
                ctx.tenant_id,
                new_relationship(
                    source_asset_id=resulting_asset_id,
                    target_asset_id=canonical_asset_id,
                    edge_type="DUPLICATE_OF",
                    user_id=ctx.user_id,
                ),
            )
        # Release the DEFERRED ingest announcement: the connector suppressed
        # ObjectIngested at quarantine time (nothing had entered the catalog),
        # so the promotion is when the default pipelines finally get to run
        # for this object (proxies etc.). Same source + detail contract the
        # connector emits — the provisioned EventBridge trigger patterns match
        # unchanged. Merge/discard promote nothing, so they release nothing.
        publish_event(
            ObjectIngested(
                asset_id=resulting_asset_id,
                tenant_id=ctx.tenant_id,
                connector_id=req.connector_id or "",
                asset_type=req.classification.media_type,
                asset_sub_type=req.classification.format or "",
                mime_type=req.content_type or "",
                size=req.size,
                storage_location=location_fields(req.storage_location),
            )
        )
    elif action == ResolutionAction.WITHIN_CONNECTOR_MERGE:
        req = _snapshot_request(ctx, snapshot)
        content_hash = req.checksum.value if req.checksum else None
        _repository.release_quarantine_hold(
            ctx.tenant_id,
            req.storage_location.provider,
            req.storage_location.uri,
            connector_id=req.connector_id,
            content_hash=content_hash,
        )
        _merge_into_canonical(ctx, req, canonical_asset_id, candidate.get("canonical_sk", ""))
        resulting_asset_id = canonical_asset_id
    else:  # DISCARD — release the held guards; nothing is minted.
        _repository.release_quarantine_hold(
            ctx.tenant_id,
            candidate.get("provider", "s3"),
            candidate.get("candidate_uri", ""),
            connector_id=candidate.get("connector_id"),
            content_hash=candidate.get("content_hash"),
        )

    new_status = "discarded" if action == ResolutionAction.DISCARD else "resolved"
    resolved_at = utc_iso()
    # Optimistic pending->resolved transition (race-safe backstop against double-resolution).
    _review_repository.update_candidate(
        ctx.tenant_id,
        candidate_id,
        {
            "status": new_status,
            "resolution": action.value,
            "resolved_by": ctx.user_id,
            "resolved_at": resolved_at,
            "resolution_reason": body.reason or "",
            "resulting_asset_id": resulting_asset_id,
        },
        expected_status="pending",
    )

    publish_event(
        DuplicateReviewResolved(
            tenant_id=ctx.tenant_id,
            candidate_id=candidate_id,
            resolution=action.value,
            scope=scope,
            canonical_asset_id=canonical_asset_id,
            resulting_asset_id=resulting_asset_id,
            previous_status="pending",
            new_status=new_status,
            reason=body.reason or "",
            resolved_by=ctx.user_id,
            connector_id=candidate.get("connector_id", "") or "",
        )
    )

    return json_response(
        data={
            "candidateId": candidate_id,
            "resolution": action.value,
            "status": new_status,
            "resultingAssetId": resulting_asset_id or None,
            "canonicalAssetId": canonical_asset_id or None,
        }
    )
