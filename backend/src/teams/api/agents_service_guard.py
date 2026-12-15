"""Service-principal guard for the teams agents read routes.

The three teams routes the agents service calls in place of its direct table
reads (``admin-check``, ``keep-existing``, ``member-ids``) are served by
``/teams/{proxy+}`` and authorized by the shared custom authorizer. A SigV4
caller reaches them through the authorizer's IAM strategy, which names the
service from ``X-Source-Service``, takes the tenant from ``X-Tenant-ID`` and
grants the route's capability only if the service's seeded ceiling holds it.
The shared ``api_middleware`` installs that result as the request context; this
module then checks it, failing closed:

  * The caller must be a service principal authenticated by the IAM strategy
    (``authStrategy == "iam"``). A user token, an API key and a gateway call are
    refused.
  * The service must be ``agents-api`` (all three routes), ``collections-service``
    (``admin-check`` ONLY: Collections resolves a caller's team role with it) or, only while
    ``AGENTS_INTERCEPTOR_ROLE_NAME`` is non-empty, ``agents-interceptor``
    (keep-existing ONLY, branch B).
  * The authorizer's tenant must be non-empty and equal the declared
    ``tenantId`` request parameter.

It then installs a fresh service context with that tenant and principal. Route
code reads the tenant ONLY through ``get_current_context()`` — never from the
raw event — exactly as ``backend/tests/guardrails/test_tenant_from_token_only.py``
requires (these routes are not allowlisted).
"""

from __future__ import annotations

import json
import os
import re

from aws_lambda_powertools import Logger

from shared_utilities import get_current_context
from shared_utilities.exceptions import ForbiddenError, ValidationError
from shared_utilities.request_context import RequestContext, set_request_context

logger = Logger(child=True)

# Principals and the routes each may call. keep-existing is the ONLY route the
# interceptor principal may reach (branch B).
_PRINCIPAL_AGENTS_API = "agents-api"
_PRINCIPAL_AGENTS_INTERCEPTOR = "agents-interceptor"

_PRINCIPAL_COLLECTIONS = "collections-service"

# ``GET /teams/<id>/admin-check``, the one route the collections service may call.
_ADMIN_CHECK_PATH = re.compile(r"^/teams/[^/]+/admin-check$")

# The keep-existing route. The interceptor is scoped to it; agents-api may call
# all three.
_KEEP_EXISTING = ("POST", "/teams/keep-existing")


def _interceptor_enabled() -> bool:
    """The interceptor mapping is on only while its role name is configured."""
    return bool(os.environ.get("AGENTS_INTERCEPTOR_ROLE_NAME", "").strip())


def _declared_tenant(event: dict) -> str:
    """Read the declared ``tenantId`` request parameter (query or body).

    Never a reserved/default fallback: an absent tenant fails closed.
    """
    query = event.get("queryStringParameters") or {}
    tenant = (query.get("tenantId") or "").strip()
    if tenant:
        return tenant
    # keep-existing carries tenantId in its JSON body.
    raw = event.get("body")
    if raw:
        try:
            body = json.loads(raw) if isinstance(raw, str) else raw
            tenant = (body.get("tenantId") or "").strip()
        except (ValueError, AttributeError):
            tenant = ""
    if not tenant:
        raise ValidationError("tenantId request parameter is required")
    return tenant


def build_service_context(event: dict) -> RequestContext:
    """Check the authorizer's service identity and install the service context.

    Returns the built :class:`RequestContext` (also installed as the current
    request context) so the route reads the tenant through
    ``get_current_context()``. Raises :class:`ForbiddenError` for any caller
    other than the agents service identities or on a tenant mismatch, and
    :class:`ValidationError` when the declared tenant is missing.
    """
    current = get_current_context()
    strategy = str((current.raw_claims or {}).get("authStrategy") or "")
    principal = current.principal_id
    allowed = {_PRINCIPAL_AGENTS_API, _PRINCIPAL_COLLECTIONS}
    if _interceptor_enabled():
        allowed.add(_PRINCIPAL_AGENTS_INTERCEPTOR)
    if not current.is_service or strategy != "iam" or principal not in allowed:
        logger.warning(
            "Refusing teams service route: not an agents or collections service identity",
            extra={
                "principal_type": current.principal_type,
                "principal_id": principal,
                "auth_strategy": strategy,
            },
        )
        raise ForbiddenError("teams service read routes are restricted to their service callers")

    # branch B: the interceptor principal may call keep-existing-teams only.
    if principal == _PRINCIPAL_AGENTS_INTERCEPTOR:
        method = (event.get("httpMethod") or "").upper()
        path = event.get("path") or ""
        if (method, path) != _KEEP_EXISTING:
            logger.warning(
                "Refusing teams service route: interceptor principal is scoped to "
                "keep-existing-teams only",
                extra={"method": method, "path": path},
            )
            raise ForbiddenError("the interceptor principal may call only keep-existing-teams")

    # The collections service is scoped to admin-check only.
    if principal == _PRINCIPAL_COLLECTIONS:
        method = (event.get("httpMethod") or "").upper()
        path = event.get("path") or ""
        if method != "GET" or not _ADMIN_CHECK_PATH.match(path):
            logger.warning(
                "Refusing teams service route: the collections principal is scoped to "
                "admin-check only",
                extra={"method": method, "path": path},
            )
            raise ForbiddenError("the collections principal may call only admin-check")

    declared = _declared_tenant(event)
    tenant_id = (current.tenant_id or "").strip()
    if not tenant_id or tenant_id != declared:
        logger.warning(
            "Refusing teams service route: declared tenant differs from the caller's",
            extra={"principal_id": principal},
        )
        raise ForbiddenError("tenantId does not match the calling service's tenant")

    ctx = RequestContext(
        tenant_id=tenant_id,
        user_id="",
        principal_type="service",
        principal_id=principal,
        environment=os.environ.get("ENVIRONMENT", ""),
    )
    set_request_context(ctx)
    return ctx


def require_agents_service_principal(event: dict) -> RequestContext:
    """Guard entrypoint for a route: check the caller and build the context, or raise.

    An empty/absent event (off-request — a unit test invoking a handler directly,
    with the context already installed) returns the current context without
    rebuilding; the live path always passes the real API Gateway event, and the
    caller is always checked against it.
    """
    if not event:
        return get_current_context()
    return build_service_context(event)
