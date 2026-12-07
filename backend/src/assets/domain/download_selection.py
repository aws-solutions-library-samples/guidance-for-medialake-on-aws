"""Turn a download selection into concrete files — pure (repository injected).

Uses the resolver's own building blocks (ranking, version pinning, the authorization
chokepoint) rather than :func:`domain.resolve_service.resolve`, because a download
needs what ``resolve`` deliberately withholds: the cold Locations of an archived
representation. ``resolve`` answers "can a player use these bytes now"; a download
answers "which bytes, and what does it take to get them" — an archived master is a
restore, not a refusal.

Every refusal is per item with a stable code, so a 50-asset selection with one asset
the user may not download still downloads the other 49 and says which one was left out.
"""

from __future__ import annotations

import mimetypes
from dataclasses import dataclass, field
from fractions import Fraction

from domain.download_jobs import (
    DEFAULT_DOWNLOAD_ACCEPTS,
    SOURCE_ORIGINAL,
    DownloadFile,
    SelectionItem,
    asset_stem,
    file_name_for,
    folder_name_for,
    variant_label,
)
from domain.download_names import key_basename, sanitize_segment
from domain.download_render import (
    RenderKind,
    RenderMedia,
    RenderQuality,
    RenderState,
    audio_window,
    box_label,
    box_spec,
    clip_label,
    cut_spec,
    estimate_bytes,
    frame_at,
    output_content_type,
    output_extension,
    render_spec,
    snap_frame_rate,
    video_window,
)
from domain.lifecycle import LifecycleState, state_of
from domain.media_delivery import parse_s3_uri
from domain.purposes import PurposeType, UnknownPurposeError
from domain.representation import RepresentationStructure
from domain.resolve_authz import authorize_resolution
from domain.resolve_service import _select_exact_generation, _snapshot_subtree
from domain.resolver import rank_representations
from domain.segment_service import resolve_asset_duration_seconds

from shared_utilities.refs import RefError, parse_ref, ref_key

DOWNLOAD_ACTION = "asset:download"

#: Statuses at which a Location still names real bytes (hot or cold).
_PRESENT_STATUSES = frozenset(
    {"available", "restore_completed", "restore_initiated", "restore_expired"}
)
_USABLE_FIRST = ("available", "restore_completed", "restore_initiated", "restore_expired")


class RejectCode:
    NOT_FOUND = "ASSET_NOT_FOUND"
    INVALID_PURPOSE = "INVALID_PURPOSE"
    NO_MATCH = "REPRESENTATION_UNAVAILABLE"
    DENIED = "FORBIDDEN"
    ABSENT = "BYTES_UNAVAILABLE"
    TOO_LARGE = "FILE_TOO_LARGE_FOR_BROWSER"
    ERROR = "INTERNAL_ERROR"
    INVALID_SEGMENT = "INVALID_SEGMENT"
    SEGMENT_KIND = "SEGMENT_KIND_UNSUPPORTED"
    SEGMENT_SOURCE = "SEGMENT_SOURCE_UNSUPPORTED"
    SEGMENT_RANGE = "SEGMENT_OUT_OF_RANGE"
    FRAME_RATE = "FRAME_RATE_UNKNOWN"
    RENDER_FAILED = "RENDER_FAILED"


@dataclass
class Rejection:
    item: SelectionItem
    code: str
    reason: str

    def as_dict(self) -> dict:
        out = {"asset_id": self.item.asset_id, "code": self.code, "reason": self.reason}
        if self.item.extent is not None:
            # Which segment: an asset can be in the selection whole and as several parts.
            out["extent"] = self.item.extent
        return out


@dataclass
class ResolvedItem:
    item: SelectionItem
    core: dict
    representation: dict
    files: list[DownloadFile] = field(default_factory=list)

    @property
    def multi_file(self) -> bool:
        return len(self.files) > 1


def _all_types() -> list[str]:
    return [t.value for t in PurposeType]


