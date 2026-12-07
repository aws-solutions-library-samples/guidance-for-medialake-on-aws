"""Capability resolver.

POST /assets/<asset_id>/resolve         — request by ordered accepts[] + constraints
POST /assets/<asset_id>/resolve/frame   — one frame of a frame_sequence / sprite_index

Decision -> HTTP mapping uses the canonical wire codes (error-code-catalog):
  resolved     -> 200
  no_match     -> 404 REPRESENTATION_UNAVAILABLE (carries reason)
  archived     -> 409 ASSET_RESOLVE_ARCHIVED
  ambiguous    -> 409 ASSET_RESOLVE_AMBIGUOUS
  out_of_range -> 404 ASSET_RESOLVE_FRAME_OUT_OF_RANGE
  denied       -> 403 FORBIDDEN
"""

import json
import os

from aws_lambda_powertools.event_handler import Response, content_types
from domain.resolve_request import ResolveFrameRequest, ResolveRequest
from domain.resolve_service import resolve, resolve_frame
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response, parse_request_body

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


def _error(status: int, code: str, message: str, **extra) -> Response:
    error = {"code": code, "message": message, **extra}
    return Response(
        status_code=status,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"data": None, "error": error}, default=str),
    )


def _map_failure(result: dict, asset_id: str) -> Response:
    decision = result.get("decision")
    if decision == "ambiguous":
        return _error(
            409,
            "ASSET_RESOLVE_AMBIGUOUS",
            "This representation has multiple components and no single entry point; "
            'request components="all"',
            representationId=result.get("representation_id"),
        )
    if decision == "archived":
        # Distinct from REPRESENTATION_UNAVAILABLE on purpose: the bytes exist and the
        # fix is a retrieval, not a re-ingest. A caller that cannot tell the two apart
        # cannot choose between waiting and giving up. The message uses the glossary's
        # word ("retrieved"; "restore" means version restore or restore from trash) and
        # ``retrievePath`` names the route that brings the bytes back.
        rep_id = result.get("representation_id")
        return _error(
            409,
            "ASSET_RESOLVE_ARCHIVED",
            "The requested essence is offline and must be retrieved first",
            representationId=rep_id,
            archivedComponentIds=result.get("archived_component_ids", []),
            **(
                {"retrievePath": f"assets/{asset_id}/representations/{rep_id}/retrieve"}
                if rep_id
                else {}
            ),
        )
    if decision == "out_of_range":
        return _error(
            404, "ASSET_RESOLVE_FRAME_OUT_OF_RANGE", "Frame is outside the sequence range"
        )
    if decision == "denied":
        return _error(403, "FORBIDDEN", "Not authorized to resolve this representation")
    # no_match
    return _error(
        404,
        "REPRESENTATION_UNAVAILABLE",
        "No representation satisfies the request",
        reason=result.get("reason", "absent"),
        purposeRequested=result.get("purpose_requested", []),
        unavailableComponentIds=result.get("unavailable_component_ids", []),
    )


@app.post("/assets/<asset_id>/resolve")
@tracer.capture_method
def resolve_asset(asset_id: str):
    """Resolve an asset to a concrete, authorized copy by ordered accepts + constraints."""
    ctx = get_current_context()
    req = parse_request_body(app, ResolveRequest)

    result = resolve(_repository, tenant_id=ctx.tenant_id, asset_id=asset_id, req=req, ctx=ctx)
    if result.get("decision") == "source_only":
        # A derived asset still on air: nothing of its own to name, its source to play.
        return json_response(
            data={
                "representationId": None,
                "purpose": result["purpose"],
                "purposeRequested": result["purpose_requested"],
                "structure": "single_file",
                "primaryComponentId": None,
                "componentCount": 0,
                "components": [],
                "availability": "immediate",
                "playback": result["playback"],
            },
            preserve_keys={"components"},
        )
    if result.get("decision") != "resolved":
        return _map_failure(result, asset_id)

    # `components` is ALWAYS a list, length 1 for a single_file representation, so a
    # consumer never branches on structure to read its own input. `primaryComponentId`
    # is how a caller that wants one component finds it without picking by position.
    return json_response(
        data={
            "representationId": result["representation_id"],
            "purpose": result["purpose"],
            "purposeRequested": result["purpose_requested"],
            "structure": result["structure"],
            "primaryComponentId": result["primary_component_id"],
            "componentCount": result["component_count"],
            "components": result["components"],
            "availability": result["availability"],
            # Identity of the winning copy (see resolve_service.resolve). Additive; a
            # consumer that only wants bytes ignores them.
            "versionId": result.get("version_id"),
            "contentHash": result.get("content_hash"),
            # Whether a requested source pin found its generation,
            # and the source version the winner was made from.
            "sourcePinMatched": result.get("source_pin_matched"),
            "sourceVersionId": result.get("source_version_id"),
            "derivedFrom": result.get("derived_from"),
            # A live-source asset: the HLS descriptor {kind, live, manifestUrl}.
            **({"playback": result["playback"]} if result.get("playback") else {}),
        },
        # Component subtrees are keyed by producer-declared names (role
        # discriminators, sequence descriptors), so case-converting them would rename
        # the author's own fields on the way out. derivedFrom is a stored pointer
        # ({representation_id, asset_id?}) and is preserved for the same reason.
        preserve_keys={"components", "derivedFrom"},
    )


@app.post("/assets/<asset_id>/resolve/frame")
@tracer.capture_method
def resolve_asset_frame(asset_id: str):
    """Resolve a single frame by number or timecode (computation / index — no S3 LIST)."""
    ctx = get_current_context()
    req = parse_request_body(app, ResolveFrameRequest)

    result = resolve_frame(
        _repository,
        tenant_id=ctx.tenant_id,
        asset_id=asset_id,
        req=req,
        ctx=ctx,
    )
    if result.get("decision") != "resolved":
        return _map_failure(result, asset_id)

    return json_response(
        data={
            "representationId": result["representation_id"],
            "purpose": result["purpose"],
            "component": result["component"],
            "frameNumber": result["frame_number"],
            "location": result["location"],
            "timecode": result["timecode"],
        },
        preserve_keys={"component"},
    )
