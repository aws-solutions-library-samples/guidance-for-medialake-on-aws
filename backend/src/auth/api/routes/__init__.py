"""Route modules for the Auth API-key management API.

Also provides ``build_service()`` — the single place that assembles the
``ApiKeyService`` with its repository, event publisher, and environment posture,
so every route builds it consistently.
"""

from __future__ import annotations

import os

from domain.services import ApiKeyService
from infra.repositories import ApiKeyRepository

from shared_utilities.events import publish_event


def _is_prod() -> bool:
    """Whether this deployment issues production (``ml_live_``) secrets."""
    return os.environ.get("ENVIRONMENT", "").lower() in ("prod", "production")


def build_service(*, actor_permissions: list[str] | None = None) -> ApiKeyService:
    """Assemble the API-key service for a request."""
    return ApiKeyService(
        repository=ApiKeyRepository(),
        publish=publish_event,
        is_prod=_is_prod(),
        actor_permissions=actor_permissions,
    )
