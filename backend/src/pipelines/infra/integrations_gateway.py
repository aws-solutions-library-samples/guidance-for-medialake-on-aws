"""Integration Service gateway — deploy-time integration_reference resolution.

The Deploy Lambda resolves each node's ``integration_reference`` field to a
Secrets Manager ARN through the Integration Service's standard, capability-gated
resolve route (``POST /integrations/{id}/resolve``, IAM SigV4, capability
``integrations.credentials:resolve``). The resolved
``secretArn`` is injected into the node Lambda's environment and the
pipeline execution role is scoped to exactly that ARN — nodes never see
raw credentials at deploy time and never call the Integration Service at
execution time.

Fail-closed contract: unresolvable, inactive, or
expired references and an unreachable Integration Service all raise —
a deploy never completes with a dangling integration reference.

"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

import botocore.session
import requests
from aws_lambda_powertools import Logger
from botocore.awsrequest import AWSRequest

from shared_utilities.service_signing import sign_platform_request
from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

__all__ = [
    "IntegrationResolutionError",
    "IntegrationsGateway",
    "ResolvedIntegration",
    "get_integrations_gateway",
    "reset_integrations_gateway",
]

_SIGV4_SERVICE = "execute-api"
# Endpoint resolution lives in shared_utilities.service_urls.
_ENDPOINT_ENV = "PLATFORM_API_BASE_URL"
_DEFAULT_TIMEOUT_SECONDS = 10.0
#: Names this caller to the shared custom authorizer's IAM strategy so it resolves to
#: ``SERVICE#pipelines-api``. Required on BOTH the credential-resolve call
#: (capability ``integrations.credentials:resolve``) and ``/sfn-targets/ensure``
#: (``integrations.sfntargets:ensure``) — every capability-scoped route needs it.
_SOURCE_SERVICE = "pipelines-api"


@dataclass(frozen=True)
class ResolvedIntegration:
    """What ``/resolve`` says about an integration. An ARN and metadata — never a value."""

    integration_id: str
    secret_arn: str
    status: str
    auth_method: str
    provider: str
    #: Node types allowed to bind it (empty: no node-type rule). Integration Service field.
    node_types: tuple[str, ...] = ()
    #: Hosts the credential may be sent to (``*.domain`` allowed; empty: no host rule).
    allowed_hosts: tuple[str, ...] = ()


def _str_list(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(v).strip().lower() for v in value if str(v).strip())


class IntegrationResolutionError(Exception):
    """An integration reference could not be resolved — deploy must fail closed.

    Attributes:
        code: Stable machine-readable error code:
            ``INTEGRATION_NOT_FOUND`` / ``INTEGRATION_NOT_ACTIVE`` /
            ``INTEGRATION_RESOLUTION_FORBIDDEN`` (401/403 — missing capability or
            unseeded service identity; NOT retryable) /
            ``INTEGRATION_SERVICE_UNAVAILABLE``.
        integration_id: The reference that failed to resolve.
    """

    def __init__(self, code: str, integration_id: str, detail: str = "") -> None:
        self.code = code
        self.integration_id = integration_id
        message = f"[{code}] integration '{integration_id}' could not be resolved"
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


def _signed_post(
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> requests.Response:
    """Send an IAM SigV4-signed POST with a JSON body."""
    payload = json.dumps(body)
    request_headers = {"Content-Type": "application/json", **headers}
    session = botocore.session.Session()
    credentials = session.get_credentials()
    region = os.environ.get("AWS_REGION", "us-east-1")
    aws_request = AWSRequest(method="POST", url=url, data=payload, headers=request_headers)
    sign_platform_request(aws_request, credentials=credentials, region=region)
    return requests.post(
        url,
        headers=dict(aws_request.headers),
        data=payload,
        timeout=timeout,
    )


class IntegrationsGateway:
    """Resolves tenant integration references to Secrets Manager ARNs."""

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._endpoint = (endpoint or "").rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )
        self._timeout = timeout_seconds

    def resolve_secret_arn(self, tenant_id: str, integration_id: str) -> str:
        """Resolve ``integration_id`` → ``secretArn`` for ``tenant_id``. See :meth:`resolve`."""
        return self.resolve(tenant_id, integration_id).secret_arn

    def resolve(self, tenant_id: str, integration_id: str) -> ResolvedIntegration:
        """Resolve ``integration_id`` for ``tenant_id``: its secret ARN, status, auth method
        and provider — what the deploy step needs to bind it to a node and scope a grant.

        Raises:
            IntegrationResolutionError: ``INTEGRATION_NOT_FOUND`` (404),
                ``INTEGRATION_NOT_ACTIVE`` (400 / non-active status),
                ``INTEGRATION_SERVICE_UNAVAILABLE`` (network / 5xx /
                malformed payload / missing endpoint) — always fail closed.
        """
        if not integration_id:
            raise IntegrationResolutionError(
                "INTEGRATION_NOT_FOUND", integration_id, "empty integration reference"
            )
        if not self._endpoint:
            raise IntegrationResolutionError(
                "INTEGRATION_SERVICE_UNAVAILABLE",
                integration_id,
                f"{_ENDPOINT_ENV} is not configured",
            )

        url = f"{self._endpoint}/integrations/{integration_id}/resolve"
        try:
            response = _signed_post(
                url,
                {},
                headers={
                    "X-Tenant-ID": tenant_id,
                    "X-Source-Service": _SOURCE_SERVICE,
                },
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            logger.warning(
                "Integration Service unreachable",
                extra={"integration_id": integration_id, "error": str(exc)},
            )
            raise IntegrationResolutionError(
                "INTEGRATION_SERVICE_UNAVAILABLE", integration_id, str(exc)
            ) from exc

        if response.status_code == 404:
            raise IntegrationResolutionError("INTEGRATION_NOT_FOUND", integration_id)
        if response.status_code == 400:
            raise IntegrationResolutionError("INTEGRATION_NOT_ACTIVE", integration_id)
        if response.status_code in (401, 403):
            # Distinguished from the outage branch below because it is NOT retryable:
            # the resolve route is capability-gated
            # (``integrations.credentials:resolve``), so a 401/403 means this
            # service's identity is unseeded or missing that capability. Reporting it
            # as INTEGRATION_SERVICE_UNAVAILABLE would read as a transient outage and
            # send an operator looking for the wrong fault.
            logger.warning(
                "Integration Service rejected the resolve call",
                extra={
                    "integration_id": integration_id,
                    "status_code": response.status_code,
                },
            )
            raise IntegrationResolutionError(
                "INTEGRATION_RESOLUTION_FORBIDDEN",
                integration_id,
                f"HTTP {response.status_code} — missing capability or unseeded "
                "service identity (not retryable)",
            )
        if response.status_code != 200:
            raise IntegrationResolutionError(
                "INTEGRATION_SERVICE_UNAVAILABLE",
                integration_id,
                f"HTTP {response.status_code}",
            )

        try:
            payload = json.loads(response.text)
        except ValueError as exc:
            raise IntegrationResolutionError(
                "INTEGRATION_SERVICE_UNAVAILABLE", integration_id, "malformed JSON"
            ) from exc

        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        secret_arn = ""
        status = ""
        auth_method = ""
        provider = ""
        node_types: tuple[str, ...] = ()
        allowed_hosts: tuple[str, ...] = ()
        if isinstance(data, dict):
            secret_arn = str(data.get("secretArn") or data.get("secret_arn") or "")
            status = str(data.get("status") or "")
            auth_method = str(data.get("authMethod") or data.get("auth_method") or "")
            provider = str(data.get("provider") or "")
            node_types = _str_list(data.get("nodeTypes", data.get("node_types")))
            allowed_hosts = _str_list(data.get("allowedHosts", data.get("allowed_hosts")))

        # ``rotating`` is resolvable: the ARN is stable across a rotation and
        # AWSCURRENT is always a complete value (see the Integration Service's
        # RESOLVABLE_STATUSES). Refusing it failed any deploy that landed mid-rotation.
        if status and status.lower() not in ("active", "rotating"):
            raise IntegrationResolutionError(
                "INTEGRATION_NOT_ACTIVE", integration_id, f"status={status}"
            )
        if not secret_arn:
            raise IntegrationResolutionError(
                "INTEGRATION_SERVICE_UNAVAILABLE",
                integration_id,
                "response missing secretArn",
            )
        return ResolvedIntegration(
            integration_id=integration_id,
            secret_arn=secret_arn,
            status=status.lower(),
            auth_method=auth_method,
            provider=provider,
            node_types=node_types,
            allowed_hosts=allowed_hosts,
        )

    def ensure_sfn_target(self, tenant_id: str, target_id: str) -> tuple[bool, str]:
        """Materialise the external SFN target registration for ``target_id``.

        The implicit-registry path: an author selected a state machine by
        name, and this makes the registration and its per-machine IAM statement exist
        so the node can resolve the target at run time. An administrator revokes
        afterwards with ``DELETE /integrations/sfn-targets/{id}``.

        Idempotent on the service side: an id that already resolves is returned
        untouched, so a redeploy neither rewrites a row nor reactivates a revoked one.

        **Deliberately does NOT raise**, unlike :meth:`resolve_secret_arn`. The
        contrast is intentional and worth stating, because fail-closed is the house
        rule and this is the exception:

        * An unresolved ``integration_reference`` means the deploy would wire a node
          to a credential that does not exist — a broken deploy, so it must fail.
        * An un-materialised SFN target means the deploy is *complete and correct*;
          only that one node will fail at run time, with a message that already names
          the registry and what to do. Failing the whole deploy of an otherwise valid
          pipeline because an IAM write hiccuped trades a diagnosable per-node
          failure for an undiagnosable whole-pipeline one.

        This also mirrors ``_sync_invoker_policy`` on the Integration Service side,
        which never raises for the same reason.

        Returns:
            ``(ok, detail)`` — ``ok`` is False when the registration could not be
            confirmed; ``detail`` carries the reason for the caller to log.
        """
        if not target_id:
            return False, "empty target id"
        if not self._endpoint:
            return False, f"{_ENDPOINT_ENV} is not configured"

        url = f"{self._endpoint}/integrations/sfn-targets/ensure"
        try:
            response = _signed_post(
                url,
                # snake_case on the wire, matching this route family. Responses are
                # camelCased by ``json_response`` but ``parse_request_body`` performs
                # NO conversion on the way in — it calls ``model_validate`` on the raw
                # body — so ``RegisterSfnTargetRequest`` and this one both take
                # snake_case field names. Sending ``targetId`` here silently produced a
                # 400 for a missing ``target_id``.
                {"target_id": target_id},
                headers={
                    "X-Tenant-ID": tenant_id,
                    "X-Source-Service": _SOURCE_SERVICE,
                },
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            return False, f"Integration Service unreachable: {exc}"

        # 200 = already registered (nothing written), 201 = created just now.
        if response.status_code in (200, 201):
            return True, "registered" if response.status_code == 201 else "already registered"

        detail = ""
        try:
            detail = (response.text or "")[:300]
        except Exception:  # noqa: BLE001 — diagnostics only
            detail = "<unreadable>"
        return False, f"HTTP {response.status_code}: {detail}"


# ---------------------------------------------------------------------------
# Module-level singleton (warm-container reuse)
# ---------------------------------------------------------------------------

_gateway: IntegrationsGateway | None = None


def get_integrations_gateway() -> IntegrationsGateway:
    """Return the per-container :class:`IntegrationsGateway` singleton."""
    global _gateway
    if _gateway is None:
        _gateway = IntegrationsGateway()
    return _gateway


def reset_integrations_gateway() -> None:
    """Reset the singleton (test isolation)."""
    global _gateway
    _gateway = None
