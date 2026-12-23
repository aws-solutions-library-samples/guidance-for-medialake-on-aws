"""The inline player embed for MCP clients (pure): which bytes, which URLs, how long.

``get_playback`` (``POST /assets/{id}/playback-link``) always returns a link into Media
Lake's own player. For a call from an MCP client (Claude Desktop, claude.ai) it can also
return an *embed*: short-lived CloudFront signed URLs for the asset's proxy rendition and
poster, which the MCP Apps player (``ui://media-lake/player.html``) renders inline in the
conversation. The host frame runs on the host's origin, so it cannot use Media Lake's
tenant media cookie; a signed URL is the only way its ``<video>`` can fetch bytes.

What the owner accepted, and what this module enforces:

* **Proxy rendition and poster only.** Never the source original, never another
  representation. Each URL is signed for exactly one object (no wildcard policy).
* **Managed bytes only.** A proxy whose location is not in the managed derived bucket
  (``origin == "managed"``) gets no embed; the link still works.
* **Expiry: duration + 15 minutes, capped at 4 hours, at least 15 minutes.** The player
  keeps issuing range requests while it plays and seeks, so a fixed short TTL would cut
  playback off mid-asset.
* **Never in model-visible text.** The interceptor moves the embed into the tool
  result's ``_meta`` before the host sees it (the host passes ``_meta`` to the app, not
  to the model) and drops it for clients that are not MCP clients.

A **live-source asset** has no proxy file; its embed is a window of the source store's
segments instead (see "live-source assets" below).

Pure: the caller supplies the representation rows, the media domain and a ``sign``
callable, so the policy is testable without keys or AWS.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

#: Purposes that carry a browser-playable proxy, in preference order.
PROXY_PURPOSES = ("proxy/viewing", "proxy/video")
#: Purpose of the poster still.
POSTER_PURPOSE = "still/thumbnail"
#: A live hour's frames (the live-source filmstrip pipeline); its card's poster.
FILMSTRIP_PURPOSE = "still/filmstrip"
#: A filmstrip frame-size name as it may appear in a signed path.
_FRAME_SIZE_NAME = re.compile(r"[A-Za-z0-9_-]{1,32}")

#: Added to the asset duration so a viewer who pauses or seeks back is not cut off.
TTL_GRACE_SECONDS = 15 * 60
#: Hard ceiling on any embed URL's lifetime, whatever the duration.
TTL_CAP_SECONDS = 4 * 60 * 60
#: Floor, for very short or unknown-duration assets.
TTL_FLOOR_SECONDS = TTL_GRACE_SECONDS

#: CloudFront behavior kinds (mirrors ``domain.media_delivery``; its parity test pins it).
_KIND_PROXY = "proxy"
_KIND_THUMB = "thumb"


def embed_ttl_seconds(duration_seconds: float | None) -> int:
    """Duration + 15 min, clamped to [15 min, 4 h]. Unknown duration gets the cap."""
    if not duration_seconds or duration_seconds <= 0:
        return TTL_CAP_SECONDS
    return int(min(TTL_CAP_SECONDS, max(TTL_FLOOR_SECONDS, duration_seconds + TTL_GRACE_SECONDS)))


def _first_rep(representations: list[dict[str, Any]], purposes: tuple[str, ...]) -> dict | None:
    for purpose in purposes:
        for rep in representations or []:
            if not isinstance(rep, dict):
                continue
            if purpose in [str(p) for p in rep.get("purposes") or []]:
                status = str(rep.get("status") or "").lower()
                if status in ("", "active", "ready", "complete", "completed"):
                    return rep
    return None


def _managed_key(location_rows: list[dict[str, Any]], tenant_id: str) -> str | None:
    """The derived-bucket object key of the one managed file location, tenant-checked."""
    for loc in location_rows or []:
        if loc.get("entity_type") not in (None, "location") or loc.get("origin") != "managed":
            continue
        uri = str(loc.get("uri") or "")
        if not uri.startswith("s3://"):
            continue
        key = uri[len("s3://") :].partition("/")[2]
        # A directory location (filmstrip tiles) is not a playable object.
        if not key or key.endswith("/"):
            continue
        # The tenant's own prefix, or the signer would sign another tenant's bytes on a
        # corrupted row. Both live layouts are accepted (see media sign-url).
        if not (key.startswith(f"tenant/{tenant_id}/") or key.startswith(f"tenants/{tenant_id}/")):
            continue
        if not _safe_key(key):
            continue
        return key
    return None


#: A key the signer may put in a policy ``Resource``. ``*`` and ``?`` are wildcards there,
#: so one would sign more than one object; ``..`` is refused for the reason media
#: sign-url gives (CloudFront's path normalisation is not a tenant boundary); anything
#: outside this set (``#``, ``%``, spaces, non-ASCII) is not a key this platform writes.
_SAFE_KEY = re.compile(r"[A-Za-z0-9/._=+@,:-]+")


def _safe_key(key: str) -> bool:
    return bool(_SAFE_KEY.fullmatch(key)) and ".." not in key.split("/")


def _media_url(media_domain: str, kind: str, key: str) -> str:
    # Percent-encode what is left that a URL treats specially (":" "@" "," "+" "="), so
    # the signed Resource is exactly the URL the player requests.
    return f"https://{media_domain}/media/{kind}/{quote(key, safe='/-_.~')}"


def build_embed(
    *,
    tenant_id: str,
    representations: list[dict[str, Any]],
    subtree: Callable[[str], list[dict[str, Any]]],
    media_domain: str,
    duration_seconds: float | None,
    now_epoch: int,
    sign: Callable[[str, int], str],
) -> dict[str, Any] | None:
    """Signed proxy (and poster) URLs for the inline player, or ``None`` when none apply.

    ``subtree(rep_id)`` returns that representation's component/location rows;
    ``sign(url, expires_epoch)`` returns a CloudFront signed URL for exactly ``url``.
    """
    if not media_domain:
        return None
    proxy = _first_rep(representations, PROXY_PURPOSES)
    if proxy is None:
        return None
    proxy_key = _managed_key(subtree(str(proxy["representation_id"])), tenant_id)
    if proxy_key is None:
        return None
    expires = now_epoch + embed_ttl_seconds(duration_seconds)
    out: dict[str, Any] = {
        "videoUrl": sign(_media_url(media_domain, _KIND_PROXY, proxy_key), expires),
        "mimeType": "video/mp4" if proxy_key.lower().endswith(".mp4") else "",
        "expiresAt": expires,
    }
    poster = _first_rep(representations, (POSTER_PURPOSE,))
    if poster is not None:
        poster_key = _managed_key(subtree(str(poster["representation_id"])), tenant_id)
        if poster_key is not None:
            out["posterUrl"] = sign(_media_url(media_domain, _KIND_THUMB, poster_key), expires)
    return out


# --- live-source assets: a window of store segments ----------------------------------
#
# A live-source asset (a watched source, or a range cut from one) has no proxy file. Its
# media is the source store's own segments, which Media Lake's player reads as TAMS. For
# an MCP client the embed carries one bounded WINDOW of them instead of a video URL: the
# media service's ``GET /media/tams/{assetId}/window`` answer, narrowed here to what the
# viewer needs. The viewer plays the segments itself (Media Source Extensions); nothing
# is copied or rendered for it.
#
# What differs from the file embed (decided 2026-12-14: play in the client, render no
# copy): the URLs are the STORE's presigned URLs (one object each, as the store signed
# them, for as long as the store signed them), not CloudFront URLs for managed bytes.
# They are the URLs the asset page's player already receives.

#: A moment opens this much before its start, so the viewer can step back a little.
LEAD_IN_MS = 5_000
_NANOS = 1_000_000_000


def is_live_source(core: dict[str, Any] | None) -> bool:
    """The asset's media is a source store's (it names its source and its connector)."""
    return bool(isinstance(core, dict) and core.get("source_ref") and core.get("connector_id"))


def window_start_ms(start_ms: int | None) -> int | None:
    """Where the window for a moment at ``start_ms`` begins; ``None`` asks for the
    asset's default part (its start, or its most recent span while it grows)."""
    return None if start_ms is None else max(0, start_ms - LEAD_IN_MS)