def _pick_location(locations: list[dict]) -> dict | None:
    present = [loc for loc in locations if loc.get("storage_status") in _PRESENT_STATUSES]
    for status in _USABLE_FIRST:
        for loc in present:
            if loc.get("storage_status") == status and str(loc.get("uri", "")).startswith("s3://"):
                return loc
    return None


def _content_type(name: str) -> str:
    guessed, _ = mimetypes.guess_type(name)
    return guessed or "application/octet-stream"


def resolve_item(repo, *, tenant_id: str, item: SelectionItem, ctx) -> ResolvedItem | Rejection:
    """Resolve one selection item to the files it downloads."""
    core = repo.find_meta_core(tenant_id, item.asset_id)
    # A purging asset is going away; trashed and archived assets keep their bytes
    # but are no longer offered once purge has started.
    if core is None or state_of(core) is LifecycleState.PURGING:
        return Rejection(item, RejectCode.NOT_FOUND, "asset not found")

    segment = None
    if item.extent is not None:
        segment = _parse_segment(item)
        if isinstance(segment, Rejection):
            return segment
    quality = _quality(item.quality)

    constraints: dict = {}
    if item.representation_id:
        constraints["representationId"] = item.representation_id
        if item.version_id is not None:
            constraints["representationVersionId"] = item.version_id
    candidates, snapshot = _select_exact_generation(repo, tenant_id, item.asset_id, constraints)

    if item.purpose:
        accepts = [item.purpose]
    elif item.representation_id:
        accepts = _all_types()
    elif quality is RenderQuality.ORIGINAL:
        accepts = [SOURCE_ORIGINAL]
    else:
        accepts = list(DEFAULT_DOWNLOAD_ACCEPTS)
    if (
        segment is not None
        and segment[1].kind == "page_range"
        and str(core.get("asset_type") or "").lower() == "document"
        and not item.representation_id
    ):
        # Pages are cut from a PDF, which for an office document is a derived copy.
        candidates = _pdf_candidates(repo, tenant_id, item.asset_id, candidates)
    try:
        match = (
            _clip_source(candidates, accepts)
            if segment is not None
            else rank_representations(candidates, accepts=accepts, constraints={})
        )
    except UnknownPurposeError as exc:
        return Rejection(item, RejectCode.INVALID_PURPOSE, str(exc))
    if match is None:
        if segment is not None:
            return Rejection(
                item,
                RejectCode.SEGMENT_SOURCE,
                "no PDF of this document to take the pages from"
                if segment[1].kind == "page_range"
                else "no single-file copy of this asset to cut the segment from",
            )
        return Rejection(item, RejectCode.NO_MATCH, "no representation matches the request")

    winner = match.representation
    if not authorize_resolution(ctx, winner, action=DOWNLOAD_ACTION):
        return Rejection(item, RejectCode.DENIED, "not authorized to download this asset")

    rep_id = winner["representation_id"]
    rows = (
        _snapshot_subtree(repo, tenant_id, item.asset_id, rep_id, snapshot)
        if snapshot is not None
        else repo.get_representation_subtree(tenant_id, item.asset_id, rep_id)
    )
    components = [r for r in rows if r.get("entity_type") == "component"]
    if item.component_id:
        components = [c for c in components if c.get("component_id") == item.component_id]
    if not components:
        return Rejection(item, RejectCode.ABSENT, "the representation has no files")
    locations = [r for r in rows if r.get("entity_type") == "location"]

    purposes = winner.get("purposes") or []
    purpose = str(match.purpose)
    is_original = SOURCE_ORIGINAL in set(purposes) or purpose == SOURCE_ORIGINAL
    title = core.get("title")
    # Copies of one purpose differ by ratio (a social-reframe pack): say so in the name.
    variant = "" if is_original else variant_label(winner.get("technical"))
    structure = str(winner.get("structure") or RepresentationStructure.SINGLE_FILE.value)
    as_folder = len(components) > 1 or structure != RepresentationStructure.SINGLE_FILE.value

    files: list[DownloadFile] = []
    folder: str | None = None
    for component in sorted(components, key=lambda c: str(c.get("component_id"))):
        comp_locations = [
            loc for loc in locations if loc.get("component_id") == component.get("component_id")
        ]
        chosen = _pick_location(comp_locations)
        if chosen is None:
            return Rejection(
                item,
                RejectCode.ABSENT,
                f"component {component.get('component_id')} has no stored bytes",
            )
        bucket, key = parse_s3_uri(chosen["uri"])
        if as_folder:
            folder = folder or folder_name_for(
                title=title, key=key, purpose=purpose, is_original=is_original, variant=variant
            )
            path = f"{folder}/{sanitize_segment(key_basename(key))}"
        else:
            path = file_name_for(
                title=title, key=key, purpose=purpose, is_original=is_original, variant=variant
            )
        files.append(
            DownloadFile(
                index=0,
                asset_id=item.asset_id,
                archive_path=path,
                bucket=bucket,
                key=key,
                size=int(component.get("size_bytes") or 0),
                representation_id=rep_id,
                component_id=str(component.get("component_id") or ""),
                location_id=str(chosen.get("location_id") or ""),
                purpose=purpose,
                content_type=_content_type(path),
                storage_class=str(chosen.get("storage_class") or "STANDARD"),
                crc32=_cached_crc(chosen),
                crc32_etag=str(chosen.get("zip_crc32_etag") or ""),
                object_version_id=chosen.get("object_version_id") or None,
            )
        )
    resolved = ResolvedItem(item=item, core=core, representation=winner, files=files)
    if segment is not None:
        return _as_clip(resolved, segment, quality=quality, candidates=candidates)
    return resolved


