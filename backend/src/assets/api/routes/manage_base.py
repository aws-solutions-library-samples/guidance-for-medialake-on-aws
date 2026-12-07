"""PATCH /assets/<asset_id>/base — an asset's description and tags (``descriptive.base``).

Body ``{description?, tags? | addTags?/removeTags?, expectedVersion}``. The write is a
user metadata patch on ``descriptive.base`` (``apply_metadata_patch``), so it needs
what any metadata write needs: the ``assets:update`` route permission and the
``write`` metadata grant on ``descriptive.base`` (the seeded Editor and Admin hold it
through ``*``). It is fenced to active assets and versioned like any namespace;
``expectedVersion`` is the ``base.version`` the caller read, and a write based on an
older version is ``409 VERSION_CONFLICT``. Tag additions and removals are applied to
that version, so two editors cannot silently drop each other's tags.

The response is the new ``base`` block. If the tenant set ``descriptive.base`` to a
review write mode the edit is held as a candidate: ``state`` is ``candidate`` and
``base`` still shows production.
"""

from __future__ import annotations

import os

from aws_lambda_powertools.event_handler.exceptions import BadRequestError, NotFoundError
from domain.base_metadata import BASE_NAMESPACE, base_value, base_view
from domain.metadata_enforcement import MetadataGrantDenied, MetadataTooLarge
from domain.metadata_events import user_write_events
from domain.metadata_service import MetadataVersionConflict, apply_metadata_patch
from domain.models import UpdateBaseMetadataRequest
from handler import app, tracer
from infra.repositories import AssetRepository, WriteConflict
from routes.manage_metadata import (
    _caller_grants,
    _forbidden_response,
    _validation_error_response,
    _validator,
    _write_mode_resolver,
)

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ConflictError, MediaLakeError, PayloadTooLargeError
from shared_utilities.time_utils import utc_iso

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


def _requested_fields(body: UpdateBaseMetadataRequest, current: dict) -> dict:
    """The ``descriptive.base`` fields this request sets, from the version it read."""
    if body.tags is not None and (body.add_tags or body.remove_tags):
        raise BadRequestError("Send either tags or addTags/removeTags, not both")
    fields: dict = {}
    if body.description is not None:
        fields["description"] = body.description
    if body.tags is not None:
        fields["tags"] = body.tags
    elif body.add_tags or body.remove_tags:
        # Case-insensitive like the stored tags; the fixed model normalizes again.
        remove = {t.strip().lower() for t in body.remove_tags or []}
        kept = [t for t in current.get("tags") or [] if t not in remove]
        fields["tags"] = kept + list(body.add_tags or [])
    if not fields:
        raise BadRequestError("Nothing to update: send description, tags, addTags or removeTags")
    return fields


@app.patch("/assets/<asset_id>/base")
@tracer.capture_method
def update_base_metadata(asset_id: str):
    """Change an asset's description and/or tags."""
    ctx = get_current_context()
    body = parse_request_body(app, UpdateBaseMetadataRequest)

    core = _repository.find_meta_core(ctx.tenant_id, asset_id)
    if core is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    fields = _requested_fields(body, base_value(core))

    try:
        result = apply_metadata_patch(
            _repository,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            patch={BASE_NAMESPACE: fields},
            user_id=ctx.user_id,
            created_by_type=getattr(ctx, "principal_type", "user"),
            validator=_validator,
            write_mode_resolver=_write_mode_resolver,
            grants=_caller_grants(ctx),
            resource_tenant_id=ctx.tenant_id,
            grant_tenant_id=ctx.tenant_id,
            scope="asset",
            expected_versions={BASE_NAMESPACE: body.expected_version},
        )
    except MetadataGrantDenied as exc:
        return _forbidden_response(str(exc))
    except MetadataVersionConflict as exc:
        raise MediaLakeError(
            str(exc),
            error_code="VERSION_CONFLICT",
            status_code=409,
            details={
                "assetId": asset_id,
                "namespace": exc.namespace,
                "expectedVersion": exc.expected,
                "currentVersion": exc.current,
            },
        ) from exc
    except MetadataTooLarge as exc:
        raise PayloadTooLargeError(str(exc)) from exc
    except WriteConflict as exc:
        raise ConflictError(str(exc)) from exc
    if not result.ok:
        return _validation_error_response(result.validation_errors)

    for event in user_write_events(
        tenant_id=ctx.tenant_id,
        asset_id=asset_id,
        user_id=ctx.user_id,
        principal_type=getattr(ctx, "principal_type", None),
        compliance_status=result.compliance_status.value,
        results=result.results or [],
        at=utc_iso(),
    ):
        publish_event(event)

    entry = next(iter(result.results or []), {})
    updated = result.updated_core or core
    alias = _repository.get_meta_alias(ctx.tenant_id, asset_id, BASE_NAMESPACE)
    return json_response(
        data={
            "assetId": asset_id,
            "state": entry.get("state"),
            "base": base_view(updated, alias),
        }
    )
