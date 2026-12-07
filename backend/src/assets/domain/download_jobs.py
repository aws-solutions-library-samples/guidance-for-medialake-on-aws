"""Download jobs: states, files, naming, sidecars and selection identity — pure.

A download job is what a request for bytes becomes when it cannot be answered with
one presigned URL right away: several files (zipped), a multi-component asset
(zipped), a metadata sidecar (zipped), or archived bytes that need a restore first.
The job record is the user's handle on that work — the notification links to it, the
``/me`` page lists it, and dismissing the notification does not remove it.

URLs are never stored on the job. They are minted when the user clicks Download, so
a URL is always as fresh as its TTL allows, and a job that waited hours for a restore
does not hand out a link that already expired.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from domain.download_names import NameAllocator, key_basename, sanitize_segment, split_extension
from domain.download_render import spec_signature


class JobState(StrEnum):
    """Lifecycle of a download job."""

    #: Archived files are in the selection and the user has not confirmed a restore.
    RESTORE_REQUIRED = "restore_required"
    #: Restores requested; waiting for S3.
    RESTORING = "restoring"
    #: Segment clips are being cut from their sources (MediaConvert).
    RENDERING = "rendering"
    #: Waiting for the zipper.
    QUEUED = "queued"
    #: Computing CRC-32s (the only pass that reads every byte).
    HASHING = "hashing"
    #: Writing multipart parts.
    ASSEMBLING = "assembling"
    #: Bytes are ready; mint URLs on demand.
    READY = "ready"
    FAILED = "failed"
    CANCELLED = "cancelled"
    #: The zip (or the restored copy) aged out.
    EXPIRED = "expired"


ACTIVE_STATES = frozenset(
    {
        JobState.RESTORE_REQUIRED,
        JobState.RESTORING,
        JobState.RENDERING,
        JobState.QUEUED,
        JobState.HASHING,
        JobState.ASSEMBLING,
    }
)
TERMINAL_STATES = frozenset({JobState.READY, JobState.FAILED, JobState.CANCELLED, JobState.EXPIRED})

_TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.RESTORE_REQUIRED: frozenset(
        {JobState.RESTORING, JobState.CANCELLED, JobState.EXPIRED}
    ),
    JobState.RESTORING: frozenset(
        {JobState.RENDERING, JobState.QUEUED, JobState.READY, JobState.FAILED, JobState.CANCELLED}
    ),
    JobState.RENDERING: frozenset(
        {JobState.QUEUED, JobState.READY, JobState.FAILED, JobState.CANCELLED}
    ),
    JobState.QUEUED: frozenset(
        {JobState.HASHING, JobState.ASSEMBLING, JobState.READY, JobState.FAILED, JobState.CANCELLED}
    ),
    JobState.HASHING: frozenset({JobState.ASSEMBLING, JobState.FAILED, JobState.CANCELLED}),
    JobState.ASSEMBLING: frozenset({JobState.READY, JobState.FAILED, JobState.CANCELLED}),
    JobState.READY: frozenset({JobState.EXPIRED}),
    JobState.FAILED: frozenset(),
    JobState.CANCELLED: frozenset(),
    JobState.EXPIRED: frozenset(),
}


class InvalidTransitionError(ValueError):
    """A job may not move between these states."""


def assert_transition(current: JobState | str, target: JobState | str) -> None:
    src, dst = JobState(current), JobState(target)
    if dst not in _TRANSITIONS[src]:
        raise InvalidTransitionError(f"download job cannot move from {src} to {dst}")


class JobKind(StrEnum):
    #: Each file is downloaded on its own (one file, no sidecar).
    DIRECT = "direct"
    #: The files are delivered as one or more zip volumes.
    ZIP = "zip"


class FileRestoreState(StrEnum):
    NONE = "none"  # readable, no restore involved
    REQUIRED = "required"
    REQUESTED = "requested"
    RESTORED = "restored"


@dataclass
class DownloadFile:
    """One file a job delivers."""

    index: int
    asset_id: str
    archive_path: str
    bucket: str
    key: str
    size: int
    representation_id: str = ""
    component_id: str = ""
    location_id: str = ""
    purpose: str = ""
    content_type: str = ""
    etag: str = ""
    last_modified: str = ""
    storage_class: str = "STANDARD"
    tier: str = "hot"
    family: str | None = None
    restore_state: str = FileRestoreState.NONE.value
    restore_expiry: str | None = None
    #: When this job asked the connector to retrieve the file (epoch seconds). The sweep
    #: uses it to tell a retrieval S3 never started from one still in progress.
    restore_requested_at: int | None = None
    crc32: int | None = None
    #: The ETag the cached ``crc32`` was computed for; a different ETag means new bytes.
    crc32_etag: str = ""
    #: Sidecars are written by the job itself into its work prefix.
    is_sidecar: bool = False
    #: The object version of the source bytes, when the representation version
    #: being downloaded names one. Every read of the source passes it, or an
    #: overwritten key would hand back the newest bytes instead.
    object_version_id: str | None = None
    #: A segment clip: the cut to render (``download_render.render_spec``). Until it is
    #: rendered, ``bucket``/``key`` name the SOURCE (so HEAD, tiers and restores apply to
    #: the bytes MediaConvert reads); afterwards they name the clip.
    render: dict | None = None
    render_state: str = ""
    render_job_id: str = ""
    #: ``size`` is an estimate until the clip exists.
    size_estimated: bool = False
    #: The source's own size: what a restore of an unrendered clip has to bring back.
    source_size: int = 0
    render_output_key: str = ""
    render_error: str = ""

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> DownloadFile:
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in raw.items() if k in known})


@dataclass(frozen=True)
class DownloadLimits:
    """Deploy-config limits (``downloads`` block)."""

    max_job_files: int = 10_000
    max_job_bytes: int | None = None
    #: A browser download is one GET; S3 serves at most 5 TB in one GET.
    max_archive_bytes: int = 5 * 1000**4
    fast_tier_max_bytes: int = 2 * 1024**3
    fast_tier_max_files: int = 500
    presign_ttl_seconds: int = 3600
    zip_retention_days: int = 5
    zip_storage_class: str = "STANDARD"
    restore_days: int = 7
    restore_default_tier: str = "Standard"
    #: Segment clips rendered per job, and their total media duration.
    max_job_segments: int = 100
    max_render_seconds: int = 4 * 3600


@dataclass
class SelectionItem:
    """One requested asset (and, optionally, exactly which copy of it)."""

    asset_id: str
    purpose: str | None = None
    representation_id: str | None = None
    version_id: str | None = None
    component_id: str | None = None
    #: A segment of the asset (``Extent`` wire form); ``None`` downloads the whole asset.
    extent: dict | None = None
    #: ``viewing`` (default) or ``original``; ignored when a purpose or copy is pinned.
    quality: str | None = None


#: Accept list for a download with nothing pinned: what a viewer sees, else the original.
DEFAULT_DOWNLOAD_ACCEPTS = ("proxy/viewing", "source/original")
SOURCE_ORIGINAL = "source/original"


def selection_hash(
    tenant_id: str,
    files: list[DownloadFile],
    *,
    archive_name: str | None = None,
) -> str:
    """A stable identity for "the same zip again" (reuse of a ready job).

    Keyed on the RESOLVED bytes — each file's object, ETag and archive path — not on
    the request. A request names assets, and an asset's current version can change
    after a zip was built; keying on the request handed back a zip of the old bytes.
    The archive name is part of it because it is the downloaded file's name.
    """
    canonical = sorted(
        (f.bucket, f.key, f.etag, f.archive_path, spec_signature(f.render))
        if f.render
        else (f.bucket, f.key, f.etag, f.archive_path)
        for f in files
    )
    payload = json.dumps([tenant_id, canonical, archive_name or ""], separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Naming
# ---------------------------------------------------------------------------


def _purpose_label(purpose: str) -> str:
    return purpose.split("/", 1)[-1] if "/" in purpose else purpose


_VARIANT_CHARS = re.compile(r"[^0-9A-Za-z._-]+")


def variant_label(technical: Mapping[str, Any] | None) -> str:
    """What tells two copies of the same purpose apart: the aspect ratio.

    A social-reframe run registers one ``proxy/reframe`` representation per ratio, each
    carrying ``technical.aspectRatio`` (``9x16``, ``1x1``). Without it both files were
    ``Interview (reframe).mp4`` and the allocator's ``(2)`` was the only difference —
    so the user could not tell the vertical from the square without opening them.
    Empty when the technical block does not say; ``:`` is never emitted (Windows).
    """
    if not isinstance(technical, Mapping):
        return ""
    raw = technical.get("aspectRatio") or technical.get("aspect_ratio") or ""
    if not isinstance(raw, str):
        return ""
    return _VARIANT_CHARS.sub("", raw.strip().replace(":", "x"))[:16]


def asset_stem(title: str | None, fallback_key: str) -> str:
    """The name an asset's files are grouped under: its title without extension."""
    base = title or key_basename(fallback_key) or "asset"
    stem, _ext = split_extension(sanitize_segment(base))
    return stem or "asset"


