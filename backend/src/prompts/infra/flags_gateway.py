"""Config Service gateway — the tenant's feature flags.

Reads ``GET /config/policy`` — the TENANT's effective policy (its own flags over the
platform defaults) — as the ``prompts-api`` service principal, forwarding
the invocation's tenant, and answers whether a reference-library flag is on, so the
validator can refuse a ``voice`` / ``character`` / ``style`` variable when its library
is not enabled. Flags are read once per request and cached on the gateway.

A Config outage is reported as "off": a flag the service cannot confirm never
unlocks a feature (fail closed), and the author sees a clear validation error
naming the library rather than a 503.
"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger
from infra.sigv4 import signed_request

from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

#: Flag name (snake_case, as in ``config.domain.models.TenantDefaultSettings``) → camelCase wire key.
_FLAG_KEYS = {
    "voice_library": "voiceLibrary",
    "character_library": "characterLibrary",
    "style_library": "styleLibrary",
}


class FlagsGateway:
    def __init__(self, tenant_id: str, endpoint: str | None = None) -> None:
        self.tenant_id = tenant_id
        self._endpoint = (endpoint or "").strip().rstrip("/") or (
            get_base_url() if base_url_configured() else ""
        )
        self._flags: dict[str, Any] | None = None

    def _load(self) -> dict[str, Any]:
        if self._flags is not None:
            return self._flags
        self._flags = {}
        if not self._endpoint:
            return self._flags
        try:
            response = signed_request(
                "GET",
                f"{self._endpoint}/config/policy",
                headers={"X-Tenant-ID": self.tenant_id},
                timeout=3.0,
            )
            if response.status_code == 200:
                payload = json.loads(response.text)
                data = payload.get("data", payload) if isinstance(payload, dict) else {}
                flags = data.get("featureFlags") if isinstance(data, dict) else None
                if isinstance(flags, dict):
                    self._flags = flags
            else:
                logger.warning("Feature flags unavailable", extra={"status": response.status_code})
        except Exception as exc:  # fail closed: an unknown flag is off
            logger.warning("Feature flags lookup failed", extra={"error": str(exc)})
        return self._flags

    def is_enabled(self, flag: str) -> bool:
        flags = self._load()
        return bool(flags.get(_FLAG_KEYS.get(flag, flag), False))
