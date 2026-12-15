"""Tenant settings that other domains read straight from the tenant's config row.

The canonical source. The custom authorizer is bundled with ``Code.from_asset()`` and
cannot import this layer, so ``backend/src/auth/custom_authorizer/tenant_settings.py``
is a byte-identical copy. ``backend/tests/guardrails/test_collection_access_copy_in_sync.py``
fails on any drift.

Where a setting lives. Tenant-level settings are the feature flags of the Tenants service,
stored in the ``feature_flags`` map of the tenant's config row
(``PK=TENANT#{tenant}``, ``SK=CONFIG`` in the config table). The Tenants API writes them
(``PATCH /tenants/{id}/features``). A reader here needs one ``GetItem`` and no other table.

Settings are named ``<domain>.<setting>`` in documentation and stored with the dot replaced
by an underscore (``collections.tenant_wide_grants_enabled`` is the attribute
``collections_tenant_wide_grants_enabled``).

Caching. An answer is kept for :data:`CACHE_TTL_SECONDS` per tenant and per process, so a
busy authorizer reads the row about once a minute per tenant. A change therefore takes up
to that long to be seen, which is the same bound the authorizer's other caches use.

Failure. A tenant whose row has no value gets the default (``True``). A failed read, or a
stored value that is not a boolean, gets the safe value (``False``: no tenant-wide grant
counts, so no one gets more access than the setting allows). A failed answer is cached for
:data:`ERROR_TTL_SECONDS` only, so a storage fault neither hammers the table nor sticks.

No imports outside the standard library: the caller supplies the boto3 resource.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

__all__ = [
    "CACHE_TTL_SECONDS",
    "ERROR_TTL_SECONDS",
    "TENANT_WIDE_GRANTS_DEFAULT",
    "TENANT_WIDE_GRANTS_SETTING",
    "TenantSettingsReader",
]

#: The documented name of the setting.
TENANT_WIDE_GRANTS_SETTING = "collections.tenant_wide_grants_enabled"
#: The attribute inside ``feature_flags`` that stores it.
_TENANT_WIDE_GRANTS_ATTRIBUTE = "collections_tenant_wide_grants_enabled"
#: Tenant-wide grants are allowed unless a tenant turns them off.
TENANT_WIDE_GRANTS_DEFAULT = True

CACHE_TTL_SECONDS = 60.0
ERROR_TTL_SECONDS = 5.0

_MAX_ENTRIES = 2048


class TenantSettingsReader:
    """Reads tenant settings from the config table with a per-process cache.

    Args:
        resource: A boto3 DynamoDB service resource (a bounded-timeout one in a Lambda
            that sits on a request path).
        table_name: The config table (the one holding ``TENANT#{tenant}`` / ``CONFIG``).
        clock: Monotonic seconds; replaced in tests.
    """

    def __init__(
        self,
        resource: Any,
        table_name: str,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._resource = resource
        self._table_name = table_name
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, bool]] = {}

    def tenant_wide_grants_enabled(self, tenant_id: str) -> bool:
        """``collections.tenant_wide_grants_enabled`` for a tenant (default ``True``).

        ``False`` when the read fails or the stored value is not a boolean.
        """
        if not tenant_id or not self._table_name:
            return False
        now = self._clock()
        with self._lock:
            hit = self._cache.get(tenant_id)
        if hit is not None and hit[0] > now:
            return hit[1]
        value, ttl = self._read(tenant_id)
        with self._lock:
            if len(self._cache) >= _MAX_ENTRIES:
                self._cache.clear()
            self._cache[tenant_id] = (now + ttl, value)
        return value

    def _read(self, tenant_id: str) -> tuple[bool, float]:
        """``(value, ttl)``. Never raises."""
        try:
            item = (
                self._resource.Table(self._table_name)
                .get_item(
                    Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                    ProjectionExpression="#f.#s",
                    ExpressionAttributeNames={
                        "#f": "feature_flags",
                        "#s": _TENANT_WIDE_GRANTS_ATTRIBUTE,
                    },
                )
                .get("Item")
            )
        except Exception:  # any read failure takes the safe value
            return False, ERROR_TTL_SECONDS
        flags = (item or {}).get("feature_flags")
        stored = flags.get(_TENANT_WIDE_GRANTS_ATTRIBUTE) if isinstance(flags, dict) else None
        if stored is None:
            return TENANT_WIDE_GRANTS_DEFAULT, CACHE_TTL_SECONDS
        if isinstance(stored, bool):
            return stored, CACHE_TTL_SECONDS
        return False, ERROR_TTL_SECONDS
