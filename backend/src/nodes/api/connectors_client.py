"""Service-to-service client for the Connectors API.

Resolves connector options for node field dropdowns *without* requiring the
calling user to hold connector permissions. The request is signed with the
nodes service's own IAM identity (SigV4) and authenticated by the shared
custom authorizer as a SERVICE principal; the caller's tenant is forwarded via
the ``X-Tenant-ID`` header so results stay tenant-scoped.

This keeps domain boundaries intact — the nodes service calls the connector
service's public API rather than reading the connectors data store directly.
"""

import json
import os
import urllib.error
import urllib.request

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

_TIMEOUT_SECONDS = 10
_PAGE_LIMIT = 100


def list_connector_options(tenant_id: str) -> list[dict[str, str]]:
    """Return connector options as ``[{"id", "name"}]`` for a tenant.

    Calls ``GET /connectors`` on the shared API with SigV4 auth. Returns an
    empty list when the base URL is unset or the call fails so the node form
    degrades gracefully instead of erroring.

    Args:
        tenant_id: Tenant whose connectors should be listed (forwarded as
            the ``X-Tenant-ID`` header for the service-to-service call).
    """
    if not base_url_configured():
        logger.warning("Platform API base URL not set; returning empty connector options")
        return []

    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    url = f"{service_url(ServicePaths.CONNECTORS)}?limit={_PAGE_LIMIT}"
    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        # Names this caller to the shared custom authorizer's IAM strategy so it
        # resolves to SERVICE#nodes-api (allowedActions=["connectors:read",
        # "connectors:list"]). Signed below (part of the SigV4 canonical headers).
        "X-Source-Service": "nodes-api",
    }

    try:
        aws_request = AWSRequest(method="GET", url=url, headers=headers)
        session = BotocoreSession()
        raw_credentials = session.get_credentials()
        if raw_credentials is None:
            logger.error("No AWS credentials available for SigV4 signing")
            return []
        credentials = raw_credentials.get_frozen_credentials()
        sign_platform_request(
            aws_request, credentials=credentials, region=os.environ.get("AWS_REGION", "us-east-1")
        )

        req = urllib.request.Request(url, headers=dict(aws_request.headers), method="GET")
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS) as resp:  # noqa: S310  # nosec B310
            body = json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        logger.error("Failed to fetch connectors from Connectors Service", extra={"error": str(e)})
        return []

    data = body.get("data", {})
    items = data.get("items", []) if isinstance(data, dict) else []

    options: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        connector_id = item.get("connectorId") or item.get("id") or item.get("connector_id")
        name = item.get("name") or item.get("title") or connector_id
        if connector_id:
            options.append({"id": str(connector_id), "name": str(name)})
    return options
