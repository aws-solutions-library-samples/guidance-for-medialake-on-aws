"""POST /assets/<asset_id>/representations — register an additive representation (proxy/derivative)."""

import json

from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.events import (
    ObjectIngested,
    RepresentationReaffirmed,
    RepresentationRegistered,
    RepresentationSuperseded,
)
from domain.provider_facts import ProviderFactsInvalid
from domain.purposes import PurposeForbiddenError
from domain.representation_request import RegisterRepresentationRequest
from domain.representation_service import (
    RepresentationContentHashRequiredError,
    register_representation,
)
from domain.source_renditions import declares_rendition
from domain.technical import TechnicalInvalid
from handler import app, tracer
from infra.execution_verifier import PipelineExecutionVerifier
from infra.location_resolver import LocationResolver
from infra.repositories import AssetRepository
from infra.root_directory import RootDirectory
from infra.storage_root_repository import StorageRootRepository

from shared_utilities import get_current_context, parse_request_body
from shared_utilities import provenance as provenance_contract
from shared_utilities.agent_runs import verified_agent_run_for
from shared_utilities.api_helpers import error_response
from shared_utilities.config_utils import get_env
from shared_utilities.events import publish_event
from shared_utilities.time_utils import utc_iso

# REQUIRED (no fallback): a missing table name must fail at cold start, not
# surface as a DynamoDB validation error on the first request.
_repository = AssetRepository(get_env("ASSETS_TABLE_NAME", required=True))
_locations = LocationResolver(
    RootDirectory(StorageRootRepository(get_env("ASSETS_TABLE_NAME", required=True)))
)
_execution_verifier = PipelineExecutionVerifier()

SOURCE_ORIGINAL = "source/original"


def _provenance_of(ctx, req) -> dict:
    """The ONE provenance stamp for this registration (contract `provenance`).

    A node-run registration is verified against the Pipelines service like a
    metadata write; the stamp carries the writer run snapshot, the body's
    contributions (a model that rendered the representation) and what it was
    derived from. A registration by a person or api key names them.
    """
    produced_by = req.produced_by
    run_id = (produced_by.node_run_id if produced_by else None) or None
    writer_run = None
    if run_id:
        verification = _execution_verifier.verify(ctx.tenant_id, run_id)
        writer_run = verification.writer_run
    derived_from = []
    if req.derived_from is not None:
        derived_from.append({"kind": "representation", "id": req.derived_from.representation_id})
    return provenance_contract.stamp_for_write(
        principal_type=getattr(ctx, "principal_type", "user"),
        principal_id=getattr(ctx, "principal_id", "") or "",
        user_id=ctx.user_id or "",
        run_id=run_id,
        verified_writer_run=writer_run,
        contributions=produced_by.contributions if produced_by else None,
        derived_from=derived_from,
        written_at=utc_iso(),
        verified_agent_run=(
            None if run_id else verified_agent_run_for(ctx, source_service="asset-service")
        ),
    )


def _has_source_original(tenant_id: str, asset_id: str) -> bool:
    return any(
        SOURCE_ORIGINAL in (rep.get("purposes") or [])
        for rep in _repository.list_representations(tenant_id, asset_id)
    )


def _announce_file_entered(tenant_id: str, core: dict, req: RegisterRepresentationRequest) -> None:
    """The asset's first ``source/original`` arrived after its creation: its file has
    entered the catalog, so the connector-ingest announcement is released now.

    An asset minted over a file carries its ``source/original`` from the mint, and the
    connector's own ``ObjectIngested`` is what starts the default pipelines (proxies,
    technical metadata, posters). An asset minted WITHOUT one — a derived asset, whose
    media is its source's until a pipeline stages its range into a file — has no such
    announcement, so the default pipelines never see it. The moment a ``source/original``
    is registered on it is the moment its file exists, and the same source + detail shape
    the connector emits (``build_connector_ingest_pattern``: tenant_id / connector_id /
    asset_type / asset_sub_type) lets every provisioned trigger match unchanged — the
    precedent is the duplicate-review promotion, which releases the announcement a
    quarantine had suppressed.
    """
    component = req.components[0] if req.components else None
    location = component.locations[0] if component and component.locations else None
    fmt = str((component.format if component else "") or "")
    kind = str((component.kind if component else "") or "")
    publish_event(
        ObjectIngested(
            asset_id=str(core.get("asset_id") or ""),
            tenant_id=tenant_id,
            connector_id=str(core.get("connector_id") or ""),
            asset_type=str(core.get("asset_type") or ""),
            asset_sub_type=fmt,
            mime_type=f"{kind}/{fmt}" if kind in {"video", "audio", "image"} and fmt else "",
            size=req.size_bytes,
            storage_location=(
                {"provider": location.provider, "uri": location.uri} if location else {}
            ),
            ingest_origin="source_representation_registered",
        )
    )


