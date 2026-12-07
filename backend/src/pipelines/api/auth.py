"""Pipeline access control — check_permission decorator (defence-in-depth).

Consolidation: the **single, authoritative** authorization decision
for pipeline routes is made at the API edge by the custom REQUEST authorizer
(AVP ``IsAuthorized``). This decorator is now a **defence-in-depth** static-RBAC
check that runs inside the handler; it never grants an allow-by-default and
denies when the request context is missing.

The previous ``ENABLE_AVP`` branch delegated the decision to the in-handler
``AVPAuthorizationGateway``, which fail-open ``return True``-d — a second,
competing, fail-open decision path. That branch is removed: the
gateway is non-authoritative and fail-closed, and this decorator relies solely
on the static role→permission table, which is fail-closed by construction
(``has_permission`` returns ``False`` for unknown roles / missing permission).

"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger
from domain.permissions import has_permission

logger = Logger(child=True)


def check_permission(permission: str) -> Callable:
    """Decorator that enforces a pipeline permission on a route handler.

    Defence-in-depth: the authoritative decision is made at the edge authorizer
    (the single decision point). This decorator re-checks the caller's
    granted capabilities inside the handler and raises HTTP 401/403 when they do
    not satisfy ``permission``.

    The check is an OR of two independent sources, so neither can silently
    become the only one:

    1. ``ctx.has_permission(permission)`` — the ``custom:permissions`` scope list
       the authorizer put on the request, matched by the platform-wide
       ``permission_granted`` matcher (wildcards + the ``platform.*``
       carve-out). This is the same convention every other domain uses.
    2. ``has_permission(ctx.role, permission)`` — the static pipeline role table,
       when a role is present on the context.

    **Fail-closed:** a request that reached the handler without a context has
    neither scopes nor a role, so both paths deny. There is no allow-by-default.

    Why source 1 exists at all: ``RequestContext`` has **no** ``role`` field —
    the middleware populates ``permissions`` from ``custom:permissions`` and
    never sets a role. A role-only check therefore resolved every real caller to
    the fallback and denied any capability the fallback lacked, which made
    ``pipelines:read_logs`` and ``pipelines.costs:read`` unreachable for every
    caller including a ``*:*`` platform administrator. The role path is retained
    for callers that do set one explicitly, but it can no longer be the sole
    input.

    Usage::

        @app.get("/pipelines")
        @check_permission("pipelines:read")
        @tracer.capture_method
        def list_pipelines():
            ...

    Args:
        permission: A ``PipelinePermission`` value (``resource:action`` form).

    Returns:
        Decorated function that denies when the caller lacks the permission.
    """

    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            from shared_utilities import get_current_context

            ctx = get_current_context()

            # Source 1 — granted capability scopes from the request context.
            # This is what real callers actually carry.
            scope_ok = False
            checker = getattr(ctx, "has_permission", None)
            if callable(checker):
                try:
                    scope_ok = bool(checker(permission))
                except Exception:  # noqa: BLE001 — a matcher fault must deny, not 500
                    scope_ok = False

            # Source 2 — static pipeline role table, only when a role is present.
            # An absent role does NOT fall back to a default role: doing so is
            # what previously resolved every real caller to the least-privileged
            # entry and denied any capability that entry happens to lack.
            role = getattr(ctx, "role", None) or ""
            role_ok = bool(role) and has_permission(role, permission)

            if not (scope_ok or role_ok):
                logger.warning(
                    "Permission denied",
                    extra={
                        "permission": permission,
                        "role": role or "<none>",
                        "granted_scope_count": len(getattr(ctx, "permissions", []) or []),
                        "user_id": getattr(ctx, "user_id", "unknown"),
                        "tenant_id": getattr(ctx, "tenant_id", "unknown"),
                    },
                )
                from aws_lambda_powertools.event_handler.exceptions import (
                    UnauthorizedError,
                )

                raise UnauthorizedError(f"Insufficient permissions: requires {permission}")

            logger.debug(
                "Permission granted",
                extra={
                    "permission": permission,
                    "granted_via": "scope" if scope_ok else "role",
                    "role": role or "<none>",
                    "user_id": getattr(ctx, "user_id", "unknown"),
                },
            )
            return fn(*args, **kwargs)

        return wrapper

    return decorator
