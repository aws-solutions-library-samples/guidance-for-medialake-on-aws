"""The webhooks service's connector-endpoint routes, as the connectors service calls them.

A webhook-mode connector's store posts to an endpoint record in the webhooks service,
which the ingress verifies against the connector's key and routes to the connector's
hooks queue. Only the connectors service mints and changes those records:
``POST``, ``PATCH`` and ``DELETE /webhooks/connector-endpoints[/{id}]``, IAM SigV4 as
``connectors-service`` with the capabilities ``webhooks.connectors:create|update|delete``
(the pattern of :mod:`integration_lookup`). The answers carry the endpoint's id, public
URL and status, never a key.

Every call is bounded and never retried here: the routes that pause, resume and revoke
on the request path (5 s) must answer inside API Gateway's limit, and a caller that
needs a retry (the asynchronous deactivation) makes it itself.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from shared_utilities.http_client import RETRY_DISABLED, HttpClient, HttpClientConfig
from shared_utilities.http_exceptions import HttpClientError, HttpNotFoundError
from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

__all__ = [
    "ConnectorEndpoint",
    "EndpointCallFailed",
    "create_endpoint",
    "delete_endpoint",
    "set_endpoint_profile_context",
    "set_endpoint_status",
]

_SOURCE_SERVICE = "connectors-service"
#: The request-path calls (pause, resume, revoke) answer inside the route's budget.
REQUEST_TIMEOUT_SECONDS = 5
#: Creation runs in the provisioning worker, with a cold webhooks API to allow for.
CREATE_TIMEOUT_SECONDS = 15


class EndpointCallFailed(Exception):
    """The webhooks service refused the call or did not answer."""

    def __init__(self, message: str, *, status: int | None = None, code: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class ConnectorEndpoint:
    endpoint_id: str
    url: str
    status: str
    #: The record already existed (the route is idempotent per connector).
    existing: bool = False


def _client(url: str, timeout: int) -> HttpClient:
    # propagate_context=False: HttpClient would otherwise add its own X-Tenant-Id after
    # the request was signed.
    return HttpClient(
        HttpClientConfig(
            service_name="webhooks-connector-endpoints",
            base_url=url,
            timeout_seconds=timeout,
            retry_policy=RETRY_DISABLED,
            propagate_context=False,
        )
    )


def _call(
    method: str, tenant_id: str, suffix: str, body: dict[str, Any] | None, *, timeout: int
) -> tuple[int, dict[str, Any]]:
    if not base_url_configured():
        raise EndpointCallFailed("the platform API base URL is not configured")
    from shared_utilities.service_signing import signed_platform_headers

    url = service_url(ServicePaths.WEBHOOKS, f"/connector-endpoints{suffix}")
    payload = json.dumps(body, separators=(",", ":")).encode() if body is not None else None
    headers = signed_platform_headers(
        method,
        url,
        headers={
            "Content-Type": "application/json",
            "X-Source-Service": _SOURCE_SERVICE,
            "X-Tenant-ID": tenant_id,
        },
        body=payload or b"",
        region=os.environ.get("AWS_REGION", "us-east-1"),
    )
    try:
        response = _client(url, timeout).request(method, "", headers=headers, data=payload)
    except HttpNotFoundError as exc:
        raise EndpointCallFailed("not found", status=404, code="not_found") from exc
    except HttpClientError as exc:
        raise EndpointCallFailed(
            type(exc).__name__, status=getattr(exc, "upstream_status_code", None)
        ) from exc
    try:
        answer = response.json()
    except ValueError as exc:
        raise EndpointCallFailed("malformed connector endpoint response") from exc
    data = answer.get("data") if isinstance(answer, dict) else None
    return int(getattr(response, "status_code", 200) or 200), data if isinstance(data, dict) else {}


def _endpoint(status: int, data: dict[str, Any]) -> ConnectorEndpoint:
    endpoint_id, url = data.get("endpointId"), data.get("url")
    if not (isinstance(endpoint_id, str) and endpoint_id and isinstance(url, str) and url):
        raise EndpointCallFailed("connector endpoint response without an id and url")
    return ConnectorEndpoint(
        endpoint_id=endpoint_id,
        url=url,
        status=str(data.get("status") or ""),
        existing=status == 200,
    )


def create_endpoint(
    tenant_id: str,
    *,
    connector_id: str,
    queue_url: str,
    secret_arn: str | None,
    profile: str | None = None,
) -> ConnectorEndpoint:
    """Mint (or return) the connector's endpoint for its hooks queue and key secret.

    ``profile`` names the type's endpoint profile in the webhooks service; left out, the
    service's default applies (the profile every caller used before profiles existed).
    ``secret_arn`` is the secret the profile reads its key from: the connector's own key
    secret, or the integration's when the type's keys live there. It is left out (``None``)
    for a profile that proves the sender another way and has no secret; the webhooks
    service refuses a secret for such a profile.
    """
    body: dict[str, Any] = {"connectorId": connector_id, "queueUrl": queue_url}
    if secret_arn:
        body["secretArn"] = secret_arn
    if profile:
        body["profile"] = profile
    status, data = _call("POST", tenant_id, "", body, timeout=CREATE_TIMEOUT_SECONDS)
    return _endpoint(status, data)


def set_endpoint_profile_context(
    tenant_id: str, endpoint_id: str, context: Mapping[str, str]
) -> ConnectorEndpoint:
    """Set the values the endpoint's profile builds its policy from (``audience``, ``sender``).

    Only after the create: the audience is the endpoint's own address. Until it is set the
    endpoint refuses every delivery. Fields not sent keep their stored value.
    """
    code, data = _call(
        "PATCH",
        tenant_id,
        f"/{quote(endpoint_id, safe='')}",
        {"profileContext": dict(context)},
        timeout=CREATE_TIMEOUT_SECONDS,
    )
    return _endpoint(code, data)


def set_endpoint_status(
    tenant_id: str, endpoint_id: str, status: str, *, timeout: int = REQUEST_TIMEOUT_SECONDS
) -> ConnectorEndpoint:
    """``active`` or ``paused`` (``paused`` answers the store ``503`` + ``Retry-After``)."""
    code, data = _call(
        "PATCH",
        tenant_id,
        f"/{quote(endpoint_id, safe='')}",
        {"status": status},
        timeout=timeout,
    )
    return _endpoint(code, data)


def delete_endpoint(
    tenant_id: str, endpoint_id: str, *, timeout: int = REQUEST_TIMEOUT_SECONDS
) -> None:
    """Revoke the endpoint (a tombstone the ingress answers ``404``). An endpoint that
    is already gone counts as revoked."""
    try:
        _call("DELETE", tenant_id, f"/{quote(endpoint_id, safe='')}", None, timeout=timeout)
    except EndpointCallFailed as exc:
        if exc.status == 404:
            return
        raise
