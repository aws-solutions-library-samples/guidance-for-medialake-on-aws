"""Service URL resolution for pipeline node Lambdas.

A node reaches other Media Lake services through the **same** shared API Gateway
that everything else uses; only the path differs. This is the node-side twin of
``shared_utilities.service_urls`` — duplicated rather than imported because node
Lambdas are provisioned at runtime by the deploy worker and are not guaranteed to
carry the shared-utilities layer, while the node middleware layer is always
attached.

A node should never read ``ASSET_SERVICE_URL`` / ``MODELS_SERVICE_URL`` /
``INDEXES_SERVICE_URL`` / ``INTEGRATIONS_SERVICE_URL`` out of the environment
itself. Those names all carried the identical value, and each node inventing its
own fallback chain (``ENTITY_SERVICE_URL or ASSET_SERVICE_URL``) is how a node
ends up reaching the right gateway for the wrong reason.

Usage inside a node handler::

    from medialake_node_core.service_urls import ServicePaths, service_url

    url = service_url(ServicePaths.ASSETS, f"/{asset_id}/metadata")

Node authors: prefer the typed accessors on the middleware context
(``AssetAccessor``, ``ModelsClient``) over building URLs by hand. This module is
for the calls those accessors do not cover yet.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

#: Single deployment variable carrying the shared API Gateway origin. Injected
#: into every node Lambda by the pipelines deploy worker.
BASE_URL_ENV = "PLATFORM_API_BASE_URL"

#: Legacy per-service variables, still injected by the deploy worker so that
#: already-published node versions under ``extensions/**/<version>/`` keep
#: working. Consulted only as an ordered fallback when ``PLATFORM_API_BASE_URL``
#: is absent. New node versions must not depend on these.
_LEGACY_BASE_URL_ENVS = (
    "ASSET_SERVICE_URL",
    "MODELS_SERVICE_URL",
    "INDEXES_SERVICE_URL",
    "INTEGRATIONS_SERVICE_URL",
    "NODES_SERVICE_URL",
)

_resolved_base_url: str = ""


class ServicePaths:
    """Route prefixes a node may target behind the shared gateway."""

    AGENTS = "/agents"
    ASSETS = "/assets"
    COLLECTIONS = "/collections"
    CONNECTORS = "/connectors"
    ENTITIES = "/entities"
    INDEXES = "/indexes"
    INTEGRATIONS = "/integrations"
    MODELS = "/models"
    NODES = "/nodes"
    NOTIFICATIONS = "/notifications"
    PIPELINES = "/pipelines"
    PROMPTS = "/prompts"
    REVIEWS = "/reviews"
    SCHEMAS = "/schemas"
    SEARCH = "/search"
    TEAMS = "/teams"
    TENANTS = "/tenants"


def _validate(url: str) -> str:
    """Normalise and validate a base URL, or raise ``RuntimeError``."""
    url = (url or "").strip().rstrip("/")
    if not url:
        raise RuntimeError(
            f"{BASE_URL_ENV} is not configured; this node cannot reach other Media Lake services."
        )
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise RuntimeError(f"{BASE_URL_ENV} must be an https:// URL, got: {url!r}")
    if not parsed.hostname:
        raise RuntimeError(f"{BASE_URL_ENV} has no host: {url!r}")
    return url


def get_base_url() -> str:
    """Return the validated shared API base URL for this node.

    Prefers ``PLATFORM_API_BASE_URL``; falls back to the legacy per-service
    variables so a node running under an older provisioned environment still
    resolves. Cached after the first successful resolution.

    Raises:
        RuntimeError: If no usable base URL is present in the environment.
    """
    global _resolved_base_url
    if _resolved_base_url:
        return _resolved_base_url

    candidate = os.environ.get(BASE_URL_ENV, "")
    if not candidate:
        for legacy in _LEGACY_BASE_URL_ENVS:
            candidate = os.environ.get(legacy, "")
            if candidate:
                break

    _resolved_base_url = _validate(candidate)
    return _resolved_base_url


def base_url_configured() -> bool:
    """Whether a usable base URL is present, without raising."""
    try:
        get_base_url()
    except RuntimeError:
        return False
    return True


def service_url(service_path: str, sub_path: str = "") -> str:
    """Build an absolute URL for a service route.

    Args:
        service_path: A :class:`ServicePaths` constant.
        sub_path: Optional trailing path, with or without a leading ``/``.

    Returns:
        Absolute https URL with no duplicated or trailing slashes.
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