def _ns(value: Any) -> int | None:
    try:
        return None if value in (None, "") else int(str(value))
    except ValueError:
        return None


def live_duration_seconds(core: dict[str, Any]) -> float | None:
    """A COMPLETE live-source asset's length, or ``None`` while it grows or is unknown.

    A cut's length is its derivation range; a source's is its timeline. A growing
    asset has no length to check a moment against (its head moves on)."""
    timeline = core.get("media_timeline") if isinstance(core.get("media_timeline"), dict) else {}
    if timeline.get("end") in (None, ""):
        return None
    record = core.get("derivation") if isinstance(core.get("derivation"), dict) else {}
    if core.get("source_asset_id") and record.get("start") not in (None, ""):
        start, end = _ns(record.get("start")), _ns(record.get("end"))
    else:
        start, end = _ns(timeline.get("start")), _ns(timeline.get("end"))
    if start is None or end is None or end <= start:
        return None
    return (end - start) / _NANOS


def has_live_media(core: dict[str, Any]) -> bool:
    """The asset's timeline has begun: Media Lake's own player can play it."""
    timeline = core.get("media_timeline") if isinstance(core.get("media_timeline"), dict) else {}
    return timeline.get("start") not in (None, "")


def playback_readiness(
    core: dict[str, Any], representations: list[dict[str, Any]], duration_seconds: float | None
) -> tuple[str, float | None]:
    """``(status, length in seconds)`` of an asset, as every playback tool reports it.

    A file asset is ``ready`` when a playable proxy is active (:func:`readiness`). A
    live-source asset's media is the store's, not a proxy file: its timeline says whether
    there is any, and how long a complete one is. One rule, so the card ``show_assets``
    draws and the link ``get_playback`` gives never disagree about the same asset.
    """
    from .playback_link import readiness

    status = readiness(representations)
    if is_live_source(core):
        duration_seconds = duration_seconds or live_duration_seconds(core)
        if has_live_media(core):
            status = "ready"
    return status, duration_seconds


