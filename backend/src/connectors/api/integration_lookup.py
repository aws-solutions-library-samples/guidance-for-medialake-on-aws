"""What the integrations service says about an integration a connector's settings name.

The connectors service never reads the integrations table. It asks the integrations
service's capability-gated resolve route (``POST /integrations/{id}/resolve``, IAM
SigV4 as ``connectors-service`` holding ``integrations.credentials:resolve``), the
same call the pipelines deploy worker makes to bind a node's ``integration_reference``.
The answer is metadata — provider, auth method, type, status — never the secret.

It also asks the integrations service's connection test
(``POST /integrations/{id}/test``, capability ``integrations:test``) when a declared
integration check is due (:func:`test_integration`). The answer is pass or fail, a
reason code and a message, never a secret; the connectors service never reads one.

Fail closed: a connector is not created or changed on a word the integrations service
did not give.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from domain.integration_fit import IntegrationFit
from shared_utilities.http_client import RETRY_DISABLED, HttpClient, HttpClientConfig
from shared_utilities.http_exceptions import HttpClientError, HttpNotFoundError
from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

__all__ = [
    "IntegrationLookupError",
    "IntegrationLookupUnavailable",
    "IntegrationTestOutcome",
    "integration_secret_arn",
    "lookup_integration",
    "test_integration",
]

_SOURCE_SERVICE = "connectors-service"
_TIMEOUT_SECONDS = 8
#: The probe's own budget is 12 s; this covers it plus a cold start of the integrations
#: API, and stays under API Gateway's 29 s and this Lambda's 35 s.
_TEST_TIMEOUT_SECONDS = 20


class IntegrationLookupError(Exception):
    """The integration cannot be used: it does not exist or is not active."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class IntegrationLookupUnavailable(Exception):
    """The integrations service did not answer; nothing can be decided."""


def _resolve(tenant_id: str, integration_id: str) -> dict[str, Any]:
    """The integrations service's resolve answer (``data``) for an integration."""
    if not base_url_configured():
        raise IntegrationLookupUnavailable("the platform API base URL is not configured")
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session
    from shared_utilities.service_signing import sign_platform_request

    url = service_url(ServicePaths.INTEGRATIONS, f"/{quote(integration_id, safe='')}/resolve")
    payload = b"{}"
    headers = {
        "Content-Type": "application/json",
        "X-Source-Service": _SOURCE_SERVICE,
        "X-Tenant-ID": tenant_id,
    }
    aws_request = AWSRequest(method="POST", url=url, data=payload, headers=headers)
    creds = Session().get_credentials().get_frozen_credentials()
    sign_platform_request(
        aws_request, credentials=creds, region=os.environ.get("AWS_REGION", "us-east-1")
    )
    req = urllib.request.Request(
        url, data=payload, headers=dict(aws_request.headers), method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS) as resp:  # noqa: S310
            body = json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise IntegrationLookupError(
                "INTEGRATION_NOT_FOUND", f"Integration {integration_id!r} was not found"
            ) from exc
        if exc.code == 400:
            raise IntegrationLookupError(
                "INTEGRATION_NOT_ACTIVE", f"Integration {integration_id!r} is not active"
            ) from exc
        raise IntegrationLookupUnavailable(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, ValueError, TimeoutError) as exc:
        raise IntegrationLookupUnavailable(str(exc)) from exc
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        raise IntegrationLookupUnavailable("malformed resolve response")
    return data


def lookup_integration(tenant_id: str, integration_id: str) -> IntegrationFit:
    """Resolve ``integration_id`` for ``tenant_id`` to its provider, auth method and type."""
    data = _resolve(tenant_id, integration_id)
    return IntegrationFit(
        provider=_text(data.get("provider")),
        auth_method=_text(data.get("authMethod") or data.get("auth_method")),
        integration_type=_text(data.get("type")),
    )


def integration_secret_arn(tenant_id: str, integration_id: str) -> str:
    """The ARN of the secret an integration keeps its credential in.

    An endpoint whose sender signs with keys that live on an integration names that secret
    (the webhooks service reads the keys from it; this service never does). The resolve
    answer carries the ARN, not a value. Raises :class:`IntegrationLookupError` for a
    missing or inactive integration and :class:`IntegrationLookupUnavailable` for an answer
    without one.
    """
    arn = _text(_resolve(tenant_id, integration_id).get("secretArn"))
    if arn is None:
        raise IntegrationLookupUnavailable("the resolve answer names no secret")
    return arn


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


@dataclass(frozen=True)
class IntegrationTestOutcome:
    """What the integrations service's connection test said: no secret, no fact."""

    passed: bool
    reason: str
    message: str


def _client(url: str) -> HttpClient:
    # propagate_context=False: HttpClient would otherwise add its own X-Tenant-Id after
    # the request was signed.
    return HttpClient(
        HttpClientConfig(
            service_name="integrations-test",
            base_url=url,
            timeout_seconds=_TEST_TIMEOUT_SECONDS,
            retry_policy=RETRY_DISABLED,
            propagate_context=False,
        )
    )


def test_integration(
    tenant_id: str, integration_id: str, expect: dict[str, Any]
) -> IntegrationTestOutcome:
    """Run ``integration_id``'s connection test with ``expect`` for ``tenant_id``.

    Raises :class:`IntegrationLookupError` (``INTEGRATION_NOT_FOUND``) on a 404 and
    :class:`IntegrationLookupUnavailable` on any other non-200, a network failure, a
    malformed answer, or a test that could not be completed (``PROBE_ERROR``).
    """
    if not base_url_configured():
        raise IntegrationLookupUnavailable("the platform API base URL is not configured")
    from shared_utilities.service_signing import signed_platform_headers

    url = service_url(ServicePaths.INTEGRATIONS, f"/{quote(integration_id, safe='')}/test")
    payload = json.dumps({"expect": expect}, separators=(",", ":")).encode()
    headers = signed_platform_headers(
        "POST",
        url,
        headers={
            "Content-Type": "application/json",
            "X-Source-Service": _SOURCE_SERVICE,
            "X-Tenant-ID": tenant_id,
        },
        body=payload,
        region=os.environ.get("AWS_REGION", "us-east-1"),
    )
    try:
        response = _client(url).request("POST", "", headers=headers, data=payload)
    except HttpNotFoundError as exc:
        raise IntegrationLookupError(
            "INTEGRATION_NOT_FOUND", f"Integration {integration_id!r} was not found"
        ) from exc
    except HttpClientError as exc:
        raise IntegrationLookupUnavailable(
            f"HTTP {exc.upstream_status_code}" if exc.upstream_status_code else type(exc).__name__
        ) from exc
    try:
        body = response.json()
    except ValueError as exc:
        raise IntegrationLookupUnavailable("malformed connection test response") from exc
    data = body.get("data") if isinstance(body, dict) else None
    status = data.get("status") if isinstance(data, dict) else None
    if status not in ("success", "failure"):
        raise IntegrationLookupUnavailable("malformed connection test response")
    reason = _text(data.get("reason")) or ("OK" if status == "success" else "UNKNOWN")
    if reason == "PROBE_ERROR":
        raise IntegrationLookupUnavailable("the connection test could not be completed")
    return IntegrationTestOutcome(
        passed=status == "success", reason=reason, message=_text(data.get("message")) or ""
    )


test_integration.__test__ = False  # type: ignore[attr-defined]  # not a pytest test