def _copy_label(purpose: str, variant: str) -> str:
    label = _purpose_label(purpose)
    if variant:
        return f"{label} {variant}" if label else variant
    return label


def file_name_for(
    *,
    title: str | None,
    key: str,
    purpose: str,
    is_original: bool,
    variant: str = "",
) -> str:
    """The download name of a single-file representation.

    The original keeps the asset's own name (its title when that carries the file's
    extension, else the object name). Any other copy says which one it is, so a user
    who downloads the proxy and the original of the same asset gets two
    distinguishable files: ``Interview (viewing).mp4`` next to ``Interview.mov``.
    ``variant`` (see :func:`variant_label`) tells copies of the SAME purpose apart:
    ``Interview (reframe 9x16).mp4`` next to ``Interview (reframe 1x1).mp4``.
    """
    key_name = sanitize_segment(key_basename(key))
    _key_stem, key_ext = split_extension(key_name)
    if is_original:
        if title:
            title_clean = sanitize_segment(title)
            _stem, title_ext = split_extension(title_clean)
            if title_ext and (not key_ext or title_ext.lower() == key_ext.lower()):
                return title_clean
            if key_ext:
                return f"{split_extension(title_clean)[0]}{key_ext}"
        return key_name
    stem = asset_stem(title, key)
    label = _copy_label(purpose, variant)
    return f"{stem} ({label}){key_ext}" if label else f"{stem}{key_ext}"


