"""Download orchestration for the API — pure (ports injected).

``DownloadService`` answers the user's request:

* **One readable file, no sidecar** → presigned URLs straight back (``mode: direct``).
  No job, no queue, no wait: the browser starts the download from the response.
* **Anything else** → a download job (``mode: job``). Several files or a multi-file
  representation are zipped; ``includeMetadata`` adds JSON sidecars (and therefore a
  zip); archived bytes need a restore the user confirms first.

All per-item work (resolve, then ``HeadObject``) runs in parallel. The HEAD is not
optional: the stored Location records the storage class at registration, S3 lifecycle
rules move objects without telling anyone, and the size/ETag the zip layout is built
from must be the bytes S3 holds now.
"""

from __future__ import annotations

import mimetypes
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from domain.download_jobs import (
    ACTIVE_STATES,
    DownloadFile,
    DownloadLimits,
    FileRestoreState,
    JobKind,
    JobState,
    SelectionItem,
    allocate_paths,
    selection_hash,
    sidecar_path_for,
)
from domain.download_names import NameAllocator, sanitize_segment
from domain.download_ports import (
    AccessDeniedError,
    JobsPort,
    ObjectMissingError,
    QueuePort,
    StorageError,
    StoragePort,
)
from domain.download_render import RenderState, render_seconds
from domain.download_selection import RejectCode, Rejection, ResolvedItem, resolve_item
from domain.storage_tier import (
    RetrievalTier,
    Tier,
    TierInfo,
    classify_head,
    parse_retrieval_tier,
)

logger = Logger(child=True)

#: Parallelism for per-item resolve + HEAD. I/O-bound (DynamoDB), so threads.
_RESOLVE_WORKERS = 32
RESTORE_PERMISSION = "assets:restore"
_DAY = 86_400


class DownloadError(Exception):
    """A request-level failure the API maps to an HTTP error."""

    status = 400
    code = "DOWNLOAD_INVALID"

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.details = details or {}


class DownloadNotFoundError(DownloadError):
    status = 404
    code = "DOWNLOAD_NOT_FOUND"


class DownloadForbiddenError(DownloadError):
    status = 403
    code = "FORBIDDEN"


class DownloadConflictError(DownloadError):
    status = 409
    code = "DOWNLOAD_CONFLICT"


class NothingToDownloadError(DownloadError):
    status = 422
    code = "DOWNLOAD_NOTHING_TO_DOWNLOAD"


class DownloadUnavailableError(DownloadError):
    status = 503
    code = "DOWNLOAD_UNAVAILABLE"


class DownloadLimitError(DownloadError):
    status = 400
    code = "DOWNLOAD_LIMIT_EXCEEDED"


@dataclass(frozen=True)
class DownloadTarget:
    """Where the job's own objects go (zips and sidecars)."""

    bucket: str
    #: ``tenants/{tenant}/downloads/`` — the zips, kept ``zip_retention_days``.
    zip_prefix: str = "tenants/{tenant_id}/downloads/"
    #: ``work/{tenant}/{job}/`` — scratch (sidecars), deleted when the job finishes.
    work_prefix: str = "work/{tenant_id}/{job_id}/"

    def zip_key(self, tenant_id: str, job_id: str, name: str) -> str:
        return f"{self.zip_prefix.format(tenant_id=tenant_id)}{job_id}/{name}"

    def work_key(self, tenant_id: str, job_id: str, name: str) -> str:
        return f"{self.work_prefix.format(tenant_id=tenant_id, job_id=job_id)}{name}"


#: Storage classes whose listing entry is as good as a HEAD: none of them can be in an
#: archive tier, so there is no Restore / ArchiveStatus header to read. Archive and
#: Intelligent-Tiering objects are still HEADed.
_LISTING_IS_ENOUGH = frozenset(
    {"STANDARD", "STANDARD_IA", "ONEZONE_IA", "REDUCED_REDUNDANCY", "GLACIER_IR", "EXPRESS_ONEZONE"}
)


def _guess_type(name: str) -> str:
    guessed, _ = mimetypes.guess_type(name)
    return guessed or "application/octet-stream"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat().replace("+00:00", "Z")


def _http_date_to_iso(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value)


