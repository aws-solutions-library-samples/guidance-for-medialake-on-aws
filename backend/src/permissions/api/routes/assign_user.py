"""POST /permissions/<ps_id>/users — Assign a user to a permission set."""

from aws_lambda_powertools import Tracer
from domain.models import PrincipalType
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository

from models import AssignUserRequest
from shared_utilities import get_current_context, json_response, parse_request_body

tracer = Tracer()


@app.post("/permissions/<ps_id>/users")
@tracer.capture_method
def assign_user(ps_id: str):
    """Assign a user to a permission set.

    Validates the permission set exists, enforces the platform
    self-escalation guard (the assigner must already hold any ``platform.*``
    scope the set grants), then creates the assignment record. Identity,
    tenant, and the assigner's scopes come from the request context — never
    from the body.
    """
    ctx = get_current_context()
    body = parse_request_body(app, AssignUserRequest)

    service = PermissionsService(repository=PermissionsRepository())
    service.assign_principal(
        tenant_id=ctx.tenant_id,
        ps_id=ps_id,
        principal_type=PrincipalType.USER,
        principal_id=body.user_id,
        user_id=ctx.user_id,
        assigner_scopes=ctx.permissions,
    )

    return json_response(
        data={
            "permissionSetId": ps_id,
            "userId": body.user_id,
            "assignedBy": ctx.user_id,
        },
        status_code=201,
    )