def folder_name_for(
    *, title: str | None, key: str, purpose: str, is_original: bool, variant: str = ""
) -> str:
    """The folder a multi-component representation's files go in."""
    stem = asset_stem(title, key)
    if is_original:
        return stem
    label = _copy_label(purpose, variant)
    return f"{stem} ({label})" if label else stem


def allocate_paths(files: list[DownloadFile], allocator: NameAllocator | None = None) -> None:
    """Make every ``archive_path`` unique (in place), keeping request order."""
    allocator = allocator or NameAllocator()
    for item in files:
        item.archive_path = allocator.allocate(item.archive_path)


def sidecar_path_for(primary_path: str) -> str:
    """``Interview.metadata.json`` beside ``Interview.mov``; ``Folder/metadata.json`` in a folder."""
    directory, _, leaf = primary_path.rpartition("/")
    if directory:
        return f"{directory}/metadata.json"
    stem, _ext = split_extension(leaf)
    return f"{stem}.metadata.json"


# ---------------------------------------------------------------------------
# Metadata sidecars
# ---------------------------------------------------------------------------

SIDECAR_SCHEMA_VERSION = 1

_CORE_FIELDS = (
    "asset_id",
    "title",
    "asset_type",
    "status",
    "collections",
    "created_at",
    "created_by",
    "updated_at",
    "effective_storage_class",
)
_REP_FIELDS = (
    "representation_id",
    "purposes",
    "structure",
    "current_version_id",
    "technical",
    "size_bytes",
    "content_hash",
    "checksum_algorithm",
    "derived_from",
)


