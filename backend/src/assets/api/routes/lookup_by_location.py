"""GET /assets/by-location?rootId=&key= — the asset at a storage root and key."""

import os

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.storage_roots import resolve_location
from handler import app, tracer
from infra.repositories import AssetRepository
from infra.root_directory import RootDirectory
from infra.storage_root_repository import StorageRootRepository

from shared_utilities import get_current_context, json_response

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_roots = RootDirectory(StorageRootRepository(os.environ.get("ASSETS_TABLE_NAME", "")))


@app.get("/assets/by-location")
@tracer.capture_method
def lookup_by_location():
    """Resolve ``rootId`` + ``key`` to {assetId, representationId, componentId, locationId}.

    The key is matched byte for byte (send it URL-encoded). A root the tenant does not
    have, or a key outside it, is a 422, so a lookup can never probe another tenant's
    or another connector's objects.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    root_id = params.get("rootId") or ""
    key = params.get("key") or ""
    if not root_id or not key:
        raise BadRequestError("Missing required query parameters: rootId and key")

    location = resolve_location(_roots.get(ctx.tenant_id, root_id), root_id=root_id, key=key)
    item = _repository.find_by_location(ctx.tenant_id, location.provider, location.uri)
    if not item:
        raise NotFoundError("No asset at this location")

    if item.get("pending_review"):
        # A quarantined duplicate-review candidate holds this uri — there is no
        # Asset yet. Surface the distinct pending state instead of crashing on the
        # pointer's PK (it has no #ASSET# segment — this 502'd every sync/Explorer
        # lookup of a pending object on a dev environment). Feeds the "pending duplicate
        # review" Explorer state and lets sync skip instead of re-relaying.
        return json_response(
            data={
                "assetId": None,
                "pendingReview": True,
                "decision": "duplicate_review",
                "candidateId": item.get("candidate_id"),
            }
        )

    asset_id = item["PK"].split("#ASSET#", 1)[1]
    return json_response(
        data={
            "assetId": asset_id,
            "representationId": item.get("representation_id"),
            "componentId": item.get("component_id"),
            "locationId": item.get("location_id"),
            # The object version currently registered, and every version this
            # location has seen, so a sync can tell a changed object from a known
            # one. Absent for unversioned objects.
            "objectVersionId": item.get("object_version_id"),
            "knownObjectVersionIds": list(item.get("known_object_version_ids") or []),
        }
    )
