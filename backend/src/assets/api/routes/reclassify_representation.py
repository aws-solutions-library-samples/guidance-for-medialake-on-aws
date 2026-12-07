"""PATCH /assets/<asset_id>/representations/<rep_id> — reclassify (promote) a representation.

Zero-copy promote: changes purposes/technical classification with NO version bump.
Used by node middleware (e.g. MediaInfo) to add purposes like `original` to an
ingested `source_original` rep.
"""

import json

from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.events import RepresentationReclassified
from domain.provider_facts import ProviderFactsInvalid
from domain.purposes import PurposeForbiddenError
from domain.representation_service import reclassify_representation
from domain.source_renditions import (
    READ_ONLY_MESSAGE,
    SOURCE_RENDITION_READ_ONLY,
    RenditionReadOnly,
)
from domain.technical import TechnicalInvalid
from handler import app, tracer
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, parse_request_body
from shared_utilities.api_helpers import error_response
from shared_utilities.config_utils import get_env
from shared_utilities.events import publish_event
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

# REQUIRED (no fallback): a missing table name must fail at cold start, not
# surface as a DynamoDB validation error on the first request.
_repository = AssetRepository(get_env("ASSETS_TABLE_NAME", required=True))


class _ReclassifyRequest(BaseRequest):
    addPurposes: list[str] | None = None
    removePurposes: list[str] | None = None
    technical: dict | None = None
    status: str | None = None


@app.patch("/assets/<asset_id>/representations/<rep_id>")
@tracer.capture_method
def reclassify_representation_route(asset_id: str, rep_id: str):
    """Reclassify (promote) a representation's purposes / technical metadata."""
    ctx = get_current_context()
    req = parse_request_body(app, _ReclassifyRequest)

    # At least one change field must be present.
    # Empty lists count as "not a change": addPurposes=[] alone is a no-op.
    has_add = bool(req.addPurposes)
    has_remove = bool(req.removePurposes)
    has_technical = req.technical is not None
    has_status = req.status is not None
    if not (has_add or has_remove or has_technical or has_status):
        raise BadRequestError(
            "At least one of addPurposes, removePurposes, technical, or status is required"
        )

    try:
        result = reclassify_representation(
            asset_id=asset_id,
            representation_id=rep_id,
            add_purposes=req.addPurposes or [],
            remove_purposes=req.removePurposes or [],
            technical=req.technical,
            status=req.status,
            tenant_id=ctx.tenant_id,
            repo=_repository,
        )
    except LookupError as exc:
        raise NotFoundError(str(exc)) from exc
    except RenditionReadOnly:
        return error_response(409, SOURCE_RENDITION_READ_ONLY, READ_ONLY_MESSAGE)
    except TechnicalInvalid as exc:
        return error_response(400, "VALIDATION_ERROR", str(exc), field=exc.field)
    except ProviderFactsInvalid as exc:
        return error_response(400, "PROVIDER_FACTS_INVALID", str(exc), field=exc.field)
    except PurposeForbiddenError as exc:
        return error_response(
            422,
            "REPRESENTATION_PURPOSE_FORBIDDEN",
            str(exc),
        )

    publish_event(
        RepresentationReclassified(
            asset_id=asset_id,
            tenant_id=ctx.tenant_id,
            representation_id=rep_id,
            added_purposes=req.addPurposes or [],
            removed_purposes=req.removePurposes or [],
            purposes=result["purposes"],
            technical_changed=result["technical_changed"],
            version_id=result["version_id"],
            produced_by={"kind": "node_run"},
        )
    )

    body = {
        "data": {
            "assetId": result["asset_id"],
            "representationId": result["representation_id"],
            "purposes": result["purposes"],
            "versionId": result["version_id"],
            "technicalChanged": result["technical_changed"],
            "updatedAt": utc_iso(),
        },
        "meta": {"correlationId": ctx.correlation_id},
    }
    return Response(
        status_code=200,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(body, default=str),
    )
