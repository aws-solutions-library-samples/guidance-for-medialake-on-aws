"""The ONE place a Media Lake service URL is resolved.

Every internal service-to-service call in this platform targets the **same**
shared API Gateway, on the same deployment and stage. Only the *path* differs.

Before this module there were fifteen environment variables — ``ASSET_SERVICE_URL``,
``SCHEMA_SERVICE_ENDPOINT``, ``PIPELINES_SERVICE_ENDPOINT``, ``PROMPT_SERVICE_ENDPOINT``,
``MODELS_SERVICE_URL``, ``NODES_SERVICE_URL``, ``INTEGRATIONS_SERVICE_URL``,
``INDEXES_SERVICE_URL``, ``USERS_API_URL``, ``TEAMS_API_URL``, ``CONNECTORS_API_URL``,
``INTEGRATIONS_API_URL``, ``PLATFORM_API_URL``, ``PRIMARY_API_URL``,
``API_GATEWAY_ENDPOINT`` — all carrying the *identical* value, each resolved
separately in CDK and validated nowhere. Adding one cross-service call meant
inventing a sixteenth name and wiring it through a stack.

Now there is one variable, ``PLATFORM_API_BASE_URL``, validated once here, and a
closed set of path constants. A new cross-service call adds a path, not a
deployment variable.

Usage::

    from shared_utilities.service_urls import ServicePaths, service_url

    url = service_url(ServicePaths.ASSETS, "/by-location")
    # -> "https://<api-id>.execute-api.us-east-1.amazonaws.com/v1/assets/by-location"

Why a function and not a module-level constant: Lambda imports this module at
cold start, and a module-level ``os.environ`` read would make an unconfigured
function fail at *import* time with a traceback that names this module rather
than the caller. Resolution is lazy and cached, so the validation cost is paid
once per container and the error surfaces at the call site.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

#: The single deployment variable carrying the shared API Gateway origin.
#: Wired by CDK from the ``api-gateway/rest-api-endpoint`` SSM parameter.
BASE_URL_ENV = "PLATFORM_API_BASE_URL"

#: Cached resolved base URL. Empty until the first successful resolution.
_resolved_base_url: str = ""


class ServicePaths:
    """Route prefixes owned by each service behind the shared gateway.

    These are **paths, not URLs**. They are deliberately a closed set: a typo in
    an inline ``"/assets"`` string is a 403 from the authorizer at runtime, while
    a typo in an attribute reference is an ``AttributeError`` at import.

    Kept in sync with the route table the custom authorizer enforces
    (``backend/src/auth/custom_authorizer/route_permissions.py``) — a path here
    with no corresponding authorizer route is denied as an unmapped route.
    """

    ACTIVITY = "/activity"
    AGENTS = "/agents"
    ASSETS = "/assets"
    COLLECTIONS = "/collections"
    CONFIG = "/config"
    CONNECTORS = "/connectors"
    DASHBOARDS = "/dashboards"
    ENTITIES = "/entities"
    INDEXES = "/indexes"
    INTEGRATIONS = "/integrations"
    MEDIA = "/media"
    MODELS = "/models"
    NODES = "/nodes"
    NOTIFICATIONS = "/notifications"
    PERMISSIONS = "/permissions"
    PIPELINES = "/pipelines"
    PROMPTS = "/prompts"
    REVIEWS = "/reviews"
    SCHEMAS = "/schemas"
    SEARCH = "/search"
    TEAMS = "/teams"
    TEMPLATES = "/templates"
    TENANTS = "/tenants"
    UPLOADS = "/uploads"
    USERS = "/users"
    WEBHOOKS = "/webhooks"


def _validate(url: str) -> str:
    """Validate and normalise a base URL, or raise.

    Enforced here so the check exists **once** rather than in each of the
    fifteen call sites that previously read a URL straight out of the
    environment with no validation at all.
    """
    url = (url or "").strip().rstrip("/")
    if not url:
        raise RuntimeError(
            f"{BASE_URL_ENV} is not configured; this function cannot reach other "
            "Media Lake services. It is wired by CDK from the API Gateway endpoint "
            "SSM parameter."
        )

    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise RuntimeError(f"{BASE_URL_ENV} must be an https:// URL, got: {url!r}")
    if not parsed.hostname:
        raise RuntimeError(f"{BASE_URL_ENV} has no host: {url!r}")
    return url


def get_base_url() -> str:
    """Return the validated shared API base URL, without a trailing slash.

    Resolved from ``PLATFORM_API_BASE_URL`` on first call and cached for the
    life of the container.

    Raises:
        RuntimeError: If the variable is unset, not https, or has no host.
    """
    global _resolved_base_url
    if not _resolved_base_url:
        _resolved_base_url = _validate(os.environ.get(BASE_URL_ENV, ""))
    return _resolved_base_url


def base_url_configured() -> bool:
    """Whether a usable base URL is present, without raising.

    For the callers whose cross-service lookup is genuinely optional and which
    degrade instead of failing (the Explorer's registration badge, the
    integration-delete reference check). Prefer :func:`get_base_url` — a caller
    that cannot function without the URL should fail loudly, not silently
    return empty results.
    """
    try:
        get_base_url()
    except RuntimeError:
        return False
    return True


def service_url(service_path: str, sub_path: str = "") -> str:
    """Build an absolute URL for a service route.

    Args:
        service_path: A :class:`ServicePaths` constant, e.g. ``ServicePaths.ASSETS``.
        sub_path: Optional trailing path, with or without a leading ``/``.

    Returns:
        Absolute https URL with no duplicated or trailing slashes.

    Raises:
        RuntimeError: If the base URL is unset or invalid.
    """
    base = get_base_url()
    path = service_path if service_path.startswith("/") else f"/{service_path}"
    if sub_path:
        path = f"{path.rstrip('/')}/{sub_path.lstrip('/')}"
    return f"{base}{path}"


def reset_cache() -> None:
    """Clear the cached base URL. For tests that patch the environment."""
    global _resolved_base_url
    _resolved_base_url = ""
