"""Tenant settings that other domains read straight from the tenant's config row.

The canonical source. The custom authorizer is bundled with ``Code.from_asset()`` and
cannot import this layer, so ``backend/src/auth/custom_authorizer/tenant_settings.py``
is a byte-identical copy. ``backend/tests/guardrails/test_collection_access_copy_in_sync.py``
fails on any drift.

Where a setting lives. Tenant-level settings belong to the Tenants service and are stored in
the ``settings`` map of the tenant's config row
(``PK=TENANT#{tenant}``, ``SK=CONFIG`` in the config table). The Tenants API writes them
(``PATCH /tenants/{id}/settings``). A reader here needs one ``GetItem`` and no other table.
A row that still holds the old ``feature_flags`` map has no ``settings`` map and reads as
the defaults: there is no fallback read.

Settings are named ``<domain>.<setting>`` in documentation and stored with the dot replaced
by an underscore (``collections.tenant_wide_grants_enabled`` is the attribute
``collections_tenant_wide_grants_enabled``). ``api_keys_enabled`` has no domain prefix and is
stored under its own name.

Caching. An answer is kept for :data:`CACHE_TTL_SECONDS` per tenant and per process, so a
busy authorizer reads the row about once a minute per tenant. A change therefore takes up
to that long to be seen, which is the same bound the authorizer's other caches use. One
``GetItem`` reads every setting this module knows, and the answer for all of them is cached
together, so asking for two settings of one tenant costs one read.

Failure. A tenant whose row has no value gets the default (``True``). A failed read, or a
stored value that is not a boolean, gets the safe value (``False``: no tenant-wide grant
counts and no API key works, so no one gets more access than the setting allows). A failed
answer is cached for :data:`ERROR_TTL_SECONDS` only, so a storage fault neither hammers the
table nor sticks. A bad value in one setting turns off only that setting.

No imports outside the standard library: the caller supplies the boto3 resource.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

__all__ = [
    "API_KEYS_DEFAULT",
    "API_KEYS_SETTING",
    "CACHE_TTL_SECONDS",
    "ERROR_TTL_SECONDS",
    "TENANT_WIDE_GRANTS_DEFAULT",
    "TENANT_WIDE_GRANTS_SETTING",
    "TenantSettingsReader",
]

#: The documented name of the setting.
TENANT_WIDE_GRANTS_SETTING = "collections.tenant_wide_grants_enabled"
#: The attribute inside ``settings`` that stores it.
_TENANT_WIDE_GRANTS_ATTRIBUTE = "collections_tenant_wide_grants_enabled"
#: Tenant-wide grants are allowed unless a tenant turns them off.
TENANT_WIDE_GRANTS_DEFAULT = True

#: The name of the setting, and the attribute inside ``settings`` that stores it.
API_KEYS_SETTING = "api_keys_enabled"  # lambda-security: not-a-secret (a tenant setting's name)
#: API keys work unless a tenant turns them off.
API_KEYS_DEFAULT = True

CACHE_TTL_SECONDS = 60.0
ERROR_TTL_SECONDS = 5.0

_MAX_ENTRIES = 2048

#: (attribute, default) for every setting the one ``GetItem`` reads.
_SETTINGS: tuple[tuple[str, bool], ...] = (
    (_TENANT_WIDE_GRANTS_ATTRIBUTE, TENANT_WIDE_GRANTS_DEFAULT),
    (API_KEYS_SETTING, API_KEYS_DEFAULT),
)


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
        self._cache: dict[str, tuple[float, dict[str, bool]]] = {}

    def tenant_wide_grants_enabled(self, tenant_id: str) -> bool:
        """``collections.tenant_wide_grants_enabled`` for a tenant (default ``True``).

        ``False`` when the read fails or the stored value is not a boolean.
        """
        return self._value(tenant_id, _TENANT_WIDE_GRANTS_ATTRIBUTE)

    def api_keys_enabled(self, tenant_id: str) -> bool:
        """``api_keys_enabled`` for a tenant (default ``True``).

        ``False`` when the read fails or the stored value is not a boolean, so no API key
        works while the setting cannot be read.
        """
        return self._value(tenant_id, API_KEYS_SETTING)

    def _value(self, tenant_id: str, attribute: str) -> bool:
        if not tenant_id or not self._table_name:
            return False
        now = self._clock()
        with self._lock:
            hit = self._cache.get(tenant_id)
        if hit is not None and hit[0] > now:
            return hit[1][attribute]
        values, ttl = self._read(tenant_id)
        with self._lock:
            if len(self._cache) >= _MAX_ENTRIES:
                self._cache.clear()
            self._cache[tenant_id] = (now + ttl, values)
        return values[attribute]

    def _read(self, tenant_id: str) -> tuple[dict[str, bool], float]:
        """``(values, ttl)`` for every setting. Never raises."""
        off = {attribute: False for attribute, _default in _SETTINGS}
        try:
            names = {"#f": "settings"}
            names.update({f"#a{i}": attribute for i, (attribute, _d) in enumerate(_SETTINGS)})
            item = (
                self._resource.Table(self._table_name)
                .get_item(
                    Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                    ProjectionExpression=", ".join(f"#f.#a{i}" for i in range(len(_SETTINGS))),
                    ExpressionAttributeNames=names,
                )
                .get("Item")
            )
        except Exception:  # any read failure takes the safe value
            return off, ERROR_TTL_SECONDS
        stored_map = (item or {}).get("settings")
        values: dict[str, bool] = {}
        ttl = CACHE_TTL_SECONDS
        for attribute, default in _SETTINGS:
            stored = stored_map.get(attribute) if isinstance(stored_map, dict) else None
            if stored is None:
                values[attribute] = default
            elif isinstance(stored, bool):
                values[attribute] = stored
            else:
                values[attribute] = False
                ttl = ERROR_TTL_SECONDS
        return values, ttl