# ---------------------------------------------------------------------------
# Segments (rendered clips)
# ---------------------------------------------------------------------------


def _quality(raw: str | None) -> RenderQuality:
    try:
        return RenderQuality(raw) if raw else RenderQuality.VIEWING
    except ValueError:
        return RenderQuality.VIEWING


def _parse_segment(item: SelectionItem):
    """``(ref, extent)`` for a segment, or a per-item :class:`Rejection`."""
    try:
        ref = parse_ref({"kind": "asset_segment", "assetId": item.asset_id, "extent": item.extent})
    except RefError as exc:
        return Rejection(item, RejectCode.INVALID_SEGMENT, f"the segment is not valid: {exc}")
    return ref, ref.extent


def _pdf_candidates(repo, tenant_id: str, asset_id: str, candidates: list[dict]) -> list[dict]:
    """The single-file copies whose file is a PDF (an office original's PDF is derived)."""
    out = []
    for rep in candidates:
        if str(rep.get("structure") or "single_file") != "single_file":
            continue
        rows = repo.get_representation_subtree(tenant_id, asset_id, rep["representation_id"])
        if any(
            r.get("entity_type") == "location" and str(r.get("uri", "")).lower().endswith(".pdf")
            for r in rows
        ):
            out.append(rep)
    return out


def _clip_source(candidates: list[dict], accepts: list[str]):
    """The best SINGLE-FILE copy for the accept list: a ladder or a frame folder is not a
    file MediaConvert can cut. Falls back to the original when the preferred copy isn't."""
    for purposes in ([p] for p in [*accepts, SOURCE_ORIGINAL]):
        single = [
            c
            for c in candidates
            if str(c.get("structure") or RepresentationStructure.SINGLE_FILE.value)
            == RepresentationStructure.SINGLE_FILE.value
        ]
        match = rank_representations(single, accepts=purposes, constraints={})
        if match is not None:
            return match
    return None


def _tracks(technical: dict | None, kind: str) -> list[dict] | None:
    """The technical block's track list, or ``None`` when the block does not say."""
    if not isinstance(technical, dict) or kind not in technical:
        return None
    value = technical.get(kind)
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [t for t in value if isinstance(t, dict)]
    return None


