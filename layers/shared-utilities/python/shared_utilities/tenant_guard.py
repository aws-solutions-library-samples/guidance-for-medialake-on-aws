"""Tenant isolation enforcement for Media Lake Lambda functions.

Provides route-level and repository-level guards that prevent cross-tenant
data access. The route-level decorator validates the JWT tenant matches the
resource tenant before handler execution. The repository-level function
validates DynamoDB PK prefixes.

Usage:
    from shared_utilities.tenant_guard import enforce_tenant_isolation

    @app.get("/items/<tenant_id>/<item_id>")
    @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
    def get_item(tenant_id: str, item_id: str):
        ...
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import wraps
from typing import Any

from shared_utilities.exceptions import TenantMismatchError
from shared_utilities.request_context import get_request_context

logger = logging.getLogger(__name__)

# Paths that skip tenant validation (tenant-agnostic endpoints).
# Callers can extend this set via ``add_to_allowlist``.
_DEFAULT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "/me/tenants/switch",
        "/me/tenants",
    }
)

_allowlist: set[str] = set(_DEFAULT_ALLOWLIST)


def get_allowlist() -> frozenset[str]:
    """Return the current tenant-agnostic endpoint allowlist.

    Returns:
        Frozen copy of the allowlist paths.
    """
    return frozenset(_allowlist)


def add_to_allowlist(*paths: str) -> None:
    """Add paths to the tenant-agnostic endpoint allowlist.

    Args:
        *paths: URL path strings to allow without tenant validation.
    """
    _allowlist.update(paths)


def reset_allowlist() -> None:
    """Reset the allowlist to its default values. Useful for testing."""
    _allowlist.clear()
    _allowlist.update(_DEFAULT_ALLOWLIST)


def _is_allowlisted(path: str) -> bool:
    """Check if a request path is in the tenant-agnostic allowlist.

    Performs exact match against registered paths.

    Args:
        path: The request path to check.

    Returns:
        True if the path is allowlisted.
    """
    return path in _allowlist


def enforce_tenant_isolation(resource_tenant_getter: Callable[..., str]) -> Callable:
    """Route-level decorator that validates JWT tenant matches resource tenant.

    Extracts the JWT tenant_id from the current request context and compares
    it to the resource tenant_id obtained by calling ``resource_tenant_getter``
    with the handler's keyword arguments. If they don't match, raises
    ``TenantMismatchError`` (403) before the handler executes.

    Tenant-agnostic endpoints listed in the allowlist skip validation.

    Args:
        resource_tenant_getter: Callable that receives the handler's keyword
            arguments and returns the resource's tenant_id string.

    Returns:
        Decorator wrapping the route handler.

    Raises:
        TenantMismatchError: If the JWT tenant doesn't match the resource tenant.

    Example::

        @app.get("/users/<tenant_id>/<user_id>")
        @enforce_tenant_isolation(lambda tenant_id, **kw: tenant_id)
        def get_user(tenant_id: str, user_id: str):
            ...
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            ctx = get_request_context()

            # Pop internal _request_path before forwarding to handler
            request_path = kwargs.pop("_request_path", "")

            if request_path and _is_allowlisted(request_path):
                logger.debug(
                    "Skipping tenant validation for allowlisted path",
                    extra={"path": request_path},
                )
                return func(*args, **kwargs)

            jwt_tenant_id = ctx.tenant_id
            resource_tenant_id = resource_tenant_getter(**kwargs)

            if jwt_tenant_id != resource_tenant_id:
                logger.warning(
                    "Tenant mismatch detected",
                    extra={
                        "jwt_tenant_id": jwt_tenant_id,
                        "resource_tenant_id": resource_tenant_id,
                        "user_id": ctx.user_id,
                    },
                )
                raise TenantMismatchError(
                    f"Access denied: tenant '{jwt_tenant_id}' cannot access "
                    f"resources belonging to tenant '{resource_tenant_id}'"
                )

            return func(*args, **kwargs)

        return wrapper

    return decorator


def validate_tenant_pk(pk: str, expected_tenant_id: str) -> None:
    """Verify PK contains the expected tenant prefix.

    Repository-level defense-in-depth guard that ensures a DynamoDB
    partition key starts with ``TENANT#{expected_tenant_id}#``.

    Args:
        pk: The DynamoDB partition key to validate.
        expected_tenant_id: The tenant_id that should be embedded in the PK.

    Raises:
        TenantMismatchError: If PK doesn't start with the expected prefix.
    """
    expected_prefix = f"TENANT#{expected_tenant_id}#"
    if not pk.startswith(expected_prefix):
        logger.warning(
            "PK tenant mismatch detected",
            extra={
                "pk": pk,
                "expected_tenant_id": expected_tenant_id,
                "expected_prefix": expected_prefix,
            },
        )
        raise TenantMismatchError(f"PK '{pk}' does not belong to tenant '{expected_tenant_id}'")


def skip_tenant_validation(func: Callable[..., Any]) -> Callable[..., Any]:
    """Decorator that marks a route handler as tenant-agnostic.

    Use this on endpoints like ``/me/tenants/switch`` that intentionally
    operate across tenants. This is an alternative to adding paths to the
    global allowlist.

    Example::

        @app.post("/me/tenants/switch")
        @skip_tenant_validation
        def switch_tenant():
            ...
    """

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    wrapper._skip_tenant_validation = True  # type: ignore[attr-defined]
    return wrapper