def live_complete(core: dict[str, Any]) -> bool:
    """The asset's timeline has ended. The resolve prefers the store's media while a
    live-source asset grows and a managed file once it is complete; the embed follows
    the same rule."""
    timeline = core.get("media_timeline") if isinstance(core.get("media_timeline"), dict) else {}
    return timeline.get("end") not in (None, "")


def tams_embed(window: Any) -> dict[str, Any] | None:
    """The embed for one segment window, or ``None`` when it holds nothing playable.

    ``window`` is the media service's answer. Only well-formed segments are kept (an
    ``https`` URL, a non-negative start, a positive length), and only the fields the
    viewer reads. ``segments`` is the flow that carries the video (a muxed flow, or the
    video flow of a source whose audio is a separate flow, which then comes as
    ``audio``)."""
    if not isinstance(window, dict):
        return None
    segments = _playable_segments(window.get("segments"))
    if not segments:
        return None
    last = segments[-1]
    tams: dict[str, Any] = {
        "segments": segments,
        "startMs": segments[0]["s"],
        "endMs": last["s"] + last["d"],
        "hasEarlier": window.get("hasEarlier") is True,
        "hasLater": window.get("hasLater") is True,
        "growing": window.get("growing") is True,
    }
    audio = _audio(window.get("audio"))
    if audio is not None:
        tams["audio"] = audio
    out: dict[str, Any] = {"tams": tams}
    if _is_int(window.get("expiresAt")):
        out["expiresAt"] = window["expiresAt"]
    return out


def _playable_segments(items: Any, *, before_zero: bool = False) -> list[dict[str, Any]]:
    """The well-formed segments of a list: an ``https`` URL, an integer start and a
    positive integer length. A start before the asset's time 0 is kept only when
    ``before_zero`` says so."""
    segments = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        url, start, length = item.get("url"), item.get("s"), item.get("d")
        if not (isinstance(url, str) and url.startswith("https://")):
            continue
        if not (_is_int(start) and _is_int(length)) or length <= 0:
            continue
        if start < 0 and not before_zero:
            continue
        segments.append({"url": url, "s": start, "d": length})
    return segments


