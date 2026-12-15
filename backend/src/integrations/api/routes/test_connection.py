"""POST /integrations/<integration_id>/test — Test an integration's connection.

The integration's provider probe (``domain/probes.py``, registered in
``infra/probes/``) decides what is checked. The optional body carries
expectations: ``{"expect": {"purpose": "write", "requiredScopes": [...],
"sameEndpointAs": "<integration id>"}}``; ``purpose`` is ``read``, ``write`` or
``webhook``. Without a body the route answers as it
always has.

"""

from typing import Annotated, Literal

from aws_lambda_powertools import Logger
from domain.probes import ProbeExpectations
from domain.services import IntegrationNotFoundError
from handler import app, integration_service, tracer
from pydantic import Field, StringConstraints

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.models import BaseRequest

logger = Logger(child=True)

ScopeToken = Annotated[
    str, StringConstraints(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:/-]+$")
]


class ConnectionExpectationsRequest(BaseRequest):
    """What the credential must be able to do; every field optional."""

    purpose: Literal["read", "write", "webhook", "webhook_signing"] | None = None
    required_scopes: list[ScopeToken] = Field(default_factory=list, max_length=20)
    same_endpoint_as: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,64}$")


class TestConnectionRequest(BaseRequest):
    """Request body for POST /integrations/<id>/test (optional)."""

    __test__ = False  # not a pytest test class

    expect: ConnectionExpectationsRequest | None = None


def _expectations(body: TestConnectionRequest) -> ProbeExpectations:
    if body.expect is None:
        return ProbeExpectations.NONE
    return ProbeExpectations(
        purpose=body.expect.purpose,
        required_scopes=frozenset(body.expect.required_scopes),
        same_endpoint_as=body.expect.same_endpoint_as,
    )


@app.post("/integrations/<integration_id>/test")
@tracer.capture_method
def test_connection(integration_id: str):
    """Test an integration's connection with its provider's probe."""
    ctx = get_current_context()
    if not (ctx.tenant_id or "").strip():
        return error_response(
            status_code=400,
            code="VALIDATION_ERROR",
            message="Tenant context is required (X-Tenant-ID for service callers)",
        )

    body = parse_request_body(app, TestConnectionRequest)

    try:
        result = integration_service.test_connection(ctx, integration_id, _expectations(body))
    except IntegrationNotFoundError:
        return error_response(
            status_code=404,
            code="INTEGRATION_NOT_FOUND",
            message=f"Integration {integration_id} not found",
        )

    return json_response(data=result.model_dump(mode="json"))
