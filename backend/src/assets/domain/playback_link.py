"""Player links for assistants (pure): request model, readiness, and the link itself."""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlencode

from pydantic import Field

from shared_utilities.models import BaseRequest

#: Representation purposes that mean "a browser can play this".
_PLAYABLE_PURPOSE_PREFIXES = ("proxy/",)
#: Representation statuses that mean the proxy is on its way.
_PENDING_STATUSES = frozenset({"pending", "processing", "queued", "in_progress", "creating"})

#: Allowed end-point overshoot, in seconds: producers clamp and probes disagree by frames,
#: the same tolerance ``segment_service.validate_segment_range`` applies.
_END_TOLERANCE_S = 1.0

Status = Literal["ready", "not_ready", "unavailable"]


class PlaybackLinkRequest(BaseRequest):
    startMs: int | None = Field(default=None, ge=0, description="Open the player at this offset.")
    endMs: int | None = Field(
        default=None, ge=0, description="End of the moment to highlight; must follow startMs."
    )


def readiness(representations: list[dict[str, Any]]) -> Status:
    """``ready`` if a playable proxy is active, ``not_ready`` if one is pending, else ``unavailable``."""
    pending = False
    for rep in representations or []:
        if not isinstance(rep, dict):
            continue
        purposes = [str(p) for p in rep.get("purposes") or []]
        if not any(p.startswith(_PLAYABLE_PURPOSE_PREFIXES) for p in purposes):
            continue
        status = str(rep.get("status") or "").lower()
        if status in ("", "active", "ready", "complete", "completed"):
            return "ready"
        if status in _PENDING_STATUSES:
            pending = True
    return "not_ready" if pending else "unavailable"


def build_playback_link(
    *,
    ui_url: str,
    asset_id: str,
    start_ms: int | None,
    end_ms: int | None,
    duration_seconds: float | None,
    status: Status,
    title: str | None = None,
) -> dict[str, Any]:
    """The deep link and what the assistant should say about it.

    Raises ``ValueError`` with a message fit for the tool error when the times are out of
    range (``INVALID_TIME_RANGE``).
    """
    if start_ms is not None and end_ms is not None and end_ms <= start_ms:
        raise ValueError("INVALID_TIME_RANGE: endMs must be greater than startMs")
    if duration_seconds is not None and duration_seconds > 0:
        limit_ms = int((duration_seconds + _END_TOLERANCE_S) * 1000)
        for name, value in (("startMs", start_ms), ("endMs", end_ms)):
            if value is not None and value > limit_ms:
                raise ValueError(
                    f"INVALID_TIME_RANGE: {name}={value} is beyond the asset duration "
                    f"({duration_seconds:.3f}s)"
                )

    params: dict[str, str] = {}
    if start_ms is not None:
        params["t"] = _seconds(start_ms)
        if end_ms is not None:
            params["te"] = _seconds(end_ms)
    url = f"{ui_url}/assets/{asset_id}"
    if params:
        url += "?" + urlencode(params)
    return {
        "assetId": asset_id,
        "title": title,
        "status": status,
        "playerUrl": url,
        "startMs": start_ms,
        "endMs": end_ms,
        "durationMs": int(duration_seconds * 1000) if duration_seconds else None,
        # The player seeks to startMs and highlights to endMs; it does not stop at endMs.
        "clipEnforced": False,
        "note": _NOTES[status],
    }


_NOTES = {
    "ready": "Open the link to play. Playback has not started; the viewer signs in to Media Lake if needed.",
    "not_ready": "A playable version is still being produced. The link opens the asset page; playback may not be available yet.",
    "unavailable": "No playable version exists for this asset. The link opens the asset page only.",
}


def _seconds(ms: int) -> str:
    s = ms / 1000
    text = f"{s:.3f}".rstrip("0").rstrip(".")
    return text or "0"