_LANGUAGE = re.compile(r"[A-Za-z0-9]{1,8}(-[A-Za-z0-9]{1,8}){0,4}")


def _audio(audio: Any) -> dict[str, Any] | None:
    """The audio flow's segments beside the video's, for a source whose video and audio
    are separate flows; ``None`` when the window has none.

    The list is played beside the video and never places anything on the asset's time,
    so a first segment that begins before the asset does is kept (the video's first
    segment decides where playback starts). ``language`` is passed on only when it is a
    plain language tag: the viewer writes it into a playlist attribute."""
    if not isinstance(audio, dict):
        return None
    segments = _playable_segments(audio.get("segments"), before_zero=True)
    if not segments:
        return None
    out: dict[str, Any] = {"segments": segments}
    language = audio.get("language")
    if isinstance(language, str) and _LANGUAGE.fullmatch(language):
        out["language"] = language
    return out


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def wall_origin_ms(core: dict[str, Any]) -> int | None:
    """The UTC instant (epoch milliseconds) of a live-source asset's own time 0, or
    ``None`` when its clock is not a wall clock.

    Time 0 is where the segment window counts from: a cut's derivation start, else the
    source's timeline start. Its media time is read in the timeline's ``clock``
    (``live_sources.clock``, the connector's setting for its store), as the live-source
    metrics read the head and the derivation rules find the hour. ``unknown``, or no
    clock, has no wall time.
    """
    from shared_utilities.live_sources.clock import wall_delta_seconds

    timeline = core.get("media_timeline") if isinstance(core.get("media_timeline"), dict) else {}
    clock = timeline.get("clock") if isinstance(timeline.get("clock"), dict) else {}
    # A stored offset is a DynamoDB Decimal; the clock module reads any number.
    seconds = wall_delta_seconds(clock)
    if seconds is None:
        return None
    record = core.get("derivation") if isinstance(core.get("derivation"), dict) else {}
    origin = _ns(record.get("start")) if core.get("source_asset_id") else None
    if origin is None:
        origin = _ns(timeline.get("start"))
    if origin is None:
        return None
    return round(origin / 1_000_000 + seconds * 1000)


