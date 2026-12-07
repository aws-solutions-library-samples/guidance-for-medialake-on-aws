"""POST /permissions — Create a new permission set."""

from aws_lambda_powertools import Tracer
from domain.services import PermissionsService
from handler import app
from infra.namespace_lookup import existing_namespaces
from infra.repositories import PermissionsRepository
from serializers import serialize_permission_set

from models import CreatePermissionSetRequest
from shared_utilities import get_current_context, json_response, parse_request_body

tracer = Tracer()


@app.post("/permissions")
@tracer.capture_method
def create_permission_set():
    """Create a new permission set.

    Validates permission strings against the shared constants registry,
    checks for duplicate names, and supports idempotency via header.
    """
    ctx = get_current_context()
    body = parse_request_body(app, CreatePermissionSetRequest)

    service = PermissionsService(
        repository=PermissionsRepository(), existing_namespaces=existing_namespaces
    )
    ps = service.create_permission_set(
        tenant_id=ctx.tenant_id,
        name=body.name,
        description=body.description,
        permissions=body.permissions,
        user_id=ctx.user_id,
        pipeline_grants=[g.model_dump() for g in body.pipeline_grants],
        # ``None`` when the create omits metadata_grants (no escalation-guard
        # check); a list (incl. empty) triggers the metadata-grants escalation guard. Scopes come
        # from the token context only, never the body.
        metadata_grants=(
            [g.model_dump(exclude_none=True) for g in body.metadata_grants]
            if body.metadata_grants is not None
            else None
        ),
        actor_scopes=ctx.permissions,
    )

    return json_response(data=serialize_permission_set(ps), status_code=201)
