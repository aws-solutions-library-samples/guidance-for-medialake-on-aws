"""PATCH /permissions/<ps_id> — Update an existing permission set."""

from aws_lambda_powertools import Tracer
from aws_lambda_powertools.event_handler import Response
from domain.services import PermissionsService
from handler import app
from infra.namespace_lookup import existing_namespaces
from infra.repositories import PermissionsRepository
from infra.tenant_admins import tenant_admins_or_none
from serializers import serialize_permission_set

from models import UpdatePermissionSetRequest
from shared_utilities import get_current_context, json_response, parse_request_body

tracer = Tracer()


@app.patch("/permissions/<ps_id>")
@tracer.capture_method
def update_permission_set(ps_id: str):
    """Update a permission set.

    Supports If-Match/ETag optimistic concurrency. If the If-Match header
    is present, it must match the current version or a 412 is returned.
    If omitted, the update proceeds unconditionally.
    """
    ctx = get_current_context()
    body = parse_request_body(app, UpdatePermissionSetRequest)

    repo = PermissionsRepository()
    service = PermissionsService(
        repository=repo,
        existing_namespaces=existing_namespaces,
        admins=tenant_admins_or_none(),
    )

    # Fetch current to check ETag before delegating to service
    ps = service.get_permission_set(ctx.tenant_id, ps_id)

    # If-Match / ETag optimistic concurrency check
    headers = app.current_event.headers or {}
    if_match = headers.get("If-Match") or headers.get("if-match")
    if if_match is not None:
        expected_version = if_match.strip('"')
        if str(ps.version) != expected_version:
            from shared_utilities import error_response

            return error_response(
                status_code=412,
                code="PRECONDITION_FAILED",
                message="ETag mismatch — the permission set was modified by another request",
            )

    updated_ps = service.update_permission_set(
        tenant_id=ctx.tenant_id,
        ps_id=ps_id,
        name=body.name,
        description=body.description,
        permissions=body.permissions,
        user_id=ctx.user_id,
        # The actor's own scopes gate modifying a system/platform set — the
        # service raises ForbiddenError (403) if this actor lacks platform
        # authority. Scopes come from the token context only, never the body.
        actor_scopes=ctx.permissions,
        pipeline_grants=(
            [g.model_dump() for g in body.pipeline_grants]
            if body.pipeline_grants is not None
            else None
        ),
        # ``None`` means the payload did not touch metadata_grants → no
        # escalation-guard check and the field is left unchanged. A present list
        # (incl. empty) triggers the metadata-grants escalation guard against ``actor_scopes``.
        metadata_grants=(
            [g.model_dump(exclude_none=True) for g in body.metadata_grants]
            if body.metadata_grants is not None
            else None
        ),
    )

    # The repo advances ``updated_ps.version`` in-memory to the persisted value
    # on a successful conditional write, so the serialized version IS the stored
    # version — no compensating ``+1`` here (the response
    # version/ETag must equal the persisted version).
    data = serialize_permission_set(updated_ps)

    response = json_response(data=data)

    # Include updated ETag header (matches the persisted version).
    if isinstance(response, Response):
        response.headers["ETag"] = f'"{updated_ps.version}"'
    return response
