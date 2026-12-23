"""Config Service gateway: the tenant's reference-library flags.

Reads ``GET /config/policy`` (the tenant's effective policy, readable by every user) on this
service's own identity, forwarding the tenant, so the service can hide a reference-library type
whose flag is off and refuse a collection of that type. Read once per request and kept on the
instance.

A Config outage reads as "off": a flag the service cannot confirm never unlocks a feature (it
fails closed). The ``default`` type and custom types are never gated.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from infra.signed_call import signed_get

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

#: Collection type id -> the camelCase flag the policy answers.
LIBRARY_TYPE_FLAGS: dict[str, str] = {
    "voice": "voiceLibrary",
    "character": "characterLibrary",
    "style": "styleLibrary",
}


class LibraryPolicy:
    """Which reference-library types are enabled for a tenant."""

    def __init__(
        self,
        tenant_id: str,
        *,
        fetch: Callable[[str, str], dict[str, Any] | None] = signed_get,
        configured: Callable[[], bool] = base_url_configured,
    ) -> None:
        self._tenant_id = tenant_id
        self._fetch = fetch
        self._configured = configured
        self._flags: dict[str, Any] | None = None

    def _load(self) -> dict[str, Any]:
        if self._flags is not None:
            return self._flags
        self._flags = {}
        if not self._configured():
            return self._flags
        payload = self._fetch(service_url(ServicePaths.CONFIG, "/policy"), self._tenant_id)
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        flags = data.get("featureFlags") if isinstance(data, dict) else None
        if isinstance(flags, dict):
            self._flags = flags
        return self._flags

    def is_type_enabled(self, type_id: str) -> bool:
        """True for any non-library type; a library type only when its flag is on."""
        flag = LIBRARY_TYPE_FLAGS.get(type_id)
        if flag is None:
            return True
        return bool(self._load().get(flag, False))
