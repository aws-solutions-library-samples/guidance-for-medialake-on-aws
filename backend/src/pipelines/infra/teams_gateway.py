"""Is this person an admin of this team? Asked of the Teams service, never read from its table.

Used for one decision: who may lend a team's access to a pipeline as its run-as
(``domain.run_as``). The call is SigV4-signed on this service's own identity
(``pipelines-api``, which holds ``teams:read`` for this route only; the Teams Lambda
scopes the identity to ``admin-check``).

Every failure answers ``None``. The caller refuses on ``None``: a team whose admins cannot
be confirmed lends its access to nobody.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote, urlencode

import botocore.session
import requests
from aws_lambda_powertools import Logger
from botocore.awsrequest import AWSRequest

from shared_utilities.service_signing import sign_platform_request
from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

__all__ = ["team_admin_check"]

#: A settings save waits on this; a slow Teams service must not hold it open.
_TIMEOUT_SECONDS = 5.0

#: The service id this caller acts as. Must match the registry key in
#: ``infra/stacks/api_stack.py::_seed_service_registry``.
_SOURCE_SERVICE = "pipelines-api"


def _signed_request(method: str, url: str, *, timeout: float, tenant_id: str) -> requests.Response:
    """One SigV4-signed call to a platform service, as ``pipelines-api`` in ``tenant_id``.

    Its own small signer rather than the nodes-catalog client's: that client is confined
    to design-time and deploy-time modules (``test_catalog_boundaries``).
    """
    headers = {"X-Source-Service": _SOURCE_SERVICE, "X-Tenant-ID": tenant_id}
    credentials = botocore.session.Session().get_credentials()
    aws_request = AWSRequest(method=method, url=url, headers=headers)
    sign_platform_request(
        aws_request, credentials=credentials, region=os.environ.get("AWS_REGION", "us-east-1")
    )
    return requests.request(method, url, headers=dict(aws_request.headers), timeout=timeout)


def team_admin_check(
    tenant_id: str,
    user_id: str,
    team_id: str,
    *,
    request: Any = _signed_request,
    configured: Any = base_url_configured,
) -> bool | None:
    """``True`` or ``False`` as the Teams service answers; ``None`` when it could not."""
    if not tenant_id or not user_id or not team_id or not configured():
        return None
    try:
        url = service_url(ServicePaths.TEAMS, f"/{quote(team_id, safe='')}/admin-check")
        query = urlencode({"tenantId": tenant_id, "userId": user_id})
        response = request("GET", f"{url}?{query}", timeout=_TIMEOUT_SECONDS, tenant_id=tenant_id)
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        logger.warning(
            "Team admin lookup failed", extra={"team_id": team_id, "error": type(exc).__name__}
        )
        return None
    if response.status_code != 200:
        logger.warning(
            "Team admin lookup refused",
            extra={"team_id": team_id, "status_code": response.status_code},
        )
        return None
    try:
        payload = response.json()
    except ValueError:
        return None
    data = payload.get("data", payload) if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("isAdmin"), bool):
        return None
    return data["isAdmin"]