@app.post("/assets/<asset_id>/representations")
@tracer.capture_method
def register_representation_route(asset_id: str):
    """Register an additive representation on an existing asset."""
    ctx = get_current_context()
    req = parse_request_body(app, RegisterRepresentationRequest)
    _locations.bind_all(ctx.tenant_id, [loc for comp in req.components for loc in comp.locations])

    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    if declares_rendition(req.representation_id, req.produced_by.kind if req.produced_by else None):
        # A source rendition is written only by the renditions route.
        return error_response(
            400,
            "VALIDATION_ERROR",
            "A source rendition is registered only by its source's connector "
            "(PUT /assets/{id}/source-renditions)",
            field="representationId",
        )
    had_source = SOURCE_ORIGINAL in req.purposes and _has_source_original(ctx.tenant_id, asset_id)

    provenance = _provenance_of(ctx, req)
    try:
        ids = register_representation(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            req=req,
            user_id=ctx.user_id,
            provenance=provenance,
        )
    except PurposeForbiddenError as exc:
        return error_response(
            422,
            "REPRESENTATION_PURPOSE_FORBIDDEN",
            str(exc),
        )
    except TechnicalInvalid as exc:
        return error_response(400, "VALIDATION_ERROR", str(exc), field=exc.field)
    except ProviderFactsInvalid as exc:
        return error_response(400, "PROVIDER_FACTS_INVALID", str(exc), field=exc.field)
    except RepresentationContentHashRequiredError as exc:
        return error_response(
            422,
            "REPRESENTATION_CONTENT_HASH_REQUIRED",
            str(exc),
            field="components[].contentHash",
        )

    if ids.get("overtaken"):
        # A render for an older source version than the derivative serves: kept
        # in its own slot, nothing current changed, so nothing is announced.
        pass
    elif ids["superseded_from"] is not None:
        # The act was a version bump, not a registration: the bytes under this identity
        # changed. Announcing it as Registered would tell consumers a new representation had
        # appeared when an existing one moved forward, and the Entity projector derives the
        # SUPERSEDES graph edge from this event — without it the version chain has no edge.
        publish_event(
            RepresentationSuperseded(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=ids["representation_id"],
                version_id=ids["version_id"],
                previous_version_id=ids["superseded_from"],
                content_hash=ids["content_hash"] or "",
                changelog="",
                # The incoming values describe the NEW version, which is what a consumer
                # labelling "run -> Analysis Master v2" needs.
                purposes=req.purposes,
                structure=req.structure,
                size_bytes=req.size_bytes,
                origin="register_run",
                created_by=ctx.user_id,
            )
        )
    elif not ids["created"]:
        # Same identity, same bytes: nothing appeared and nothing moved. Announced as
        # Reaffirmed, NOT Registered — a pipeline triggered on Registered must not
        # re-run because an upstream re-run re-registered an identical proxy, and a
        # producer that re-registers the purpose a consumer waits on must not fan out
        # forever. Attribution consumers (produced-asset ingest) still hear it: the run
        # did register this representation.
        publish_event(
            RepresentationReaffirmed(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=ids["representation_id"],
                purposes=req.purposes,
                structure=req.structure,
                version_id=ids["version_id"],
                size_bytes=req.size_bytes,
                components=ids["components"],
                origin="register_run",
                produced_by=(req.produced_by.to_event_dict() if req.produced_by else {}),
            )
        )
    else:
        publish_event(
            RepresentationRegistered(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                representation_id=ids["representation_id"],
                purposes=req.purposes,
                # The contract requires structure/version and defines components; all
                # three were previously omitted here even though every value is in
                # scope, which left the event unable to describe what was registered.
                structure=req.structure,
                version_id=ids["version_id"],
                size_bytes=req.size_bytes,
                derived_from=req.derived_from.stored() if req.derived_from else None,
                components=ids["components"],
                origin="manual",
                produced_by=(req.produced_by.to_event_dict() if req.produced_by else {}),
                provenance=provenance,
            )
        )
        if SOURCE_ORIGINAL in req.purposes and not had_source:
            _announce_file_entered(ctx.tenant_id, core, req)
    body = {
        "data": {
            "assetId": asset_id,
            "representationId": ids["representation_id"],
            # The outcome, so a caller can tell "created", "already current" and "superseded"
            # apart. Producers re-register on every pipeline run, and without this the
            # response to a no-op is indistinguishable from the response to a version bump,
            # leaving node logs unable to report what the run actually changed.
            "versionId": ids["version_id"],
            "created": ids["created"],
            "supersededFrom": ids["superseded_from"],
            "overtaken": bool(ids.get("overtaken")),
            "sourceVersionId": ids.get("source_version_id"),
            # This route hand-builds its body via json.dumps, so there is no
            # automatic camelCasing — the component keys are mapped explicitly.
            # The EVENT keeps the snake_case records (event detail is snake_case).
            "components": [
                {
                    "componentId": component["component_id"],
                    "kind": component["kind"],
                    "format": component["format"],
                }
                for component in ids["components"]
            ],
        },
        "meta": {"requestId": ctx.correlation_id},
    }
    return Response(
        status_code=201,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(body, default=str),
    )