def rows_within(rows: list[dict[str, Any]], start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    """The transcript rows that overlap ``[start_ms, end_ms)``: a window's viewer shows
    only the part it plays."""
    return [r for r in rows or [] if r["s"] < end_ms and max(r["e"], r["s"] + 1) > start_ms]


# --- transcript beside the player ----------------------------------------------------

#: Lanes that carry a readable transcript, in preference order. A row's text is its
#: ``payload.label`` (speaker turns) or ``payload.text``.
TRANSCRIPT_LANES = ("audio.speaker-turns", "audio.transcript")
#: Rows shipped to the player at most. A 47-minute news programme has ~80 speaker turns
#: and ~550 sentences; this keeps a multi-hour asset to a bounded payload.
TRANSCRIPT_MAX_ROWS = 1500
#: Characters kept per row; longer turns are cut with an ellipsis.
TRANSCRIPT_MAX_CHARS = 600


def transcript_lane(alias_rows: list[dict[str, Any]]) -> tuple[str, int] | None:
    """``(namespace, production version)`` of the first transcript lane present."""
    by_ns = {str(r.get("namespace") or ""): r for r in alias_rows or [] if isinstance(r, dict)}
    for ns in TRANSCRIPT_LANES:
        row = by_ns.get(ns)
        if row is not None and row.get("production") is not None:
            return ns, int(row["production"])
    return None


def transcript_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compact, time-ordered rows for the player: start/end ms, text, speaker.

    Text is what the user can already read through ``list_asset_segments``; it goes to
    the player (``_meta``), not the model. Rows without text are skipped.
    """
    out: list[dict[str, Any]] = []
    for row in rows or []:
        payload = row.get("payload") or {}
        text = payload.get("label") or payload.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        text = " ".join(text.split())
        if len(text) > TRANSCRIPT_MAX_CHARS:
            text = text[: TRANSCRIPT_MAX_CHARS - 3] + "..."
        item: dict[str, Any] = {
            "s": int(row.get("start_ms") or 0),
            "e": int(row.get("end_ms") or 0),
            "t": text,
        }
        speaker = payload.get("speaker") or payload.get("speaker_id")
        if isinstance(speaker, str) and speaker:
            item["sp"] = speaker[:64]
        out.append(item)
        if len(out) >= TRANSCRIPT_MAX_ROWS:
            break
    out.sort(key=lambda r: r["s"])
    return out


# --- poster grid (show_assets) -------------------------------------------------------

#: A grid shows at most this many assets: one signed poster each.
GRID_MAX_ASSETS = 12
#: Posters in a grid are stills for browsing, not playback: short-lived.
POSTER_TTL_SECONDS = 15 * 60


def poster_url(
    *,
    tenant_id: str,
    representations: list[dict[str, Any]],
    subtree: Callable[[str], list[dict[str, Any]]],
    media_domain: str,
    expires_epoch: int,
    sign: Callable[[str, int], str],
) -> str | None:
    """One signed poster URL (same object rules as the player embed), or ``None``."""
    if not media_domain:
        return None
    poster = _first_rep(representations, (POSTER_PURPOSE,))
    key = None
    if poster is not None:
        key = _managed_key(subtree(str(poster["representation_id"])), tenant_id)
    if key is None:
        # A live hour has no thumbnail of its own; its filmstrip has frames.
        filmstrip = _first_rep(representations, (FILMSTRIP_PURPOSE,))
        if filmstrip is not None:
            key = filmstrip_frame_key(
                filmstrip, subtree(str(filmstrip["representation_id"])), tenant_id
            )
    if key is None:
        return None
    return sign(_media_url(media_domain, _KIND_THUMB, key), expires_epoch)


def _number(value: Any) -> float | None:
    try:
        return None if value in (None, "") or isinstance(value, bool) else float(str(value))
    except ValueError:
        return None


def filmstrip_frame_key(
    representation: dict[str, Any], location_rows: list[dict[str, Any]], tenant_id: str
) -> str | None:
    """The object key of the newest frame of a live hour's filmstrip, or ``None``.

    The filmstrip (``still/filmstrip``, written by the Append Window Filmstrip node)
    keeps one JPEG per grid time under ``{representation}/{size}/{t_ms:08d}.jpg`` and
    records ``covered_until_seconds``: the newest frame's time plus one interval. That
    frame is the one the record proves exists, so no bucket listing is needed. The frames
    location is a prefix; it gets the same checks as a file location (managed, the
    caller's tenant, a safe key), and the size name must be a plain name.
    """
    technical = representation.get("technical")
    technical = technical if isinstance(technical, dict) else {}

    def field(snake: str, camel: str) -> Any:
        value = technical.get(snake)
        return technical.get(camel) if value is None else value

    interval = _number(field("interval_seconds", "intervalSeconds"))
    covered = _number(field("covered_until_seconds", "coveredUntilSeconds"))
    if not interval or interval <= 0 or covered is None:
        return None
    frame_ms = round(covered * 1000) - round(interval * 1000)
    if frame_ms < 0:
        return None
    sizes = [s for s in field("frame_sizes", "frameSizes") or [] if isinstance(s, dict)]
    scrub = next((s for s in sizes if s.get("role") == "scrub"), sizes[0] if sizes else None)
    name = str((scrub or {}).get("name") or "")
    if not _FRAME_SIZE_NAME.fullmatch(name):
        return None
    for loc in location_rows or []:
        if loc.get("entity_type") not in (None, "location") or loc.get("origin") != "managed":
            continue
        uri = str(loc.get("uri") or "")
        if not uri.startswith("s3://"):
            continue
        prefix = uri[len("s3://") :].partition("/")[2]
        if not prefix.endswith(f"/{name}/"):
            continue
        if not prefix.startswith((f"tenant/{tenant_id}/", f"tenants/{tenant_id}/")):
            continue
        if not _safe_key(prefix):
            continue
        return f"{prefix}{frame_ms:08d}.jpg"
    return None
