"""The tenant's satellite accounts and Regions, read from the config domain's API.

Satellites belong to the config domain. The connectors domain needs them to place a
connector (which Region and account its bucket's Worker runs in) and to reach that
account (the provisioning role and its external id), so it reads them through
``GET /config/settings/regions`` on its own service identity
(``SERVICE#connectors-service``, granted ``config:read``), scoped by ``X-Tenant-ID`` —
never from the config table.

Each satellite is returned as the API sends it (camelCase): ``satelliteId``,
``region``, ``accountId``, ``type``, ``status``, ``displayName``,
``provisioningRoleArn``, ``executionRoleArn``, ``externalId``.

A failure reads as "no satellites", which every caller already handles as "use the
primary account and Region" and logs. That is the behaviour the table read had when
the config table was unavailable.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

_SOURCE_SERVICE = "connectors-service"
_TIMEOUT_SECONDS = 5


def _signed_get(url: str, tenant_id: str) -> dict[str, Any] | None:
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        "X-Source-Service": _SOURCE_SERVICE,
    }
    try:
        request = AWSRequest(method="GET", url=url, headers=headers)
        credentials = BotocoreSession().get_credentials()
        if credentials is None:
            return None
        # The identity proof plus SigV4: the authorizer binds the caller by its role.
        sign_platform_request(
            request,
            credentials=credentials.get_frozen_credentials(),
            region=os.environ.get("AWS_REGION", "us-east-1"),
        )
        signed = urllib.request.Request(url, headers=dict(request.headers), method="GET")  # noqa: S310  # nosec B310
        with urllib.request.urlopen(signed, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
            return json.loads(response.read().decode() or "{}")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        # A 403 here means this service's registry identity lacks config:read: a
        # deployment problem, logged loudly, never the caller's failure.
        logger.warning("Satellite directory read failed", extra={"url": url, "error": str(exc)})
        return None


def list_satellites(tenant_id: str) -> list[dict[str, Any]]:
    """Every satellite registered for the tenant (any status), or ``[]``."""
    if not tenant_id or not base_url_configured():
        return []
    body = _signed_get(service_url(ServicePaths.CONFIG, "/settings/regions"), tenant_id)
    data = (body or {}).get("data", body) if isinstance(body, dict) else None
    satellites = data.get("satellites") if isinstance(data, dict) else data
    if not isinstance(satellites, list):
        return []
    return [s for s in satellites if isinstance(s, dict) and s.get("type") != "primary"]


def active_satellites(tenant_id: str) -> list[dict[str, Any]]:
    """The tenant's active satellites."""
    return [s for s in list_satellites(tenant_id) if s.get("status") == "active"]


def satellite_for_account(
    tenant_id: str, account_id: str, *, active_only: bool = True
) -> dict[str, Any] | None:
    """The tenant's satellite for an AWS account, or ``None``.

    ``active_only=False`` is for teardown: a connector in a satellite that is being
    decommissioned must still be deprovisioned there.
    """
    satellites = active_satellites(tenant_id) if active_only else list_satellites(tenant_id)
    return next((s for s in satellites if s.get("accountId") == account_id), None)