def _media_facts(winner: dict, candidates: list[dict], core: dict):
    """``(media, frame_rate, has_audio)`` from the chosen copy, else any other copy.

    The copy being cut answers first: a proxy may have dropped an audio track the
    original carries. A copy whose technical block is silent about a track kind does
    not count as "none".
    """
    ordered = [winner] + [c for c in candidates if c is not winner]
    video = audio = None
    rate = None
    for rep in ordered:
        technical = rep.get("technical") or {}
        v, a = _tracks(technical, "video"), _tracks(technical, "audio")
        if video is None and v is not None:
            video = v
        if audio is None and a is not None:
            audio = a
        if rate is None:
            for track in v or []:
                rate = snap_frame_rate(track.get("frame_rate", track.get("frameRate")))
                if rate:
                    break
        if video is not None and audio is not None and (rate or not video):
            break
    asset_type = str(core.get("asset_type") or "").lower()
    if asset_type in ("image", "document"):
        return RenderMedia(asset_type), None, False
    if video or (video is None and asset_type == "video"):
        media = RenderMedia.VIDEO
    elif audio or asset_type == "audio":
        media = RenderMedia.AUDIO
    else:
        return None, None, False
    # Unknown audio is assumed present: a video with sound is the common case, and a
    # wrong guess fails one render with MediaConvert's reason instead of silently
    # dropping a soundtrack.
    has_audio = True if audio is None else bool(audio)
    return media, rate, has_audio


def _as_clip(
    resolved: ResolvedItem,
    segment,
    *,
    quality: RenderQuality,
    candidates: list[dict],
) -> ResolvedItem | Rejection:
    """Turn the resolved source file into the file the segment downloads as."""
    item, core, winner = resolved.item, resolved.core, resolved.representation
    ref, extent = segment
    primary = next((f for f in resolved.files if not f.key.endswith("/")), None)
    if primary is None:
        return Rejection(item, RejectCode.SEGMENT_SOURCE, "the source copy has no single file")
    media, rate, has_audio = _media_facts(winner, candidates, core)
    if media is None:
        return Rejection(
            item, RejectCode.SEGMENT_SOURCE, "this kind of asset has no segments to download"
        )
    duration = resolve_asset_duration_seconds(core, candidates)
    limit = Fraction(str(duration)) if duration else None
    stem = asset_stem(core.get("title"), primary.key)
    source_uri = f"s3://{primary.bucket}/{primary.key}"
    common = {"ref_key": ref_key(ref), "extent": item.extent or {}, "source_uri": source_uri}

    def need_rate():
        return Rejection(
            item,
            RejectCode.FRAME_RATE,
            "the frame rate of this video is not known, so the frame cannot be found "
            "exactly; run media info on the asset first",
        )

    def past_end(t: Fraction):
        return Rejection(
            item,
            RejectCode.SEGMENT_RANGE,
            f"the segment is at {float(t):.3f}s, after the end of the media ({float(limit):.3f}s)",
        )

    def unsupported(what: str):
        return Rejection(item, RejectCode.SEGMENT_KIND, what)

    kind = extent.kind
    if kind == "time_range":
        if media not in (RenderMedia.VIDEO, RenderMedia.AUDIO):
            return unsupported(f"a time range of a {media.value} has no media to cut")
        return _as_time_range(
            resolved,
            primary,
            extent,
            media,
            rate,
            has_audio,
            quality,
            stem,
            limit,
            need_rate,
            past_end,
            common,
        )

    if kind == "time_point":
        if media is not RenderMedia.VIDEO:
            return unsupported(
                f"only a point in a video can be downloaded (a still frame), not in a {media.value}"
            )
        if rate is None:
            return need_rate()
        t = extent.time.seconds
        if limit is not None and t >= limit:
            return past_end(t)
        frame = frame_at(t, rate)
        spec = cut_spec(
            kind=RenderKind.STILL, media=media, quality=quality, frame=frame, rate=rate, **common
        )
        label = f"frame {frame.timecode.replace(':', '-')}"
    elif kind == "region":
        frame = None
        if media is RenderMedia.VIDEO:
            if extent.frame_time is None:
                return unsupported("a region of a video needs the frame it is on")
            if rate is None:
                return need_rate()
            t = extent.frame_time.seconds
            if limit is not None and t >= limit:
                return past_end(t)
            frame = frame_at(t, rate)
        elif media is not RenderMedia.IMAGE:
            return unsupported(f"a region of a {media.value} cannot be downloaded")
        box = box_spec(extent.box)
        spec = cut_spec(
            kind=RenderKind.CROP,
            media=media,
            quality=quality,
            frame=frame,
            rate=rate,
            box=box,
            **common,
        )
        label = (
            f"frame {frame.timecode.replace(':', '-')} " if frame else ""
        ) + f"region {box_label(box)}"
    elif kind == "page_range":
        if media is not RenderMedia.DOCUMENT:
            return unsupported(f"pages of a {media.value} cannot be downloaded")
        pages = (int(extent.page_start), int(extent.page_end))
        spec = cut_spec(kind=RenderKind.PAGES, media=media, quality=quality, pages=pages, **common)
        label = f"page {pages[0]}" if pages[0] == pages[1] else f"pages {pages[0]}-{pages[1]}"
    else:  # pragma: no cover - parse_ref admits no other kind
        return unsupported(f"{kind} segments cannot be downloaded")

    render_kind = RenderKind(spec["kind"])
    extension = output_extension(media, quality, render_kind)
    primary.archive_path = sanitize_segment(f"{stem} {label}{extension}")
    primary.content_type = output_content_type(media, quality, render_kind)
    if render_kind is RenderKind.PAGES:
        primary.size = max(1, primary.size)  # at most the whole document
    elif render_kind is RenderKind.CROP and media is RenderMedia.IMAGE:
        b = spec["box"]
        primary.size = max(1, int(primary.size * Fraction(b["width"]) * Fraction(b["height"])))
    else:
        primary.size = 2 * 1024 * 1024  # a PNG frame; replaced by the real size
    primary.size_estimated = True
    primary.render = spec
    primary.render_state = RenderState.PENDING.value
    resolved.files = [primary]
    return resolved