def apply_head(file: DownloadFile, head: dict) -> TierInfo:
    """Overwrite stored facts with what S3 says now; return the tier.

    A clip still to be rendered keeps its estimated size and its output content type:
    the HEAD describes the SOURCE it will be cut from (its tier is what matters).
    """
    unrendered = bool(file.render) and file.render_state != RenderState.DONE.value
    if unrendered:
        file.source_size = int(head.get("size") or 0)
    else:
        file.size = int(head.get("size", file.size) or 0)
    file.etag = str(head.get("etag") or "")
    file.last_modified = _http_date_to_iso(head.get("last_modified"))
    head_type = head.get("content_type") or ""
    if (
        not unrendered
        and head_type
        and head_type != "binary/octet-stream"
        and head_type != "application/octet-stream"
    ):
        file.content_type = head_type
    if file.crc32 is not None and file.crc32_etag != file.etag:
        file.crc32 = None  # the cached CRC describes older bytes
    info = classify_head(
        head.get("storage_class"),
        restore_header=head.get("restore"),
        archive_status=head.get("archive_status"),
    )
    file.storage_class = info.storage_class
    file.tier = info.tier.value
    file.family = info.family
    file.restore_expiry = info.restore_expiry
    if info.tier is Tier.ARCHIVED:
        file.restore_state = FileRestoreState.REQUIRED.value
    elif info.tier is Tier.RESTORING:
        file.restore_state = FileRestoreState.REQUESTED.value
    elif info.tier is Tier.RESTORED:
        file.restore_state = FileRestoreState.RESTORED.value
    else:
        file.restore_state = FileRestoreState.NONE.value
    return info


def restore_options(files: list[DownloadFile]) -> dict:
    """The choices the restore dialog shows: tiers valid for EVERY archived file, and waits."""
    archived = [f for f in files if f.restore_state == FileRestoreState.REQUIRED.value]
    if not archived:
        return {"required": False}
    families = sorted({f.family for f in archived if f.family})
    tiers: list[dict] = []
    for tier in RetrievalTier:
        waits = [TierInfo(Tier.ARCHIVED, "", family=fam).wait_minutes(tier) for fam in families]
        if any(w is None for w in waits):
            continue
        tiers.append(
            {
                "tier": tier.value,
                "min_minutes": min(w[0] for w in waits if w),
                "max_minutes": max(w[1] for w in waits if w),
            }
        )
    return {
        "required": True,
        "file_count": len(archived),
        "total_bytes": sum(f.source_size or f.size for f in archived),
        "families": families,
        "tiers": tiers,
    }


def public_job(job: dict, *, now: float | None = None) -> dict:
    """The job as the API returns it (never a URL; never storage keys)."""
    now = time.time() if now is None else now
    state = job.get("state")
    expires_at = job.get("expires_at")
    # Enforced at read time, not left to the table TTL: DynamoDB deletes expired items
    # in the background, possibly days late, while S3 removes the zip on its own schedule.
    expirable = {JobState.READY.value, *(s.value for s in ACTIVE_STATES)}
    if state in expirable and expires_at and int(expires_at) <= now:
        state = JobState.EXPIRED.value
    hidden = {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "selection_hash"}
    view = {k: v for k, v in job.items() if k not in hidden and not k.startswith("claim_")}
    view["state"] = state
    view["is_active"] = state in {s.value for s in ACTIVE_STATES}
    for field_name in ("created_at", "updated_at", "ready_at"):
        if isinstance(view.get(field_name), (int, float)):
            view[field_name] = _iso(view[field_name])
    if isinstance(expires_at, (int, float)):
        view["expires_at"] = _iso(expires_at)
    view["volumes"] = [
        {k: v for k, v in volume.items() if k not in ("key", "upload_id")}
        for volume in view.get("volumes") or []
    ]
    return view


def public_file(file: DownloadFile) -> dict:
    out = _public_file(file)
    if file.render:
        spec = file.render
        out["segment"] = {
            "extent": spec.get("extent"),
            "start_timecode": spec.get("start_timecode"),
            "end_timecode": spec.get("end_timecode"),
            "quality": spec.get("quality"),
            "media": spec.get("media"),
        }
        out["render_state"] = file.render_state
        out["size_estimated"] = file.size_estimated
    return out


def _public_file(file: DownloadFile) -> dict:
    return {
        "asset_id": file.asset_id,
        "archive_path": file.archive_path,
        "size": file.size,
        "content_type": file.content_type,
        "storage_class": file.storage_class,
        "tier": file.tier,
        "restore_state": file.restore_state,
        "restore_expiry": file.restore_expiry,
        "representation_id": file.representation_id,
        "component_id": file.component_id,
        "purpose": file.purpose,
    }


