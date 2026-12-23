"""The viewer check behind native TAMS playback, and the platform-call plumbing.

**Viewer check** — ``GET {API}/assets/{assetId}?fields=core`` with the VIEWER's own
``Authorization`` header, so the assets service (and the edge authorizer in front of it)
decides whether this viewer may read this asset. 401/403/404 pass through. The core read
carries ``connectorId``, ``sourceRef``, ``mediaTimeline`` and ``derivation`` from one
item, not the asset's whole tree, and a 200 is kept for :data:`VIEWER_TTL_SECONDS` per
(viewer token, asset) in :data:`viewer_cache`: a live player polls segments every few
seconds and the answer does not change at that rate. Refusals are never cached.

Why 120 s and not a signed playback ticket: a ticket would be a credential this service
mints and verifies itself (a new signing key, its rotation, and either a bearer value
in the URL, where access logs keep it, or a header Omakase would have to forward). The
edge authorizer still checks the viewer's token on every request, so the window only
delays an asset-level change (an unshare, a delete) reaching a container that already
admitted this viewer, by at most :data:`VIEWER_TTL_SECONDS`.

**A call through the agent gateway** carries the gateway client's own token, the same
for every user, and names its user by the run in ``X-ML-Run-Id`` (the edge authorizer's
gateway strategy binds the call to that run's tenant and actor). The viewer check for
such a call forwards the run id beside the token, so the assets service decides for the
run's user, and the cache is keyed on both: keyed on the token alone, one user's
admitted read would answer for every other user of the gateway.

The signed service calls (``tams_store``) go through the same :func:`_send`, and the
same :class:`WindowCache` keeps their answers briefly.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from shared_utilities.service_urls import ServicePaths, service_url

#: Seconds a player is told to wait before retrying a store/upstream outage.
RETRY_AFTER_SECONDS = 5
#: How long a viewer's successful asset check is reused before being asked again.
VIEWER_TTL_SECONDS = 120.0
VIEWER_CACHE_MAX_ENTRIES = 512
ASSET_TIMEOUT_SECONDS = 8.0

#: The header naming the agent run a gateway call acts for (set by the gateway
#: interceptor, read by the edge authorizer's gateway strategy).
RUN_ID_HEADER = "X-ML-Run-Id"
#: A run id as the interceptor mints it; anything else is not forwarded.
_RUN_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

_MAX_RESPONSE_BYTES = 8 * 1024 * 1024


def run_id_of(headers: Mapping[str, Any] | None) -> str:
    """The request's ``X-ML-Run-Id`` (any spelling), or ``""`` when absent or malformed."""
    for name, value in (headers or {}).items():
        if str(name).lower() == RUN_ID_HEADER.lower():
            text = str(value or "").strip()
            return text if _RUN_ID.match(text) else ""
    return ""


@dataclass(frozen=True)
class RouteError:
    """What a playback route answers for a failed upstream call."""

    status: int
    code: str
    message: str
    retry_after: int | None = None


class UpstreamError(Exception):
    """An upstream call failed; ``error`` is what the route answers."""

    def __init__(self, error: RouteError) -> None:
        super().__init__(error.message)
        self.error = error


Transport = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]]


def _urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, bytes]:
    """Send one HTTPS request; ``(status, body)`` for any HTTP answer."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310  # nosec B310
            return response.status, response.read(_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(_MAX_RESPONSE_BYTES + 1)


#: Test seam: replaced by a fake in the route tests.
transport: Transport = _urllib_transport


def _send(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float):
    try:
        status, raw = transport(method, url, headers, body, timeout)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpstreamError(
            RouteError(
                503,
                "UPSTREAM_UNAVAILABLE",
                f"A platform call failed: {type(exc).__name__}",
                RETRY_AFTER_SECONDS,
            )
        ) from None
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise UpstreamError(RouteError(502, "UPSTREAM_RESPONSE_INVALID", "Response too large"))
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, ValueError):
        payload = {}
    return status, payload if isinstance(payload, dict) else {}


def _error_fields(payload: Mapping[str, Any]) -> tuple[str, str]:
    error = payload.get("error")
    if isinstance(error, Mapping):
        return str(error.get("code") or ""), str(error.get("message") or "")
    return "", ""


class WindowCache:
    """``key → (stored_at, value)`` for ``ttl_seconds``, LRU-bounded.

    Safe to share between threads: a segments request reads its sub-ranges concurrently
    (``routes.tams_playback._parallel``), and every read goes through these caches.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float,
        max_entries: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._clock = clock
        self._entries: OrderedDict[tuple, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple) -> Any | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if self._clock() - entry[0] >= self._ttl:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return entry[1]

    def put(self, key: tuple, value: Any) -> None:
        with self._lock:
            self._entries[key] = (self._clock(), value)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


viewer_cache = WindowCache(ttl_seconds=VIEWER_TTL_SECONDS, max_entries=VIEWER_CACHE_MAX_ENTRIES)


def fetch_viewer_asset(asset_id: str, authorization: str, run_id: str = "") -> dict[str, Any]:
    """The asset's core as THIS viewer sees it (their own token).

    ``run_id`` is the request's ``X-ML-Run-Id`` when it came through the agent gateway
    (see the module docstring); it is forwarded and is part of the cache key.

    Raises:
        UpstreamError: 401/403/404 passed through; an assets outage as 503.
    """
    identity = f"{authorization}\n{run_id}"
    key = (hashlib.sha256(identity.encode("utf-8")).hexdigest(), asset_id)
    cached = viewer_cache.get(key)
    if cached is not None:
        return cached
    url = service_url(ServicePaths.ASSETS, quote(asset_id, safe="")) + "?fields=core"
    headers = {"Authorization": authorization, "Accept": "application/json"}
    if run_id:
        headers[RUN_ID_HEADER] = run_id
    status, payload = _send("GET", url, headers, None, ASSET_TIMEOUT_SECONDS)
    if status == 200:
        data = payload.get("data")
        if not isinstance(data, dict):
            raise UpstreamError(
                RouteError(502, "UPSTREAM_RESPONSE_INVALID", "The asset read had no data")
            )
        viewer_cache.put(key, data)
        return data
    code, message = _error_fields(payload)
    if status in (401, 403, 404):
        default = {401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND"}[status]
        raise UpstreamError(RouteError(status, code or default, message or default.title()))
    if status == 429 or status >= 500:
        raise UpstreamError(
            RouteError(
                503, "UPSTREAM_UNAVAILABLE", "The asset service is unavailable", RETRY_AFTER_SECONDS
            )
        )
    raise UpstreamError(RouteError(502, "ASSET_READ_FAILED", f"The asset read failed ({status})"))