def _as_time_range(
    resolved,
    primary,
    extent,
    media,
    rate,
    has_audio,
    quality,
    stem,
    limit,
    need_rate,
    past_end,
    common,
):
    item = resolved.item
    start = extent.time_range.start_time.seconds
    end = start + extent.time_range.duration.seconds
    if media is RenderMedia.VIDEO and rate is None:
        return need_rate()
    if limit is not None:
        if start >= limit:
            return past_end(start)
        end = min(end, limit)
    try:
        window = (
            video_window(start, end, rate)
            if media is RenderMedia.VIDEO
            else audio_window(start, end)
        )
    except ValueError as exc:
        return Rejection(item, RejectCode.INVALID_SEGMENT, str(exc))
    extension = output_extension(media, quality)
    primary.archive_path = sanitize_segment(f"{stem} {clip_label(window)}{extension}")
    primary.content_type = output_content_type(media, quality)
    primary.size = estimate_bytes(
        media=media,
        quality=quality,
        seconds=window.duration_seconds,
        source_bytes=primary.size,
        source_seconds=float(limit) if limit else None,
    )
    primary.size_estimated = True
    primary.render = render_spec(
        media=media,
        quality=quality,
        window=window,
        rate=rate if media is RenderMedia.VIDEO else None,
        has_audio=has_audio,
        **common,
    )
    primary.render_state = RenderState.PENDING.value
    resolved.files = [primary]
    return resolved


def _cached_crc(location: dict) -> int | None:
    """A CRC-32 recorded by an earlier zip, valid only for the same object version."""
    crc = location.get("zip_crc32")
    if crc is None:
        return None
    try:
        return int(crc)
    except (TypeError, ValueError):
        return None