class DownloadService:
    """API-side download orchestration."""

    def __init__(
        self,
        *,
        assets_repo,
        jobs: JobsPort,
        storage: StoragePort,
        queue: QueuePort,
        target: DownloadTarget,
        limits: DownloadLimits,
        clock: Callable[[], float] = time.time,
        new_id: Callable[[], str] = lambda: uuid.uuid4().hex,
        publish: Callable[[Any], None] | None = None,
    ) -> None:
        self._repo = assets_repo
        self._jobs = jobs
        self._storage = storage
        self._queue = queue
        self._target = target
        self._limits = limits
        self._clock = clock
        self._new_id = new_id
        # Domain-event publisher, used for the one job the API itself completes (a
        # single hot file asked for as a job): every other job's readiness is the
        # worker's to announce. ``None`` publishes nothing (tests, local).
        self._publish = publish

    # ------------------------------------------------------------------
    # Selection
    # ------------------------------------------------------------------

    def _resolve_all(
        self, ctx, items: list[SelectionItem]
    ) -> tuple[list[ResolvedItem], list[Rejection]]:
        def one(item: SelectionItem) -> ResolvedItem | Rejection:
            try:
                return resolve_item(self._repo, tenant_id=ctx.tenant_id, item=item, ctx=ctx)
            except Exception as exc:  # noqa: BLE001 — one bad asset must not sink the batch
                return Rejection(item, RejectCode.ERROR, f"resolve failed: {type(exc).__name__}")

        with ThreadPoolExecutor(max_workers=min(_RESOLVE_WORKERS, max(1, len(items)))) as pool:
            results = list(pool.map(one, items))
        resolved = [r for r in results if isinstance(r, ResolvedItem)]
        rejected = [r for r in results if isinstance(r, Rejection)]
        return resolved, rejected

    def _expand_prefixes(
        self, resolved: list[ResolvedItem]
    ) -> tuple[list[Rejection], dict[tuple[str, str], dict]]:
        """Replace each prefix Location (URI ending in ``/``) with the objects under it.

        A ``frame_sequence`` component (a filmstrip, an image sequence) is registered as
        ONE Location naming a folder, not one per frame. HEADing that folder as if it
        were an object answers 403 or 404, so it has to be listed instead. The listed
        objects keep the component's folder in the archive and drop ``location_id``:
        they share one Location, so a cached CRC cannot be written back per file.
        """
        rejected: list[Rejection] = []
        listed: dict[tuple[str, str], dict] = {}
        listed_total = 0
        for item in list(resolved):
            expanded: list[DownloadFile] = []
            failure: Rejection | None = None
            for file in item.files:
                if not file.key.endswith("/"):
                    expanded.append(file)
                    continue
                # One past the cap across the WHOLE selection, so an oversized
                # selection stops listing and fails fast instead of listing (and then
                # HEADing) tens of thousands of objects into the API timeout.
                remaining = self._limits.max_job_files + 1 - listed_total
                try:
                    objects = self._storage.list_prefix(
                        file.bucket, file.key, limit=max(1, remaining)
                    )
                except AccessDeniedError:
                    failure = Rejection(
                        item.item, RejectCode.DENIED, "the platform cannot read this file's storage"
                    )
                    break
                except StorageError:
                    failure = Rejection(
                        item.item, RejectCode.ERROR, "the files could not be listed"
                    )
                    break
                listed_total += len(objects)
                if listed_total > self._limits.max_job_files:
                    raise DownloadLimitError(
                        f"a download may hold at most {self._limits.max_job_files} files; "
                        "this selection has more",
                        details={"max_files": self._limits.max_job_files},
                    )
                folder = file.archive_path.rpartition("/")[0]
                for obj in sorted(objects, key=lambda o: o["key"]):
                    if obj.get("etag"):
                        listed[(file.bucket, obj["key"])] = obj
                    relative = obj["key"][len(file.key) :]
                    leaf = "/".join(sanitize_segment(part) for part in relative.split("/") if part)
                    expanded.append(
                        replace(
                            file,
                            key=obj["key"],
                            size=int(obj.get("size") or 0),
                            archive_path=f"{folder}/{leaf}" if folder else leaf,
                            content_type=_guess_type(leaf),
                            location_id="",
                            crc32=None,
                            crc32_etag="",
                        )
                    )
            # A sequence folder usually also holds the representation's own index file
            # (``thumbnails.vtt`` beside the frames), which is already a component.
            seen: set[tuple[str, str]] = set()
            unique: list[DownloadFile] = []
            for f in expanded:
                if (f.bucket, f.key) not in seen:
                    seen.add((f.bucket, f.key))
                    unique.append(f)
            expanded = unique
            if failure is None and not expanded:
                failure = Rejection(
                    item.item, RejectCode.ABSENT, "the file is no longer in storage"
                )
            if failure is not None:
                resolved.remove(item)
                rejected.append(failure)
            else:
                item.files = expanded
        return rejected, listed

    def _head_all(
        self, resolved: list[ResolvedItem], listed: dict[tuple[str, str], dict] | None = None
    ) -> list[Rejection]:
        files = [f for r in resolved for f in r.files]

        listed = listed or {}

        def one(file: DownloadFile) -> StorageError | None:
            facts = listed.get((file.bucket, file.key))
            if (
                facts is not None
                and str(facts.get("storage_class") or "STANDARD").upper() in _LISTING_IS_ENOUGH
            ):
                # ListObjectsV2 already returned what a HEAD would for a class that
                # can never need a restore. A 1,895-frame filmstrip otherwise cost
                # 1,895 HEADs inside the API's 29-second budget (found on a test deployment).
                apply_head(
                    file,
                    {
                        "size": facts.get("size"),
                        "etag": facts.get("etag"),
                        "last_modified": facts.get("last_modified"),
                        "storage_class": facts.get("storage_class") or "STANDARD",
                        "content_type": "",
                        "restore": None,
                        "archive_status": None,
                    },
                )
                return None
            try:
                apply_head(
                    file,
                    self._storage.head(file.bucket, file.key, version_id=file.object_version_id),
                )
                return None
            except StorageError as exc:
                return exc

        with ThreadPoolExecutor(max_workers=min(_RESOLVE_WORKERS, max(1, len(files)))) as pool:
            errors = dict(zip((id(f) for f in files), pool.map(one, files), strict=True))

        rejected: list[Rejection] = []
        for item in list(resolved):
            failures = [errors[id(f)] for f in item.files if errors[id(f)] is not None]
            if not failures:
                continue
            resolved.remove(item)
            first = failures[0]
            if isinstance(first, AccessDeniedError):
                code, reason = RejectCode.DENIED, "the platform cannot read this file's storage"
            elif isinstance(first, ObjectMissingError):
                code, reason = RejectCode.ABSENT, "the file is no longer in storage"
            else:
                code, reason = RejectCode.ERROR, "the file could not be inspected"
            rejected.append(Rejection(item.item, code, reason))
        return rejected

    def _check_limits(self, files: list[DownloadFile]) -> None:
        clips = [f for f in files if f.render]
        if len(clips) > self._limits.max_job_segments:
            raise DownloadLimitError(
                f"a download may hold at most {self._limits.max_job_segments} segments; "
                f"this one has {len(clips)}",
                details={
                    "max_segments": self._limits.max_job_segments,
                    "segment_count": len(clips),
                },
            )
        seconds = sum((render_seconds(f.render) for f in clips), start=0)
        if seconds > self._limits.max_render_seconds:
            raise DownloadLimitError(
                "the segments add up to more media than this deployment renders in one download",
                details={
                    "max_render_seconds": self._limits.max_render_seconds,
                    "render_seconds": int(seconds),
                },
            )
        if len(files) > self._limits.max_job_files:
            raise DownloadLimitError(
                f"a download may hold at most {self._limits.max_job_files} files; "
                f"this one has {len(files)}",
                details={"max_files": self._limits.max_job_files, "file_count": len(files)},
            )
        total = sum(f.size for f in files)
        if self._limits.max_job_bytes and total > self._limits.max_job_bytes:
            raise DownloadLimitError(
                "the selection is larger than this deployment allows in one download",
                details={"max_bytes": self._limits.max_job_bytes, "total_bytes": total},
            )

    # ------------------------------------------------------------------
    # Requests
    # ------------------------------------------------------------------

    def start(
        self,
        ctx,
        items: list[SelectionItem],
        *,
        include_metadata: bool = False,
        archive_name: str | None = None,
        restore_tier: str | None = None,
        always_job: bool = False,
    ) -> dict:
        """Answer a download request with URLs (``direct``) or a job (``job``).

        ``always_job`` turns the one-hot-file shortcut into a job too: a caller that is
        not a browser (a pipeline step acting for the user) has nowhere to put a URL
        minted now, so it needs a job row the user finds in Activity and mints from
        when they click. The row is created already ``ready`` — there is nothing to
        zip — and expires with the zip retention like any other.
        """
        if not items:
            raise DownloadError("select at least one asset to download")
        if len(items) > self._limits.max_job_files:
            raise DownloadLimitError(
                f"a download may hold at most {self._limits.max_job_files} assets",
                details={"max_files": self._limits.max_job_files, "item_count": len(items)},
            )

        resolved, rejected = self._resolve_all(ctx, items)
        expansion_rejected, listed = self._expand_prefixes(resolved)
        rejected += expansion_rejected
        rejected += self._head_all(resolved, listed)
        files = [f for r in resolved for f in r.files]
        if not files:
            raise NothingToDownloadError(
                "none of the selected assets can be downloaded",
                details={"rejected": [r.as_dict() for r in rejected]},
            )
        self._check_limits(files)

        kind = JobKind.DIRECT if len(files) == 1 and not include_metadata else JobKind.ZIP

        allocator = NameAllocator()
        for index, file in enumerate(files):
            file.index = index
        allocate_paths(files, allocator)

        if (
            kind is JobKind.DIRECT
            and not files[0].render
            and files[0].tier in (Tier.HOT, Tier.INSTANT, Tier.RESTORED)
            and not always_job
        ):
            return {
                "mode": "direct",
                "files": [self._presign(files[0])],
                "rejected": [r.as_dict() for r in rejected],
            }

        sidecars: list[dict] = []
        if include_metadata:
            for item in resolved:
                if not item.files:
                    continue
                sidecars.append(
                    {
                        "asset_id": item.item.asset_id,
                        "representation_id": item.representation.get("representation_id", ""),
                        "path": allocator.allocate(sidecar_path_for(item.files[0].archive_path)),
                    }
                )

        if restore_tier and not ctx.has_permission(RESTORE_PERMISSION):
            raise DownloadForbiddenError(
                "restoring archived files needs the assets:restore permission"
            )
        tier = None
        if restore_tier:
            try:
                tier = parse_retrieval_tier(restore_tier, default=RetrievalTier.STANDARD)
            except ValueError as exc:
                raise DownloadError(str(exc)) from exc
            # The same rule confirm_restore applies: refuse a tier some archived file
            # cannot use (Deep Archive has no Expedited) rather than quietly downgrade it.
            offered = {t["tier"] for t in restore_options(files).get("tiers", [])}
            if offered and tier.value not in offered:
                raise DownloadError(
                    f"{tier.value} retrieval is not available for every archived file",
                    details={"offered": sorted(offered)},
                )

        archived = [f for f in files if f.restore_state == FileRestoreState.REQUIRED.value]
        if archived and tier is None:
            # Nothing is created until the user commits to a restore (and its cost). The
            # answer is the restore decision itself; confirming resends the same request
            # with ``restoreTier``. Creating a job here left one behind for every dialog
            # the user cancelled (found on a test deployment: four identical "Needs restore" jobs).
            return {
                "mode": "restore_required",
                "name": self._job_name(archive_name, resolved),
                "file_count": len(files),
                "archived_count": len(archived),
                "total_bytes": sum(f.size for f in files),
                "restore": restore_options(files),
                "rejected": [r.as_dict() for r in rejected],
            }

        return self._create_job(
            ctx,
            files=files,
            rejected=rejected,
            kind=kind,
            include_metadata=include_metadata,
            sidecars=sidecars,
            archive_name=archive_name,
            resolved=resolved,
            restore_tier=tier,
        )

    def _job_name(self, archive_name: str | None, resolved: list[ResolvedItem]) -> str:
        if archive_name:
            stem = sanitize_segment(archive_name)
            return stem[:-4] if stem.lower().endswith(".zip") else stem
        if len(resolved) == 1:
            title = resolved[0].core.get("title") or resolved[0].item.asset_id
            stem = sanitize_segment(str(title))
            return stem.rsplit(".", 1)[0] if "." in stem else stem
        stamp = datetime.fromtimestamp(self._clock(), tz=UTC).strftime("%Y-%m-%d %H%M")
        return f"Media Lake download {stamp} ({len(resolved)} assets)"

    def _create_job(
        self,
        ctx,
        *,
        files: list[DownloadFile],
        rejected: list[Rejection],
        kind: JobKind,
        include_metadata: bool,
        sidecars: list[dict],
        archive_name: str | None,
        resolved: list[ResolvedItem],
        restore_tier: RetrievalTier | None,
    ) -> dict:
        tenant_id, user_id = ctx.tenant_id, ctx.user_id
        selection = selection_hash(tenant_id, files, archive_name=archive_name)
        archived = [f for f in files if f.restore_state == FileRestoreState.REQUIRED.value]
        waiting = [f for f in files if f.restore_state == FileRestoreState.REQUESTED.value]

        def reused_answer(job: dict) -> dict:
            return {
                "mode": "job",
                "reused": True,
                "job": public_job(job, now=self._clock()),
                "rejected": [r.as_dict() for r in rejected],
            }

        # One live job per owner and selection. A repeat of the same request (a double
        # click, a retry, five tabs) gets the job already answering it: in progress, or
        # a ready zip that has not expired. The claim row is compare-and-set, so parallel
        # requests agree on one job (found on a test deployment: five identical requests made four).
        claim = f"{selection}#{kind.value}#{'meta' if include_metadata else 'plain'}"
        prior_id = self._jobs.get_selection_claim(tenant_id, user_id, claim)
        prior = self._jobs.get_job(tenant_id, prior_id) if prior_id else None
        if prior is not None and self._reusable(prior, include_metadata=include_metadata):
            return reused_answer(prior)
        legacy_ready_possible = kind is JobKind.ZIP and not (
            archived or waiting or include_metadata
        )
        if prior_id is None and legacy_ready_possible:
            # Ready zips built before selection claims existed.
            ready = self._jobs.find_ready_by_hash(tenant_id, user_id, selection)
            if ready and self._reusable(ready, include_metadata=False):
                return reused_answer(ready)

        now = self._clock()
        job_id = self._new_id()
        clips = [f for f in files if f.render]
        if archived and restore_tier is None:  # pragma: no cover - start() answers these
            state = JobState.RESTORE_REQUIRED
        elif archived or waiting:
            state = JobState.RESTORING
        elif clips:
            state = JobState.RENDERING
        elif kind is JobKind.DIRECT:
            # One hot file, asked for as a job (``always_job``): nothing to restore,
            # render or zip, so it is ready the moment it exists. Minting happens when
            # the user clicks, exactly as for a zip.
            state = JobState.READY
        else:
            state = JobState.QUEUED

        # A job that never becomes ready must still disappear: the restore window plus
        # the zip retention bounds how long any job can usefully live.
        horizon = now + (self._limits.restore_days + self._limits.zip_retention_days) * _DAY
        job = {
            "tenant_id": tenant_id,
            "job_id": job_id,
            "owner_user_id": user_id,
            "name": self._job_name(archive_name, resolved),
            "kind": kind.value,
            "state": state.value,
            "include_metadata": include_metadata,
            "file_count": len(files),
            "asset_count": len(resolved),
            "total_bytes": sum(f.size for f in files),
            "archived_count": len(archived),
            "restore_pending": len(archived) + len(waiting),
            "restore_tier": restore_tier.value if restore_tier else None,
            "restore": restore_options(files),
            "rejected": [r.as_dict() for r in rejected],
            "sidecars": sidecars,
            "selection_hash": selection,
            "render_total": len(clips),
            "render_done": 0,
            "render_failed": 0,
            "created_at": int(now),
            "updated_at": int(now),
            "expires_at": int(horizon),
        }
        if state is JobState.READY:
            job["ready_at"] = int(now)
            job["expires_at"] = int(now + self._limits.zip_retention_days * _DAY)
        self._jobs.put_job(job, [f.as_dict() for f in files])
        if state is JobState.READY:
            # The worker never sees this job, so its "ready" notification is ours to send.
            self._announce_ready(job)
        if not self._jobs.claim_selection(
            tenant_id, user_id, claim, job_id, expected=prior_id, expires_at=int(horizon)
        ):
            # A concurrent identical request claimed the selection between our read and
            # our write. Its job answers both; ours was never queued, so drop it.
            winner_id = self._jobs.get_selection_claim(tenant_id, user_id, claim)
            winner = self._jobs.get_job(tenant_id, winner_id) if winner_id else None
            if winner is not None and self._reusable(winner, include_metadata=include_metadata):
                self._jobs.delete_job(tenant_id, job_id)
                return reused_answer(winner)
            # The winner is already unusable (cancelled in the meantime): keep ours.
            self._jobs.claim_selection(
                tenant_id, user_id, claim, job_id, expected=winner_id, expires_at=int(horizon)
            )

        if state is JobState.RESTORING:
            self._enqueue_or_fail(tenant_id, job_id, "restore")
        elif state is JobState.RENDERING:
            self._enqueue_or_fail(tenant_id, job_id, "render")
        elif state is JobState.QUEUED:
            self._enqueue_or_fail(tenant_id, job_id, "plan")

        return {
            "mode": "job",
            "reused": False,
            "job": public_job(job, now=now),
            "files": [public_file(f) for f in files],
            "rejected": [r.as_dict() for r in rejected],
        }

    def _announce_ready(self, job: dict) -> None:
        """Publish ``DownloadReady`` for a job created already ready (best-effort)."""
        if self._publish is None:
            return
        from domain.events import DownloadReady

        try:
            self._publish(
                DownloadReady(
                    tenant_id=job["tenant_id"],
                    job_id=job["job_id"],
                    owner_user_id=job.get("owner_user_id", ""),
                    name=job.get("name", ""),
                    kind=job.get("kind", ""),
                    file_count=int(job.get("file_count") or 0),
                    total_bytes=int(job.get("total_bytes") or 0),
                    volume_count=0,
                    expires_at=_iso(int(job.get("expires_at") or 0)),
                )
            )
        except Exception:  # noqa: BLE001 — a lost notification must not fail the request
            logger.warning("DownloadReady publish failed", extra={"job_id": job["job_id"]})

    def _reusable(self, job: dict, *, include_metadata: bool) -> bool:
        """Can this job answer a repeat of its request?

        In progress: yes. Ready: yes unless it carries metadata sidecars, which describe
        the metadata at build time and so are rebuilt. ``restore_required`` (jobs made
        before restores were confirmed up front), failed, cancelled, expired: no.
        """
        state = public_job(job, now=self._clock())["state"]
        if state in {
            JobState.RESTORING.value,
            JobState.RENDERING.value,
            JobState.QUEUED.value,
            JobState.HASHING.value,
            JobState.ASSEMBLING.value,
        }:
            return True
        return state == JobState.READY.value and not include_metadata

    # ------------------------------------------------------------------
    # Job operations
    # ------------------------------------------------------------------

    def _owned(self, ctx, job_id: str) -> dict:
        job = self._jobs.get_job(ctx.tenant_id, job_id)
        if job is None or job.get("owner_user_id") != ctx.user_id:
            # Another user's job is reported as absent, not forbidden: its existence is
            # not the caller's to learn.
            raise DownloadNotFoundError(f"download {job_id} not found")
        return job

    def get(self, ctx, job_id: str, *, include_files: bool = False) -> dict:
        job = self._owned(ctx, job_id)
        view = public_job(job, now=self._clock())
        if include_files:
            files = [
                DownloadFile.from_dict(f) for f in self._jobs.list_files(ctx.tenant_id, job_id)
            ]
            view["files"] = [public_file(f) for f in files if not f.is_sidecar]
        return view

    def _enqueue_or_fail(self, tenant_id: str, job_id: str, step: str) -> None:
        """Start a job's first step, or fail the job visibly if it cannot be queued.

        A persisted job whose first message never reached the queue would wait forever:
        a RESTORING job is not on the stall index (restores legitimately take days).
        """
        try:
            self._queue.send_many([{"type": step, "tenant_id": tenant_id, "job_id": job_id}])
        except Exception as exc:
            logger.exception("could not enqueue a download step", extra={"job_id": job_id})
            self._jobs.update_job(
                tenant_id,
                job_id,
                {
                    "state": JobState.FAILED.value,
                    "error_code": "DOWNLOAD_ENQUEUE_FAILED",
                    "error_message": "the download could not be started; try again",
                    "updated_at": int(self._clock()),
                },
            )
            raise DownloadUnavailableError("the download could not be started; try again") from exc

    def list(self, ctx, *, limit: int = 20, cursor: str | None = None) -> dict:
        try:
            items, next_cursor = self._jobs.list_by_owner(
                ctx.tenant_id, ctx.user_id, limit=max(1, min(limit, 100)), cursor=cursor
            )
        except ValueError as exc:
            raise DownloadError("the cursor is not valid for this list") from exc
        now = self._clock()
        return {"items": [public_job(j, now=now) for j in items], "next_cursor": next_cursor}

    def confirm_restore(self, ctx, job_id: str, *, tier: str | None) -> dict:
        if not ctx.has_permission(RESTORE_PERMISSION):
            raise DownloadForbiddenError(
                "restoring archived files needs the assets:restore permission"
            )
        job = self._owned(ctx, job_id)
        if public_job(job, now=self._clock())["state"] != JobState.RESTORE_REQUIRED.value:
            raise DownloadConflictError("this download is not waiting for a restore decision")
        try:
            chosen = parse_retrieval_tier(
                tier,
                default=parse_retrieval_tier(
                    self._limits.restore_default_tier, default=RetrievalTier.STANDARD
                ),
            )
        except ValueError as exc:
            raise DownloadError(str(exc)) from exc
        offered = {t["tier"] for t in (job.get("restore") or {}).get("tiers", [])}
        if offered and chosen.value not in offered:
            raise DownloadError(
                f"{chosen.value} retrieval is not available for every archived file",
                details={"offered": sorted(offered)},
            )
        updated = self._jobs.update_job(
            ctx.tenant_id,
            job_id,
            {
                "state": JobState.RESTORING.value,
                "restore_tier": chosen.value,
                "updated_at": int(self._clock()),
            },
            expect_states={JobState.RESTORE_REQUIRED.value},
        )
        if updated is None:
            raise DownloadConflictError("this download changed state; reload and try again")
        self._enqueue_or_fail(ctx.tenant_id, job_id, "restore")
        return public_job(updated, now=self._clock())

    def mint_urls(self, ctx, job_id: str) -> dict:
        """Fresh presigned URLs for a ready job — minted now, never stored."""
        job = self._owned(ctx, job_id)
        view = public_job(job, now=self._clock())
        if view["state"] == JobState.EXPIRED.value:
            raise DownloadConflictError("this download has expired; start it again")
        if view["state"] != JobState.READY.value:
            raise DownloadConflictError("this download is not ready yet")

        if job.get("kind") == JobKind.ZIP.value:
            urls = []
            for volume in job.get("volumes") or []:
                url, expires = self._storage.presign_get(
                    self._target.bucket,
                    volume["key"],
                    filename=volume["name"],
                    content_type="application/zip",
                    ttl_seconds=self._limits.presign_ttl_seconds,
                )
                urls.append(
                    {
                        "url": url,
                        "filename": volume["name"],
                        "size": volume.get("size"),
                        "content_type": "application/zip",
                        "expires_at": _iso(expires),
                    }
                )
            return {"job_id": job_id, "files": urls}

        files = [
            DownloadFile.from_dict(f)
            for f in self._jobs.list_files(ctx.tenant_id, job_id)
            if not f.get("is_sidecar")
        ]
        out = []
        for file in files:
            try:
                info = apply_head(
                    file,
                    self._storage.head(file.bucket, file.key, version_id=file.object_version_id),
                )
            except StorageError as exc:
                raise DownloadConflictError(
                    "a file in this download is no longer readable", details={"code": exc.code}
                ) from exc
            if not info.readable:
                raise DownloadConflictError(
                    "the restored copy has expired; start the download again to restore it",
                    details={"code": "RESTORE_EXPIRED"},
                )
            out.append(self._presign(file))
        return {"job_id": job_id, "files": out}

    def cancel(self, ctx, job_id: str) -> dict:
        """Cancel an active job, or remove a finished one (and its zip)."""
        job = self._owned(ctx, job_id)
        if job.get("state") in {s.value for s in ACTIVE_STATES}:
            updated = self._jobs.update_job(
                ctx.tenant_id,
                job_id,
                {"state": JobState.CANCELLED.value, "updated_at": int(self._clock())},
                expect_states={s.value for s in ACTIVE_STATES},
            )
            if updated is None:
                # It finished (or failed) between the read and the cancel: nothing was
                # cancelled, so no cleanup is sent and the caller sees the conflict.
                raise DownloadConflictError("this download changed state; reload and try again")
            self._queue.send_many(
                [{"type": "cleanup", "tenant_id": ctx.tenant_id, "job_id": job_id}]
            )
            return {"removed": False, "job": public_job(updated, now=self._clock())}
        removable = [v["key"] for v in job.get("volumes") or []]
        if job.get("render_total"):
            # A one-clip download's rendered file lives beside the zips, not in scratch.
            removable += [
                f["key"]
                for f in self._jobs.list_files(ctx.tenant_id, job_id)
                if f.get("render") and f.get("bucket") == self._target.bucket
            ]
        for key in removable:
            try:
                self._storage.delete_object(self._target.bucket, key)
            except StorageError:
                # The downloads prefix's expiry rule removes it regardless.
                logger.warning(
                    "could not delete a removed download's zip",
                    exc_info=True,
                    extra={"job_id": job_id},
                )
        self._jobs.delete_job(ctx.tenant_id, job_id)
        return {"removed": True, "job": None}

    # ------------------------------------------------------------------

    def _presign(self, file: DownloadFile) -> dict:
        name = file.archive_path.rsplit("/", 1)[-1]
        url, expires = self._storage.presign_get(
            file.bucket,
            file.key,
            filename=name,
            content_type=file.content_type or "application/octet-stream",
            ttl_seconds=self._limits.presign_ttl_seconds,
            version_id=file.object_version_id,
        )
        return {
            "url": url,
            "filename": name,
            "size": file.size,
            "content_type": file.content_type,
            "expires_at": _iso(expires),
            "asset_id": file.asset_id,
        }


__all__ = [
    "DownloadError",
    "DownloadService",
    "DownloadTarget",
    "apply_head",
    "public_job",
    "restore_options",
]
