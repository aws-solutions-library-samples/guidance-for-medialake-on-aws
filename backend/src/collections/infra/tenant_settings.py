"""The tenant settings Collections obeys, read through the Tenants API.

Tenants owns the tenant's config row, so Collections does not read it: it asks
``GET /tenants/{id}/settings`` with a SigV4-signed call on its own identity
(``tenants.settings:read``, a narrow read of the settings, not the platform tenant plane).
The answer is kept 60 s per tenant and per warm container.

Failure values. Nothing here raises.

* ``collections.tenant_wide_grants_enabled``: a failed call, an unreadable answer or a
  non-boolean value gives ``False``. No tenant-wide grant is made and none counts while the
  setting cannot be read, so nobody gets more access than the setting allows. A tenant whose
  answer has no value gets the default (``True``). A failed answer is cached 5 s only.
* ``collections.max_per_tenant``: a failed call gives the platform default
  (:data:`DEFAULT_MAX_COLLECTIONS`). The quota is a soft abuse guard, not an access control,
  so an unreadable setting must not stop every tenant from creating collections.

Auth's authorizer and the WebSocket subscribe check read the same tenant-wide-grants flag
straight from the config row (an owner-approved exception: they sit on the authorizer path).
All readers see a change within the cache time (60 s).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger
from infra.signed_call import signed_get

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

CACHE_TTL_SECONDS = 60.0
ERROR_TTL_SECONDS = 5.0
#: Soft quota used when a tenant has none stored or the setting cannot be read.
DEFAULT_MAX_COLLECTIONS = 100_000
_MAX_ENTRIES = 2048


class TenantsApiSettings:
    """:class:`domain.ports.TenantSettings` over the Tenants service."""

    def __init__(
        self,
        *,
        fetch: Callable[[str, str], dict[str, Any] | None] = signed_get,
        configured: Callable[[], bool] = base_url_configured,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._configured = configured
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, bool, int]] = {}

    def tenant_wide_grants_allowed(self, tenant_id: str) -> bool:
        return self._settings(tenant_id)[0]

    def max_collections(self, tenant_id: str) -> int:
        return self._settings(tenant_id)[1]

    def _settings(self, tenant_id: str) -> tuple[bool, int]:
        if not tenant_id:
            return False, DEFAULT_MAX_COLLECTIONS
        now = self._clock()
        with self._lock:
            hit = self._cache.get(tenant_id)
        if hit is not None and hit[0] > now:
            return hit[1], hit[2]
        grants, limit, ttl = self._read(tenant_id)
        with self._lock:
            if len(self._cache) >= _MAX_ENTRIES:
                self._cache.clear()
            self._cache[tenant_id] = (now + ttl, grants, limit)
        return grants, limit

    def _read(self, tenant_id: str) -> tuple[bool, int, float]:
        """``(tenant_wide_grants, max_collections, ttl)``."""
        failed = (False, DEFAULT_MAX_COLLECTIONS, ERROR_TTL_SECONDS)
        try:
            if not self._configured():
                logger.error("Platform API base URL is not set; tenant-wide grants are off")
                return failed
            url = service_url(ServicePaths.TENANTS, f"/{quote(tenant_id, safe='')}/settings")
            payload = self._fetch(url, tenant_id)
        except Exception:  # noqa: BLE001 - a failed read takes the safe values
            logger.warning("Tenant settings read failed", extra={"tenant_id": tenant_id})
            return failed
        data = payload.get("data", payload) if isinstance(payload, dict) else None
        section = data.get("collections") if isinstance(data, dict) else None
        if not isinstance(section, dict):
            return failed
        grants = section.get("tenantWideGrantsEnabled", True)
        limit = section.get("maxPerTenant", DEFAULT_MAX_COLLECTIONS)
        if not isinstance(grants, bool):
            return failed
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            limit = DEFAULT_MAX_COLLECTIONS
        return grants, limit, CACHE_TTL_SECONDS
