"""GET /permissions/<ps_id> — Retrieve a single permission set."""

from aws_lambda_powertools import Tracer
from aws_lambda_powertools.event_handler import Response
from domain.services import PermissionsService
from handler import app
from infra.repositories import PermissionsRepository
from serializers import serialize_permission_set

from shared_utilities import get_current_context, json_response

tracer = Tracer()


@app.get("/permissions/<ps_id>")
@tracer.capture_method
def get_permission_set(ps_id: str):
    """Get a permission set by ID.

    Returns the permission set with an ETag header derived from the version.
    """
    ctx = get_current_context()

    service = PermissionsService(repository=PermissionsRepository())
    ps = service.get_permission_set(ctx.tenant_id, ps_id)

    response = json_response(data=serialize_permission_set(ps))

    # Include ETag header derived from version number
    if isinstance(response, Response):
        response.headers["ETag"] = f'"{ps.version}"'
    return response