def _pick(row: dict | None, fields: tuple[str, ...]) -> dict:
    row = row or {}
    picked = {name: row.get(name) for name in fields if row.get(name) is not None}
    if isinstance(picked.get("purposes"), set):
        picked["purposes"] = sorted(picked["purposes"])
    return picked


def build_sidecar(
    *,
    core: dict,
    representation: dict | None,
    files: list[DownloadFile],
    metadata_read: dict | None,
    exported_at: str,
    exported_by: str,
) -> dict:
    """The JSON written next to an asset's files when ``includeMetadata`` is set.

    Carries the asset's identity, the representation that was downloaded, the files
    with their archive paths and hashes, and the same metadata read
    ``GET /assets/{id}/metadata`` returns. Bucket names and object keys are left out:
    the sidecar travels with the files to wherever the user takes them, and the
    storage layout is not theirs to carry.
    """
    read = metadata_read or {}
    return {
        "schemaVersion": SIDECAR_SCHEMA_VERSION,
        "exportedAt": exported_at,
        "exportedBy": exported_by,
        "asset": _pick(core, _CORE_FIELDS),
        "representation": _pick(representation, _REP_FIELDS),
        "files": [
            {
                "archivePath": f.archive_path,
                "componentId": f.component_id,
                "sizeBytes": f.size,
                "contentType": f.content_type or None,
                "storageClass": f.storage_class,
                "purpose": f.purpose,
                **({"segment": _sidecar_segment(f.render)} if f.render else {}),
            }
            for f in files
            if not f.is_sidecar
        ],
        "metadata": read.get("metadata") or {},
        "namespaces": read.get("namespaces") or [],
        "schemas": read.get("schemas") or [],
        "complianceStatus": read.get("compliance_status"),
    }


def _sidecar_segment(spec: dict) -> dict:
    """Which part of the asset a clip is, exactly as it was cut."""
    return {
        "ref": {"kind": "asset_segment", "extent": spec.get("extent")},
        "refKey": spec.get("ref_key"),
        "media": spec.get("media"),
        "quality": spec.get("quality"),
        "timecodeSource": "zero-based",
        "startTimecode": spec.get("start_timecode"),
        "endTimecode": spec.get("end_timecode"),
        # MediaConvert includes the end frame of a video clip; for audio-only input the
        # end hundredth is where the clip stops.
        "endTimecodeInclusive": spec.get("media") == "video",
        "frameRate": spec.get("frame_rate") or None,
        "renderedStartSeconds": spec.get("start_seconds"),
        "renderedEndSeconds": spec.get("end_seconds"),
    }


def sidecar_bytes(document: dict) -> bytes:
    """Deterministic, human-readable JSON bytes for a sidecar."""
    return (json.dumps(document, indent=2, sort_keys=True, default=str) + "\n").encode("utf-8")


@dataclass
class JobSummary:
    """Counts the UI shows for a job."""

    file_count: int = 0
    total_bytes: int = 0
    archived_count: int = 0
    asset_count: int = 0
    volumes: list[dict] = field(default_factory=list)


#: Prefix of the request id a download's retrieval carries (``dl-{job_id}-{index}``), so
#: the connector Worker's failure report can be routed back to the job and file.
RETRIEVAL_REQUEST_PREFIX = "dl-"


def retrieval_request_id(job_id: str, index: int) -> str:
    return f"{RETRIEVAL_REQUEST_PREFIX}{job_id}-{index}"


def parse_retrieval_request_id(request_id: str) -> tuple[str, int] | None:
    """``(job_id, index)`` for a download's retrieval request id, else ``None``."""
    if not request_id.startswith(RETRIEVAL_REQUEST_PREFIX):
        return None
    job_id, sep, index = request_id[len(RETRIEVAL_REQUEST_PREFIX) :].rpartition("-")
    if not sep or not job_id or not index.isdigit():
        return None
    return job_id, int(index)
