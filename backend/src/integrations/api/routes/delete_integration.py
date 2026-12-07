"""DELETE /integrations/<integration_id> — Soft-delete an integration.

Checks if the integration is referenced by any inference provider in the
Models Service before allowing deletion. Returns 409 with the list of
providers using this integration if it's in use.

"""

import json as json_mod
import os
import urllib.request

from aws_lambda_powertools import Logger
from botocore.awsrequest import AWSRequest
from botocore.session import Session as BotocoreSession
from domain.services import IntegrationNotFoundError
from handler import app, integration_service, tracer
from infra.repositories import ConflictError

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
)
from shared_utilities.service_signing import sign_platform_request
from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)


def _get_providers_using_integration(tenant_id: str, integration_id: str) -> list[dict]:
    """Check if any inference provider references this integration.

    Calls GET /models/providers via the API Gateway with IAM SigV4 auth
    and filters providers whose credentialRef matches the integration ID.
    """
    if not base_url_configured():
        logger.warning("Platform API base URL not set, skipping provider reference check")
        return []

    try:
        session = BotocoreSession()
        credentials = session.get_credentials().get_frozen_credentials()
        region = os.environ.get("AWS_REGION", "us-east-1")

        url = service_url(ServicePaths.MODELS, "/providers")
        aws_request = AWSRequest(
            method="GET",
            url=url,
            headers={
                "Content-Type": "application/json",
                "X-Tenant-ID": tenant_id,
                # The service id this call acts as; the authorizer accepts it only
                # because the signed role (IntegrationServiceStack) is bound to it.
                "X-Source-Service": "integrations-service",
            },
        )
        sign_platform_request(aws_request, credentials=credentials, region=region)

        req = urllib.request.Request(
            url,
            method="GET",
            headers=dict(aws_request.headers),
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json_mod.loads(resp.read().decode())

        # Response shape: { data: { items: [...] } } or { data: [...] }
        data = body.get("data", {})
        if isinstance(data, dict):
            providers = data.get("items", [])
        elif isinstance(data, list):
            providers = data
        else:
            providers = []

        return [p for p in providers if p.get("credentialRef") == integration_id]

    except Exception as exc:
        logger.warning(
            "Error checking provider references",
            extra={"error": str(exc)},
        )
        return []


@app.delete("/integrations/<integration_id>")
@tracer.capture_method
def delete_integration(integration_id: str):
    """Soft-delete integration and schedule secret deletion.

    Returns 409 INTEGRATION_IN_USE if the integration is referenced
    by any inference provider.
    """
    ctx = get_current_context()

    # Check if any inference provider references this integration
    referencing_providers = _get_providers_using_integration(ctx.tenant_id, integration_id)

    if referencing_providers:
        return error_response(
            status_code=409,
            code="INTEGRATION_IN_USE",
            message="Cannot delete integration — it is referenced by inference providers",
            details=[
                {
                    "type": "inference_provider",
                    "id": p.get("providerId", ""),
                    "name": p.get("displayName", ""),
                }
                for p in referencing_providers
            ],
        )

    try:
        integration_service.delete_integration(ctx, integration_id)
    except IntegrationNotFoundError:
        return error_response(
            status_code=404,
            code="INTEGRATION_NOT_FOUND",
            message=f"Integration {integration_id} not found",
        )
    except ConflictError:
        return error_response(
            status_code=409,
            code="CONFLICT",
            message="Version mismatch — integration was modified",
        )

    return json_response(data={"integration_id": integration_id, "deleted": True})
