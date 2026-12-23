"""The MCP Apps viewer's segment window for a live-source asset, read from the media service.

``GET /media/tams/{assetId}/window`` (``backend/src/media/api/routes/tams_window.py``)
answers one bounded part of a live-source asset as a flat list of store segments. The
media service owns the store read (the connector's integration credential, the per-asset
time bounds), so ``get_playback`` asks it instead of reading the store here.

The call is made **as the caller**: it forwards the request's own ``Authorization`` and,
for a call that came through the agent gateway, its ``X-ML-Run-Id`` (the gateway's token
is the same for every user; the run names the user). The edge authorizer and the media
service's own asset check therefore decide for the same identity this request has.
Nothing is signed as a service, and the headers go to the platform API only
(``service_url``).

Never raises: the viewer is an extra, and a failed read leaves ``get_playback`` with the
plain link.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote, urlencode

from shared_utilities.service_urls import ServicePaths, service_url

#: The header naming the agent run a gateway call acts for.
RUN_ID_HEADER = "X-ML-Run-Id"
_RUN_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

#: One window read: an asset check and two or three store reads behind it.
TIMEOUT_SECONDS = 12.0
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024

Transport = Callable[[str, dict[str, str], float], tuple[int, bytes]]


def _urllib_transport(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310  # nosec B310
            return response.status, response.read(_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


#: Test seam.
transport: Transport = _urllib_transport


def caller_headers(headers: Mapping[str, Any] | None) -> dict[str, str]:
    """The identity headers of a request to forward: ``Authorization`` and a well-formed
    ``X-ML-Run-Id``. Empty when the request carries no ``Authorization``."""
    out: dict[str, str] = {}
    for name, value in (headers or {}).items():
        key, text = str(name).lower(), str(value or "").strip()
        if key == "authorization" and text:
            out["Authorization"] = text
        elif key == RUN_ID_HEADER.lower() and _RUN_ID.match(text):
            out[RUN_ID_HEADER] = text
    return out if "Authorization" in out else {}


def fetch_playback_window(
    asset_id: str, *, caller: Mapping[str, str], start_ms: int | None
) -> tuple[dict[str, Any] | None, str]:
    """``(window, "")``, or ``(None, why)`` when there is none to hand out.

    ``caller`` is :func:`caller_headers` of the request. ``why`` is a short word for the
    log (``no_caller``, ``status_403``, ``unreachable``, ``invalid``), never a body."""
    if not caller:
        return None, "no_caller"
    url = service_url(ServicePaths.MEDIA, f"tams/{quote(asset_id, safe='')}/window")
    if start_ms is not None:
        url += "?" + urlencode({"startMs": str(int(start_ms))})
    try:
        status, raw = transport(url, {**caller, "Accept": "application/json"}, TIMEOUT_SECONDS)
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, "unreachable"
    if status != 200:
        return None, f"status_{status}"
    if len(raw) > _MAX_RESPONSE_BYTES:
        return None, "invalid"
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "invalid"
    data = payload.get("data") if isinstance(payload, dict) else None
    return (data, "") if isinstance(data, dict) else (None, "invalid")


__all__ = ["RUN_ID_HEADER", "caller_headers", "fetch_playback_window", "transport"]
