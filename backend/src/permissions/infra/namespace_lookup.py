"""Namespace existence lookup through the Schema service API (permissions infra adapter).

The permissions domain validates a non-wildcard namespace on a metadata grant at
permission-set write time. A namespace is a block's identity, so the question is
"does a block claim this namespace for this tenant?", and the Schema service answers it
at ``GET /schemas/blocks/by-namespace/{ns}`` (tenant partition, then the system catalog).

The call carries the identity proof and is SigV4-signed (``execute-api``) with ``X-Source-Service`` and ``X-Tenant-ID``
inside the signature and sent through the shared ``HttpClient`` (AGENTS.md backend
rule 10). This replaced a direct read of the Schema service's table, which coupled this
domain to another domain's storage layout.

The domain receives :func:`existing_namespaces` through
``PermissionsService(existing_namespaces=...)``; the domain layer has no AWS imports.

Fails CLOSED: a 404 means the namespace does not exist; any other outcome (a missing
base URL, a timeout, a 5xx, a 403, an unreadable body) means it cannot be shown to exist,
and a write-time check that degrades to "allow" under load is not a check.
"""

from __future__ import annotations

import urllib.parse

from aws_lambda_powertools import Logger

from shared_utilities.http_client import HttpClient, HttpClientConfig, RetryPolicy
from shared_utilities.http_exceptions import HttpNotFoundError
from shared_utilities.service_urls import (
    ServicePaths,
    base_url_configured,
    get_base_url,
)

logger = Logger(child=True)

#: Names this caller to the authorizer's IAM strategy. Its registry ceiling is
#: ``schemas:read`` (``ApiStack._seed_service_registry``).
SOURCE_SERVICE = "permission-service"

#: One lookup per namespace on a permission-set write; bounded so a slow Schema
#: service cannot hold the write past API Gateway's own budget.
TIMEOUT_SECONDS = 8

_client: HttpClient | None = None


def _get_client() -> HttpClient | None:
    """The module-level client (connection pool survives warm invocations), or None."""
    global _client
    if _client is None:
        if not base_url_configured():
            return None
        _client = HttpClient(
            config=HttpClientConfig(
                service_name="schema-namespace-lookup",
                base_url=get_base_url().rstrip("/"),
                timeout_seconds=TIMEOUT_SECONDS,
                # One retry for a transient 5xx; a refusal is still a refusal.
                retry_policy=RetryPolicy.conservative(),
            )
        )
    return _client


def _path_for(namespace: str) -> str:
    return f"{ServicePaths.SCHEMAS}/blocks/by-namespace/{urllib.parse.quote(namespace, safe='')}"


def _sign(url: str, tenant_id: str) -> dict[str, str]:
    """Identity-proof + SigV4 (``execute-api``) headers for a GET.

    The authorizer refuses a service call without ``X-ML-Identity-Proof``;
    ``sign_platform_request`` adds it and the caller proof before signing.
    """
    from botocore.awsrequest import AWSRequest

    from shared_utilities.service_signing import sign_platform_request

    request = AWSRequest(
        method="GET",
        url=url,
        headers={"X-Source-Service": SOURCE_SERVICE, "X-Tenant-ID": tenant_id},
    )
    sign_platform_request(request)
    return dict(request.headers)


def namespace_exists(tenant_id: str, namespace: str) -> bool:
    """Whether a block claims ``namespace`` for ``tenant_id``. Fails closed.

    Args:
        tenant_id: Tenant whose catalog is consulted (the route unions SYSTEM itself).
        namespace: Namespace name (never the wildcard; callers filter it out first).

    Returns:
        True on a 2xx. False on a 404, and False on every failure.
    """
    client = _get_client()
    if client is None:
        logger.error(
            "PLATFORM_API_BASE_URL not configured — cannot verify namespace, refusing the grant",
            extra={"tenant_id": tenant_id, "namespace": namespace},
        )
        return False

    path = _path_for(namespace)
    try:
        headers = _sign(f"{get_base_url().rstrip('/')}{path}", tenant_id)
        response = client.get(path, headers=headers, timeout=TIMEOUT_SECONDS)
    except HttpNotFoundError:
        return False
    except Exception as e:  # noqa: BLE001 — fail closed, see the module note
        logger.error(
            "Namespace lookup failed — refusing the grant (fail-closed)",
            extra={"tenant_id": tenant_id, "namespace": namespace, "error": type(e).__name__},
        )
        return False
    return response.ok


def existing_namespaces(tenant_id: str, namespaces: set[str]) -> set[str]:
    """The subset of ``namespaces`` that exist for ``tenant_id``; fails closed per name.

    One point read per distinct name. A permission set names a handful of namespaces, so
    there is no batch route to justify.
    """
    return {name for name in sorted(namespaces) if namespace_exists(tenant_id, name)}


def reset_namespace_lookup_cache() -> None:
    """Drop the cached client. For tests that patch the environment."""
    global _client
    if _client is not None:
        _client.close()
    _client = None
