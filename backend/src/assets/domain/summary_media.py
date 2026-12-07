"""List-summary media derivation — pure domain logic (no AWS imports).

The GET /assets list returns META#CORE summaries, but card UIs need the
unsigned ``/media/thumb/{key}`` path that lives on the asset's
representation/location rows. This helper derives it straight from the
flat single-table rows of one asset partition (no tree assembly — the
partition may legitimately lack rows this path needs, and the list must
never fail because one asset has no thumbnail yet).

Mirrors the search indexer's ``_extract_thumbnail_path``
(workers/index_assets/logic.py) so the list read and the search index
agree on what an asset's thumbnail is.
"""

from __future__ import annotations

import re
from collections.abc import Callable

#: The representation purpose marking a thumbnail/poster rep.
#:
#: Matched EXACTLY, not by prefix. This was ``startswith("thumbnail")`` and stopped
#: matching the moment purposes became ``type/subtype`` — `still/thumbnail` does not
#: start with `thumbnail`, so every asset lost its grid thumbnail and its srcset
#: silently: both derivations return None, and the client falls back to a
#: `thumbnailPath` that is also None. `media_delivery.kind_for_purpose` had already
#: been migrated and its docstring names this exact failure; this module still
#: claimed to mirror it while no longer doing so.
#:
#: Exact rather than the `still/` TYPE prefix that `kind_for_purpose` uses: that one
#: routes thumbnails and filmstrips alike to /media/thumb, which is correct for
#: delivery, but a filmstrip must never be chosen as an asset's grid thumbnail.
THUMBNAIL_PURPOSE = "still/thumbnail"
MEDIA_THUMB_PREFIX = "/media/thumb/"

#: The representation purpose marking the watchable proxy — the copy the player and
#: grid stream. Matched EXACTLY (canonical ``type/subtype``), like THUMBNAIL_PURPOSE.
VIEWING_PROXY_PURPOSE = "proxy/viewing"
MEDIA_PROXY_PREFIX = "/media/proxy/"


def _is_thumbnail_purpose(purpose: str) -> bool:
    return purpose == THUMBNAIL_PURPOSE


def _is_viewing_proxy_purpose(purpose: str) -> bool:
    return purpose == VIEWING_PROXY_PURPOSE


def _s3_key(uri: str) -> str:
    """Object key of an ``s3://bucket/key`` URI ('' when malformed)."""
    rest = uri[len("s3://") :] if uri.startswith("s3://") else uri
    _bucket, _, key = rest.partition("/")
    return key


#: A thumbnail-ladder tier key — its filename is the rendered long edge
#: (``{width}.webp``, the image-proxy 1.3.0 ladder shape). Kept identical to
#: the frontend's ``extractThumbnailSrcSet`` regex.
_LADDER_TIER_RE = re.compile(r"(?:^|/)(\d{2,4})\.webp$")


def thumbnail_srcset_from_rows(rows: list[dict]) -> list[dict] | None:
    """``[{url, width}, ...]`` srcset entries from one asset's partition rows.

    Every managed location of a thumbnail-purpose representation whose key
    ends ``{width}.webp`` contributes one entry (ascending, deduped by
    width). Single-tier legacy assets (``thumbnail.webp``) yield None and
    renderers fall back to ``thumbnail_path``.

    The LIST read carries no representations, so this pre-derivation is what
    lets the grid build a real ``srcset`` — the detail read derives the same
    entries client-side from the representations it does have.
    """
    thumbnail_rep_ids: set[str] = set()
    for row in rows:
        if row.get("entity_type") != "representation":
            continue
        purposes = [str(p) for p in (row.get("purposes") or [])]
        if any(_is_thumbnail_purpose(p) for p in purposes):
            rep_id = row.get("representation_id")
            if rep_id:
                thumbnail_rep_ids.add(str(rep_id))

    if not thumbnail_rep_ids:
        return None

    entries: list[dict] = []
    seen_widths: set[int] = set()
    for row in rows:
        if row.get("entity_type") != "location":
            continue
        if str(row.get("representation_id") or "") not in thumbnail_rep_ids:
            continue
        if row.get("origin") != "managed" or not row.get("uri"):
            continue
        key = _s3_key(str(row["uri"]))
        match = _LADDER_TIER_RE.search(key)
        if not match:
            continue
        width = int(match.group(1))
        if width in seen_widths:
            continue
        seen_widths.add(width)
        entries.append({"url": f"{MEDIA_THUMB_PREFIX}{key.lstrip('/')}", "width": width})

    if not entries:
        return None
    return sorted(entries, key=lambda e: e["width"])


def _managed_media_path_from_rows(
    rows: list[dict],
    *,
    purpose_matches: Callable[[str], bool],
    media_prefix: str,
) -> str | None:
    """Unsigned ``{media_prefix}{key}`` path for the first managed Location of a
    representation whose purpose set satisfies ``purpose_matches``.

    ``rows`` is the flat row list (representation / component / location entity
    types, e.g. from ``AssetRepository.get_asset_tree``). Returns ``None`` when no
    such managed Location exists — the asset simply has no path of this kind yet.

    The path is unsigned by design: ``/media/*`` is served by the same CloudFront
    distribution as the SPA and authorized by the tenant-scoped media-session cookie
    (``POST /media/access-session``), so it is inert for an unauthenticated caller
    and needs no per-object signing. This is why the list/detail read can embed it
    for free — deriving it is pure string work over rows already held.
    """
    matched_rep_ids: set[str] = set()
    for row in rows:
        if row.get("entity_type") != "representation":
            continue
        purposes = [str(p) for p in (row.get("purposes") or [])]
        if any(purpose_matches(p) for p in purposes):
            rep_id = row.get("representation_id")
            if rep_id:
                matched_rep_ids.add(str(rep_id))

    if not matched_rep_ids:
        return None

    for row in rows:
        if row.get("entity_type") != "location":
            continue
        if str(row.get("representation_id") or "") not in matched_rep_ids:
            continue
        if row.get("origin") == "managed" and row.get("uri"):
            key = _s3_key(str(row["uri"]))
            if key:
                return f"{media_prefix}{key.lstrip('/')}"
    return None


def thumbnail_path_from_rows(rows: list[dict]) -> str | None:
    """Unsigned ``/media/thumb/{key}`` path from one asset's partition rows.

    The first managed Location of a ``still/thumbnail`` representation, or ``None``.
    """
    return _managed_media_path_from_rows(
        rows, purpose_matches=_is_thumbnail_purpose, media_prefix=MEDIA_THUMB_PREFIX
    )


def proxy_path_from_rows(rows: list[dict]) -> str | None:
    """Unsigned ``/media/proxy/{key}`` path from one asset's partition rows.

    The first managed Location of a ``proxy/viewing`` representation, or ``None``.
    This is the watchable copy the player and grid stream: the read APIs embed it
    so a client plays with a single call — no ``POST /assets/{id}/resolve`` and no
    ``POST /media/sign-url``, the tenant media-session cookie authorizes the load.
    """
    return _managed_media_path_from_rows(
        rows, purpose_matches=_is_viewing_proxy_purpose, media_prefix=MEDIA_PROXY_PREFIX
    )
