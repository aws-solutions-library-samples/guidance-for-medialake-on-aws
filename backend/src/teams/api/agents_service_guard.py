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
  * The service must be ``agents-api`` (all three routes), ``collections-service`` or
    ``pipelines-api`` (``admin-check`` ONLY: Collections resolves a caller's team role with
    it, and Pipelines checks who may run a pipeline as a team).
  * The authorizer's tenant must be non-empty and equal the declared
    ``tenantId`` request parameter.

``agents-api``, ``collections-service`` and ``pipelines-api`` hold ``teams:read`` for
``admin-check``. The authorizer maps the same capability to ``GET /teams/{id}`` and
``GET /teams/{id}/admins``, so those routes call :func:`refuse_scoped_service_callers`:
the capability opens ``admin-check`` and nothing else to these callers.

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

# Principals and the routes each may call. agents-api may call all three.
_PRINCIPAL_AGENTS_API = "agents-api"

_PRINCIPAL_COLLECTIONS = "collections-service"
#: The pipelines API asks one question: is this person an admin of this team, before it
#: lets them run a pipeline as that team (``pipelines.domain.run_as``).
_PRINCIPAL_PIPELINES = "pipelines-api"

#: Principals scoped to ``admin-check`` and nothing else.
_ADMIN_CHECK_ONLY = frozenset({_PRINCIPAL_COLLECTIONS, _PRINCIPAL_PIPELINES})

# ``GET /teams/<id>/admin-check``, the one route the collections service may call.
_ADMIN_CHECK_PATH = re.compile(r"^/teams/[^/]+/admin-check$")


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
    allowed = {_PRINCIPAL_AGENTS_API, *_ADMIN_CHECK_ONLY}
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

    # The collections service and the pipelines API are scoped to admin-check only.
    if principal in _ADMIN_CHECK_ONLY:
        method = (event.get("httpMethod") or "").upper()
        path = event.get("path") or ""
        if method != "GET" or not _ADMIN_CHECK_PATH.match(path):
            logger.warning(
                "Refusing teams service route: this principal is scoped to admin-check only",
                extra={"method": method, "path": path, "principal_id": principal},
            )
            raise ForbiddenError(f"the {principal} principal may call only admin-check")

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


#: Service callers that hold ``teams:read`` only to reach the service routes here.
#: The authorizer maps the same capability to ``GET /teams/{id}`` and ``GET
#: /teams/{id}/admins``; those routes call :func:`refuse_scoped_service_callers`.
_SCOPED_SERVICE_CALLERS = frozenset({_PRINCIPAL_AGENTS_API, *_ADMIN_CHECK_ONLY})


def refuse_scoped_service_callers() -> None:
    """Refuse a service-route caller on a user route that shares its capability.

    ``agents-api``, ``collections-service`` and ``pipelines-api`` hold ``teams:read``
    for ``admin-check``. Without this check the same capability would also read a
    team's details and its admin list. A user, and any other service, passes.
    """
    current = get_current_context()
    if current.is_service and current.principal_id in _SCOPED_SERVICE_CALLERS:
        logger.warning(
            "Refusing teams route: this service may call only its service routes",
            extra={"principal_id": current.principal_id},
        )
        raise ForbiddenError(f"the {current.principal_id} principal may not call this route")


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
