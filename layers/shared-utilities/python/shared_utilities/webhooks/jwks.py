"""Cached JSON Web Key Set fetch.

Providers that sign with asymmetric keys (fal) publish their public keys as a JWKS.
Fetching it on every delivery would put a third-party HTTPS call on the hot path, so
keys are cached per URL in process memory for at most ``ttl_seconds`` (capped at 24 h —
fal's documented maximum, since its keys rotate).

A failed refresh keeps serving the previous keys until they are ``stale_grace_seconds``
past expiry: a provider's JWKS outage must not reject every delivery it signed with a
key we already hold. With no keys at all, the failure propagates.

The URL can come from a tenant's integration settings (``jwksUrl``), so the default
fetch follows no redirects and refuses hosts that resolve to a non-public address:
otherwise a tenant could point it at the instance metadata service or a VPC endpoint.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

__all__ = ["MAX_JWKS_TTL_SECONDS", "JwksCache", "JwksError"]

MAX_JWKS_TTL_SECONDS = 24 * 60 * 60

Fetcher = Callable[[str], dict[str, Any]]


class JwksError(RuntimeError):
    """The key set could not be fetched or parsed and no usable cached copy exists."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A 3xx surfaces as ``HTTPError`` instead of being followed to another host."""

    def redirect_request(self, *_args: Any, **_kwargs: Any):  # type: ignore[override]
        return None


_OPENER = urllib.request.build_opener(_NoRedirects)


def _require_public_host(host: str, port: int) -> None:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise JwksError("JWKS host does not resolve") from exc
    for info in infos:
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise JwksError("JWKS host resolves to a non-public address")


def _default_fetch(url: str) -> dict[str, Any]:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise JwksError("JWKS URL must be https")
    _require_public_host(parts.hostname, parts.port or 443)
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with _OPENER.open(request, timeout=5) as response:
        return json.loads(response.read(1_048_576))


@dataclass
class _Entry:
    keys: list[dict[str, Any]]
    expires_at: float


class JwksCache:
    """Per-URL key-set cache. One instance per Lambda execution environment."""

    def __init__(
        self,
        fetch: Fetcher | None = None,
        *,
        ttl_seconds: int = 60 * 60,
        stale_grace_seconds: int = 60 * 60,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._fetch = fetch or _default_fetch
        self._ttl = min(ttl_seconds, MAX_JWKS_TTL_SECONDS)
        self._grace = stale_grace_seconds
        self._clock = clock
        self._entries: dict[str, _Entry] = {}

    def keys(self, url: str, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        """The ``keys`` array for ``url``, from cache when fresh."""
        now = self._clock()
        entry = self._entries.get(url)
        if entry and not force_refresh and now < entry.expires_at:
            return entry.keys
        try:
            document = self._fetch(url)
            keys = document.get("keys") if isinstance(document, dict) else None
            if not isinstance(keys, list):
                raise JwksError("JWKS document has no keys array")
        except Exception as exc:
            if entry and now < entry.expires_at + self._grace:
                return entry.keys
            raise JwksError(f"JWKS fetch failed for {url}") from exc
        self._entries[url] = _Entry(
            keys=[key for key in keys if isinstance(key, dict)],
            expires_at=now + self._ttl,
        )
        return self._entries[url].keys

    def clear(self) -> None:
        self._entries.clear()
