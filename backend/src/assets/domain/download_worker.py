"""Download workers: restore coordination and parallel zip assembly — pure (ports injected).

One SQS queue carries every step, discriminated by ``type``:

``restore``  ask each archived file's connector Worker to retrieve it (in parallel),
             mark them as waiting, and tell the user how long it will take.
``plan``     write sidecars, then either do the whole zip in this invocation (fast
             tier) or fan the CRC pass out (scale tier).
``crc``      CRC-32 of a batch of 256 MiB byte ranges; the last finisher starts ``assemble``.
``assemble`` combine range CRCs, cut the archive into volumes and multipart parts, write
             ``plan.json``, start one multipart upload per volume, fan the parts out.
``parts``    write a batch of parts (``UploadPartCopy`` or ``UploadPart``); the last
             finisher completes the uploads and marks the job ready.
``cleanup``  abort uploads and delete scratch for a cancelled or failed job.
``render``   submit one MediaConvert job per segment clip (idempotent per file).
``cut``      (cut queue) make one still, crop or page range with the cutter, then settle it
             like a finished clip.
``render_done`` a clip's MediaConvert job finished (EventBridge, or the sweep's recheck):
             swap the file to the clip, count it once; the last one moves the job on.

Fan-in is a DynamoDB counter incremented in the SAME transaction that records the
range or part result, conditional on the result row not existing. A redelivered
message therefore never double-counts, and the finisher that observes
``done == total`` is the one that moves the job on (behind a claim, so a duplicate
finisher cannot complete twice).

The restore sweep (scheduled) HEADs every waiting object whose next check is due and
advances jobs whose last file came back. It also fails jobs that stopped making
progress — a message that exhausted its retries lands in the DLQ and would otherwise
leave the job spinning forever.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from aws_lambda_powertools import Logger
from domain.download_jobs import (
    DownloadFile,
    DownloadLimits,
    FileRestoreState,
    JobKind,
    JobState,
    build_sidecar,
    retrieval_request_id,
    sidecar_bytes,
)
from domain.download_ports import (
    CutError,
    CutterPort,
    JobsPort,
    QueuePort,
    RenderError,
    RenderPort,
    RenderRejectedError,
    RenderStatus,
    RetrievalPort,
    RetrievalRefused,
    StorageError,
    StoragePort,
    UploadGoneError,
)
from domain.download_render import (
    RenderMedia,
    RenderQuality,
    RenderState,
    build_job_settings,
    output_extension,
    spec_kind,
    uses_mediaconvert,
)
from domain.download_service import DownloadTarget, apply_head
from domain.events import DownloadFailed, DownloadReady, DownloadRestoreStarted
from domain.metadata_service import resolve_metadata_read
from domain.storage_service import recompute_effective_storage
from domain.storage_tier import RECHECK_SECONDS, RetrievalTier, Tier, TierInfo
from domain.zip_layout import (
    Literal,
    Part,
    PartPolicy,
    SourceRange,
    ZipEntry,
    build_layout,
    combine_range_crcs,
    crc32_of,
    plan_parts,
    split_into_volumes,
)

logger = Logger(child=True)

CRC_RANGE_BYTES = 256 * 1024 * 1024
#: A CRC message carries up to this many bytes of ranges (4 full ranges)...
CRC_MESSAGE_BYTES = 4 * CRC_RANGE_BYTES
#: ...and at most this many ranges, so a job of many small files is a few dozen
#: messages instead of one message per four files.
CRC_RANGES_PER_MESSAGE = 64
PARTS_PER_MESSAGE = 16
IN_PROCESS_WORKERS = 16
#: A processing job whose heartbeat is older than this is failed by the sweep.
STALE_AFTER_SECONDS = 45 * 60
#: How long the connector Worker has to start a retrieval before the sweep, finding none
#: in progress, fails the job (its queue normally answers within seconds).
RETRIEVAL_START_GRACE_SECONDS = 15 * 60
#: A rendering job with no news for this long has its renders checked directly (a lost
#: completion event must not leave it waiting).
RENDER_RECHECK_SECONDS = 15 * 60
#: ...and is failed when its renders have run this long.
RENDER_TIMEOUT_SECONDS = 6 * 3600
_DAY = 86_400

_PROCESSING = {JobState.QUEUED.value, JobState.HASHING.value, JobState.ASSEMBLING.value}


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat().replace("+00:00", "Z")


def _mtime(file: DownloadFile, fallback: float) -> tuple[int, int, int, int, int, int]:
    raw = file.last_modified
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None
    except ValueError:
        when = None
    when = when or datetime.fromtimestamp(fallback, tz=UTC)
    return (when.year, when.month, when.day, when.hour, when.minute, when.second)


@dataclass
class WorkerDeps:
    jobs: JobsPort
    storage: StoragePort
    queue: QueuePort
    target: DownloadTarget
    limits: DownloadLimits
    assets_repo: object
    publish: Callable[[object], object]
    clock: Callable[[], float] = time.time
    part_policy: PartPolicy = PartPolicy()
    #: MediaConvert, for segment clips. ``None`` where nothing renders (tests, API).
    render: RenderPort | None = None
    #: The cut queue (stills, crops, pages) and, in the cutter Lambda, the cutter.
    cut_queue: QueuePort | None = None
    cutter: CutterPort | None = None
    #: The connector Worker, which retrieves offline files (``restore_archived``). ``None``
    #: where nothing retrieves (the API, the cutter).
    retrieval: RetrievalPort | None = None


class JobGone(Exception):
    """The job was cancelled, failed or deleted while a step was in flight."""


def _retrieval_never_started(file: DownloadFile, info: TierInfo | None, now: float) -> bool:
    """True when S3 shows no retrieval for a file this job asked for long enough ago.

    A file asked for before retrievals went through the connector carries no request
    time; it keeps waiting as it always did.
    """
    if info is None or info.tier is not Tier.ARCHIVED or not file.restore_requested_at:
        return False
    return now - int(file.restore_requested_at) > RETRIEVAL_START_GRACE_SECONDS


def _renders_outstanding(job: dict) -> bool:
    total = int(job.get("render_total") or 0)
    settled = int(job.get("render_done") or 0) + int(job.get("render_failed") or 0)
    return total > settled


def _batch_ranges(ranges: list[dict]) -> list[list[dict]]:
    """Pack CRC ranges into messages by bytes (CRC_MESSAGE_BYTES) and count."""
    batches: list[list[dict]] = []
    current: list[dict] = []
    size = 0
    for r in ranges:
        length = int(r["end"]) - int(r["start"])
        if current and (
            size + length > CRC_MESSAGE_BYTES or len(current) >= CRC_RANGES_PER_MESSAGE
        ):
            batches.append(current)
            current, size = [], 0
        current.append(r)
        size += length
    if current:
        batches.append(current)
    return batches


class DownloadWorker:
    def __init__(self, deps: WorkerDeps) -> None:
        self.d = deps
        self._plan_cache: dict[str, dict] = {}

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    def handle(self, message: dict) -> None:
        kind = message.get("type")
        tenant_id = message["tenant_id"]
        job_id = message["job_id"]
        handlers = {
            "restore": self.restore,
            "plan": self.plan,
            "crc": self.crc,
            "assemble": self.assemble,
            "parts": self.parts,
            "cleanup": self.cleanup,
            "render": self.render,
            "render_done": self.render_done,
            "cut": self.cut,
            "retrieval_failed": self.retrieval_failed,
        }
        if kind not in handlers:
            raise ValueError(f"unknown download message type {kind!r}")
        try:
            handlers[kind](tenant_id, job_id, message)
        except JobGone:
            return
        except StorageError as exc:
            if not exc.permanent:
                raise
            self.fail(tenant_id, job_id, code=exc.code, message=str(exc) or exc.code)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _job(self, tenant_id: str, job_id: str, *, states: set[str] | None = None) -> dict:
        job = self.d.jobs.get_job(tenant_id, job_id)
        if job is None or (states is not None and job.get("state") not in states):
            raise JobGone(job_id)
        return job

    def _files(self, tenant_id: str, job_id: str) -> list[DownloadFile]:
        rows = self.d.jobs.list_files(tenant_id, job_id)
        return sorted((DownloadFile.from_dict(r) for r in rows), key=lambda f: f.index)

    def _now(self) -> float:
        return self.d.clock()

    @contextmanager
    def _claimed(self, tenant_id: str, job_id: str, flag: str) -> Iterator[bool]:
        """Run a fan-in step at most once, but RETRYABLY.

        The claim makes a duplicate finisher a no-op. It is released when the body
        raises, so a transient failure (a throttled SQS send, a 5xx from S3) is retried
        by the message's redelivery instead of leaving the job waiting for a step that
        a held claim now forbids anyone to run.
        """
        won = self.d.jobs.claim(tenant_id, job_id, flag)
        try:
            yield won
        except BaseException:
            if won:
                self.d.jobs.release(tenant_id, job_id, flag)
            raise

    def _transition(
        self, tenant_id: str, job_id: str, state: JobState, expect: set[str], **fields
    ) -> dict:
        updated = self.d.jobs.update_job(
            tenant_id,
            job_id,
            {"state": state.value, "updated_at": int(self._now()), **fields},
            expect_states=expect,
        )
        if updated is None:
            raise JobGone(job_id)
        return updated

    def _set_location_status(self, tenant_id: str, file: DownloadFile, updates: dict) -> None:
        """Shared restore state (DEC-11): the asset shows Restoring/Restored to everyone."""
        if file.is_sidecar or not file.location_id:
            return
        try:
            self.d.assets_repo.update_location(
                tenant_id,
                file.asset_id,
                file.representation_id,
                file.component_id,
                file.location_id,
                updates,
            )
            recompute_effective_storage(
                self.d.assets_repo, tenant_id=tenant_id, asset_id=file.asset_id
            )
        except Exception:  # noqa: BLE001 — the download proceeds; the badge is advisory
            logger.warning(
                "could not record restore state on the asset",
                exc_info=True,
                extra={"asset_id": file.asset_id, "location_id": file.location_id},
            )

    # ------------------------------------------------------------------
    # Restore
    # ------------------------------------------------------------------

    def restore(self, tenant_id: str, job_id: str, _message: dict) -> None:
        """Ask each offline file's connector to retrieve it (through the connector
        Worker's ``restore_archived``, never this service's own ``RestoreObject``).

        The command is asynchronous: the sweep finds completion with ``HeadObject``, and
        fails the job when S3 never started a retrieval (``DOWNLOAD_RETRIEVAL_NOT_STARTED``).
        A refusal fails the job now; any other error raises so the step is retried, and
        files already asked for are not asked again.
        """
        job = self._job(tenant_id, job_id, states={JobState.RESTORING.value})
        tier = RetrievalTier(job.get("restore_tier") or self.d.limits.restore_default_tier)
        files = self._files(tenant_id, job_id)
        now = self._now()
        if self.d.retrieval is None:
            raise RuntimeError("the download worker has no retrieval port configured")
        retrieval = self.d.retrieval

        def one(file: DownloadFile) -> tuple[DownloadFile, bool, RetrievalRefused | None]:
            if file.restore_state == FileRestoreState.REQUESTED.value:
                return file, False, None
            info = TierInfo(Tier.ARCHIVED, file.storage_class, family=file.family)
            # Deep Archive has no Expedited tier; fall back per file rather than fail.
            use = tier if info.wait_minutes(tier) else RetrievalTier.STANDARD
            try:
                retrieval.request(
                    tenant_id,
                    file,
                    days=self.d.limits.restore_days if info.restore_takes_days else None,
                    retrieval_tier=use.value,
                    request_id=retrieval_request_id(job_id, file.index),
                )
            except RetrievalRefused as refused:
                return file, False, refused
            return file, True, None

        pending = [
            f
            for f in files
            if f.restore_state
            in (FileRestoreState.REQUIRED.value, FileRestoreState.REQUESTED.value)
        ]
        with ThreadPoolExecutor(max_workers=min(IN_PROCESS_WORKERS, max(1, len(pending)))) as pool:
            results = list(pool.map(one, pending))

        refused = next(((f, r) for f, _, r in results if r is not None), None)
        if refused is not None:
            file, reason = refused
            self.fail(
                tenant_id,
                job_id,
                code=reason.code,
                message=f"{file.archive_path} cannot be retrieved: {reason.message}",
            )
            return

        waiting = 0
        recheck = RECHECK_SECONDS.get(tier, RECHECK_SECONDS[RetrievalTier.STANDARD])
        for file, asked, _ in results:
            waiting += 1
            updates: dict = {"restore_state": FileRestoreState.REQUESTED.value}
            if asked:
                updates["restore_requested_at"] = int(now)
            self.d.jobs.update_file(
                tenant_id, job_id, file.index, updates, wait_until=int(now + recheck)
            )

        job = (
            self.d.jobs.update_job(
                tenant_id, job_id, {"restore_pending": waiting, "updated_at": int(now)}
            )
            or job
        )
        if waiting == 0:
            self._after_restore(tenant_id, job)
            return

        waits = [
            TierInfo(Tier.ARCHIVED, f.storage_class, family=f.family).wait_minutes(tier)
            or TierInfo(Tier.ARCHIVED, f.storage_class, family=f.family).wait_minutes(
                RetrievalTier.STANDARD
            )
            for f, _, _ in results
        ]
        waits = [w for w in waits if w]
        # A redelivered restore message must not notify the user a second time.
        if not self.d.jobs.claim(tenant_id, job_id, "restore_notified"):
            return
        self.d.publish(
            DownloadRestoreStarted(
                tenant_id=tenant_id,
                job_id=job_id,
                owner_user_id=job.get("owner_user_id", ""),
                name=job.get("name", ""),
                file_count=int(job.get("file_count") or 0),
                restore_count=waiting,
                retrieval_tier=tier.value,
                eta_min_minutes=min((w[0] for w in waits), default=0),
                eta_max_minutes=max((w[1] for w in waits), default=0),
            )
        )

    def retrieval_failed(self, tenant_id: str, job_id: str, message: dict) -> None:
        """The connector Worker could not retrieve one of the job's files: fail the job now.

        The Worker reports S3's refusal (``StorageTierRequestFailed``) on the request id
        this job sent; the failure consumer routes it here. Only a file still waiting on
        that retrieval counts, so a late or repeated report never fails a job that has
        moved on. The sweep's ``DOWNLOAD_RETRIEVAL_NOT_STARTED`` stays as the backstop
        for a command that was lost before any Worker saw it.
        """
        job = self._job(tenant_id, job_id, states={JobState.RESTORING.value})
        index = int(message.get("index", -1))
        rows = self.d.jobs.get_files(tenant_id, job_id, [index]) if index >= 0 else []
        file = DownloadFile.from_dict(rows[0]) if rows else None
        if file is None or file.restore_state != FileRestoreState.REQUESTED.value:
            logger.info(
                "retrieval failure for a file no longer waiting; ignored",
                extra={"job_id": job_id, "index": index},
            )
            return
        error = str(message.get("error") or "UNKNOWN")
        detail = str(message.get("detail") or "").strip()
        self.fail(
            tenant_id,
            job["job_id"],
            code="DOWNLOAD_RETRIEVAL_FAILED",
            message=(
                f"{file.archive_path} could not be retrieved: S3 answered {error}"
                + (f" ({detail})" if detail else "")
            ),
        )

    def _after_restore(self, tenant_id: str, job: dict) -> None:
        job_id = job["job_id"]
        if _renders_outstanding(job):
            self._transition(tenant_id, job_id, JobState.RENDERING, {JobState.RESTORING.value})
            try:
                self.d.queue.send_many(
                    [{"type": "render", "tenant_id": tenant_id, "job_id": job_id}]
                )
            except Exception:
                self.d.jobs.update_job(
                    tenant_id,
                    job_id,
                    {"state": JobState.RESTORING.value, "updated_at": int(self._now())},
                    expect_states={JobState.RENDERING.value},
                )
                raise
            return
        if job.get("kind") == JobKind.DIRECT.value:
            self._mark_ready(tenant_id, job, volumes=[], expect={JobState.RESTORING.value})
            return
        self._transition(tenant_id, job_id, JobState.QUEUED, {JobState.RESTORING.value})
        try:
            self.d.queue.send_many([{"type": "plan", "tenant_id": tenant_id, "job_id": job_id}])
        except Exception:
            # Back to RESTORING so the caller's retry finds the job where it left it;
            # a QUEUED job with no plan message would only ever be failed as stalled.
            self.d.jobs.update_job(
                tenant_id,
                job_id,
                {"state": JobState.RESTORING.value, "updated_at": int(self._now())},
                expect_states={JobState.QUEUED.value},
            )
            raise

    # ------------------------------------------------------------------
    # Render (segment clips)
    # ------------------------------------------------------------------

    def _render_port(self) -> RenderPort:
        if self.d.render is None:
            raise RenderError("segment rendering is not configured for this worker")
        return self.d.render

    def _render_key(self, tenant_id: str, job: dict, file: DownloadFile) -> str:
        spec = file.render or {}
        ext = output_extension(
            RenderMedia(spec["media"]), RenderQuality(spec["quality"]), spec_kind(spec)
        )
        if job.get("kind") == JobKind.DIRECT.value:
            # Downloaded as it is: it must live as long as the job, beside the zips.
            return self.d.target.zip_key(tenant_id, job["job_id"], f"clip-{file.index}{ext}")
        # Zipped: scratch, deleted with the job's work prefix once the zip exists.
        return self.d.target.work_key(tenant_id, job["job_id"], f"render/{file.index}{ext}")

    def render(self, tenant_id: str, job_id: str, _message: dict) -> None:
        """Submit every clip not yet submitted. Re-entrant: a token per file makes a
        redelivered message (or a resend by the sweep) return the same MediaConvert job."""
        job = self._job(tenant_id, job_id, states={JobState.RENDERING.value})
        unsent = [
            f
            for f in self._files(tenant_id, job_id)
            if f.render and f.render_state in (RenderState.NONE.value, RenderState.PENDING.value)
        ]
        cuts = [f for f in unsent if not uses_mediaconvert(f.render or {})]
        pending = [f for f in unsent if uses_mediaconvert(f.render or {})]
        if cuts:
            self._send_cuts(tenant_id, job, cuts)
        if not pending:
            if not job.get("render_started_at"):
                now = int(self._now())
                self.d.jobs.update_job(
                    tenant_id,
                    job_id,
                    {"render_started_at": now, "updated_at": now},
                    expect_states={JobState.RENDERING.value},
                )
            return
        port = self._render_port()

        def one(file: DownloadFile) -> tuple[DownloadFile, str, str | None, str | None]:
            key = self._render_key(tenant_id, job, file)
            settings = build_job_settings(
                file.render or {}, output_bucket=self.d.target.bucket, output_key=key
            )
            try:
                mc_id = port.submit(
                    settings,
                    token=f"{job_id}-{file.index}",
                    user_metadata={
                        "tenant_id": tenant_id,
                        "download_job_id": job_id,
                        "file_index": str(file.index),
                    },
                )
            except RenderRejectedError as exc:
                return file, key, None, str(exc) or exc.code
            return file, key, mc_id, None

        with ThreadPoolExecutor(max_workers=min(IN_PROCESS_WORKERS, max(1, len(pending)))) as pool:
            results = list(pool.map(one, pending))

        now = int(self._now())
        if not job.get("render_started_at"):
            self.d.jobs.update_job(
                tenant_id,
                job_id,
                {"render_started_at": now, "updated_at": now},
                expect_states={JobState.RENDERING.value},
            )
        for file, key, mc_id, error in results:
            if mc_id:
                self.d.jobs.update_file(
                    tenant_id,
                    job_id,
                    file.index,
                    {
                        "render_state": RenderState.SUBMITTED.value,
                        "render_job_id": mc_id,
                        "render_output_key": key,
                    },
                )
            else:
                self.d.jobs.update_file(
                    tenant_id,
                    job_id,
                    file.index,
                    {"render_state": RenderState.FAILED.value, "render_error": error},
                )
                self._render_counted(tenant_id, job_id, file.index, ok=False)

    def _send_cuts(self, tenant_id: str, job: dict, files: list[DownloadFile]) -> None:
        if self.d.cut_queue is None:
            raise RenderError("segment cutting is not configured for this worker")
        job_id = job["job_id"]
        for file in files:
            # Recorded before the send: a resend by the sweep is harmless (the cut is
            # idempotent: it rewrites the same output key), a lost one is recovered.
            self.d.jobs.update_file(
                tenant_id,
                job_id,
                file.index,
                {
                    "render_state": RenderState.SUBMITTED.value,
                    "render_output_key": self._render_key(tenant_id, job, file),
                },
            )
        self.d.cut_queue.send_many(
            [
                {"type": "cut", "tenant_id": tenant_id, "job_id": job_id, "file_index": f.index}
                for f in files
            ]
        )

    def cut(self, tenant_id: str, job_id: str, message: dict) -> None:
        """Make one still, crop or page range, then settle it like a finished clip."""
        self._job(tenant_id, job_id, states={JobState.RENDERING.value})
        if self.d.cutter is None:
            raise RenderError("this worker cannot cut segments")
        index = int(message["file_index"])
        rows = self.d.jobs.get_files(tenant_id, job_id, [index])
        if not rows:
            return
        file = DownloadFile.from_dict(rows[0])
        if file.render_state in (RenderState.DONE.value, RenderState.FAILED.value):
            self._render_counted(
                tenant_id, job_id, index, ok=file.render_state == RenderState.DONE.value
            )
            return
        key = file.render_output_key
        try:
            self.d.cutter.cut(
                file.render or {},
                source_bucket=file.bucket,
                source_key=file.key,
                output_bucket=self.d.target.bucket,
                output_key=key,
                content_type=file.content_type,
            )
            head = self.d.storage.head(self.d.target.bucket, key)
        except CutError as exc:
            if not exc.permanent:
                raise
            self.d.jobs.update_file(
                tenant_id,
                job_id,
                index,
                {"render_state": RenderState.FAILED.value, "render_error": str(exc)[:500]},
            )
            self._render_counted(tenant_id, job_id, index, ok=False)
            return
        self._settle_rendered(tenant_id, job_id, index, key, head)

    def _settle_rendered(
        self, tenant_id: str, job_id: str, index: int, key: str, head: dict
    ) -> None:
        self.d.jobs.update_file(
            tenant_id,
            job_id,
            index,
            {
                "bucket": self.d.target.bucket,
                "key": key,
                "size": int(head.get("size") or 0),
                "etag": str(head.get("etag") or ""),
                "last_modified": _iso(self._now()),
                "storage_class": "STANDARD",
                "tier": Tier.HOT.value,
                "family": None,
                "restore_state": FileRestoreState.NONE.value,
                "restore_expiry": None,
                # The rendered file is not the source: no CRC is cached onto its Location.
                "location_id": "",
                "crc32": None,
                "crc32_etag": "",
                "size_estimated": False,
                "render_state": RenderState.DONE.value,
            },
        )
        self._render_counted(tenant_id, job_id, index, ok=True)

    def render_done(self, tenant_id: str, job_id: str, message: dict) -> None:
        """A clip's MediaConvert job reached a terminal state (or may have)."""
        self._job(tenant_id, job_id, states={JobState.RENDERING.value})
        index = int(message["file_index"])
        rows = self.d.jobs.get_files(tenant_id, job_id, [index])
        if not rows:
            return
        file = DownloadFile.from_dict(rows[0])
        if file.render_state in (RenderState.DONE.value, RenderState.FAILED.value):
            # Already settled: count again (a no-op if counted) so a delivery that died
            # between the swap and the count still moves the job on.
            self._render_counted(
                tenant_id, job_id, index, ok=file.render_state == RenderState.DONE.value
            )
            return
        mc_id = str(message.get("mc_job_id") or "")
        if not file.render_job_id or (mc_id and mc_id != file.render_job_id):
            return  # an event for a job this file no longer waits on
        try:
            status, error = self._render_port().status(file.render_job_id)
        except RenderRejectedError as exc:
            # MediaConvert no longer knows the job (or refuses to say): this clip will
            # never arrive. Settle it as failed rather than wait for the 6-hour timeout.
            status, error = RenderStatus.ERROR, str(exc) or exc.code
        if status not in RenderStatus.TERMINAL:
            return
        key = file.render_output_key
        if status == RenderStatus.COMPLETE:
            try:
                head = self.d.storage.head(self.d.target.bucket, key)
            except StorageError as exc:
                status, error = RenderStatus.ERROR, f"the rendered clip is missing ({exc.code})"
            else:
                self._settle_rendered(tenant_id, job_id, index, key, head)
                return
        reason = error or (
            "the render was cancelled" if status == RenderStatus.CANCELED else "the render failed"
        )
        self.d.jobs.update_file(
            tenant_id,
            job_id,
            index,
            {"render_state": RenderState.FAILED.value, "render_error": reason[:500]},
        )
        self._render_counted(tenant_id, job_id, index, ok=False)

    def _render_counted(self, tenant_id: str, job_id: str, index: int, *, ok: bool) -> None:
        done, failed = self.d.jobs.record_render(tenant_id, job_id, index, ok=ok)
        job = self.d.jobs.get_job(tenant_id, job_id) or {}
        total = int(job.get("render_total") or 0)
        if total and done + failed >= total:
            with self._claimed(tenant_id, job_id, "rendered") as won:
                if won:
                    self._after_render(tenant_id, job_id)

    def _after_render(self, tenant_id: str, job_id: str) -> None:
        """Every clip settled: drop the failed ones (with a reason) and zip or deliver."""
        job = self._job(tenant_id, job_id, states={JobState.RENDERING.value})
        files = self._files(tenant_id, job_id)
        failed = [f for f in files if f.render and f.render_state == RenderState.FAILED.value]
        kept = [f for f in files if f not in failed]
        reasons = {f.index: f.render_error for f in failed if f.render_error}
        if not kept:
            first = reasons.get(failed[0].index, "") if failed else ""
            self.fail(
                tenant_id,
                job_id,
                code="RENDER_FAILED",
                message=f"no segment could be rendered: {first}"
                if first
                else "no segment could be rendered",
            )
            return
        for file in failed:
            self.d.jobs.delete_file(tenant_id, job_id, file.index)
        rejected = list(job.get("rejected") or []) + [
            {
                "asset_id": f.asset_id,
                "code": "RENDER_FAILED",
                "reason": reasons.get(f.index) or "the segment could not be rendered",
                "extent": (f.render or {}).get("extent"),
            }
            for f in failed
        ]
        fields = {
            "file_count": len(kept),
            "total_bytes": sum(f.size for f in kept),
            "rejected": rejected,
        }
        if job.get("kind") == JobKind.DIRECT.value:
            updated = self.d.jobs.update_job(
                tenant_id, job_id, fields, expect_states={JobState.RENDERING.value}
            )
            if updated is None:
                raise JobGone(job_id)
            self._mark_ready(tenant_id, updated, volumes=[], expect={JobState.RENDERING.value})
            return
        self._transition(tenant_id, job_id, JobState.QUEUED, {JobState.RENDERING.value}, **fields)
        try:
            self.d.queue.send_many([{"type": "plan", "tenant_id": tenant_id, "job_id": job_id}])
        except Exception:
            self.d.jobs.update_job(
                tenant_id,
                job_id,
                {"state": JobState.RENDERING.value, "updated_at": int(self._now())},
                expect_states={JobState.QUEUED.value},
            )
            self.d.jobs.release(tenant_id, job_id, "rendered")
            raise

    def _recheck_renders(self, job: dict, now: float) -> str:
        """The sweep's look at a quiet RENDERING job: resend, settle, or time out."""
        tenant_id, job_id = job["tenant_id"], job["job_id"]
        started = int(job.get("render_started_at") or job.get("updated_at") or now)
        if now - started > RENDER_TIMEOUT_SECONDS:
            self.fail(
                tenant_id,
                job_id,
                code="RENDER_TIMEOUT",
                message="the segments took too long to render",
            )
            return "failed"
        files = [f for f in self._files(tenant_id, job_id) if f.render]
        if any(
            f.render_state in (RenderState.NONE.value, RenderState.PENDING.value) for f in files
        ):
            self.d.queue.send_many([{"type": "render", "tenant_id": tenant_id, "job_id": job_id}])
        lost_cuts = [
            f
            for f in files
            if not uses_mediaconvert(f.render or {})
            and f.render_state == RenderState.SUBMITTED.value
        ]
        if lost_cuts and self.d.cut_queue is not None:
            self.d.cut_queue.send_many(
                [
                    {"type": "cut", "tenant_id": tenant_id, "job_id": job_id, "file_index": f.index}
                    for f in lost_cuts
                ]
            )
        for file in files:
            if file.render_state == RenderState.SUBMITTED.value and not uses_mediaconvert(
                file.render or {}
            ):
                continue
            if file.render_state in (
                RenderState.SUBMITTED.value,
                RenderState.DONE.value,
                RenderState.FAILED.value,
            ):
                self.render_done(
                    tenant_id,
                    job_id,
                    {"file_index": file.index, "mc_job_id": file.render_job_id},
                )
        self.d.jobs.update_job(
            tenant_id,
            job_id,
            {"updated_at": int(now)},
            expect_states={JobState.RENDERING.value},
        )
        return "checked"

    def _cancel_renders(self, tenant_id: str, job_id: str) -> None:
        if self.d.render is None:
            return
        for file in self._files(tenant_id, job_id):
            if (
                file.render
                and uses_mediaconvert(file.render)
                and file.render_state == RenderState.SUBMITTED.value
            ):
                try:
                    self.d.render.cancel(file.render_job_id)
                except RenderError:
                    logger.warning(
                        "could not cancel a segment render",
                        exc_info=True,
                        extra={"job_id": job_id, "render_job_id": file.render_job_id},
                    )

    def sweep(self, *, limit: int = 500) -> dict:
        """Check due restore waits and fail stalled jobs. Run on a short schedule."""
        now = self._now()
        due = self.d.jobs.due_restore_waits(int(now), limit=limit)
        restored = 0

        def check(row: dict) -> tuple[dict, DownloadFile, TierInfo | None]:
            file = DownloadFile.from_dict(row)
            try:
                return (
                    row,
                    file,
                    apply_head(
                        file,
                        self.d.storage.head(
                            file.bucket, file.key, version_id=file.object_version_id
                        ),
                    ),
                )
            except StorageError:
                return row, file, None

        with ThreadPoolExecutor(max_workers=min(IN_PROCESS_WORKERS, max(1, len(due)))) as pool:
            results = list(pool.map(check, due))

        finished_jobs: set[tuple[str, str]] = set()
        for row, file, info in results:
            tenant_id, job_id = row["tenant_id"], row["job_id"]
            if info is not None and info.readable:
                self.d.jobs.update_file(
                    tenant_id,
                    job_id,
                    file.index,
                    {
                        "restore_state": FileRestoreState.RESTORED.value,
                        "restore_expiry": info.restore_expiry,
                        "tier": info.tier.value,
                    },
                    clear_wait=True,
                )
                self._set_location_status(
                    tenant_id,
                    file,
                    {"storage_status": "restore_completed", "restore_expiry": info.restore_expiry},
                )
                finished_jobs.add((tenant_id, job_id))
                restored += 1
            else:
                tier = RetrievalTier.STANDARD
                job = self.d.jobs.get_job(tenant_id, job_id)
                if job is None or job.get("state") != JobState.RESTORING.value:
                    self.d.jobs.update_file(tenant_id, job_id, file.index, {}, clear_wait=True)
                    continue
                if _retrieval_never_started(file, info, now):
                    # Backstop: the Worker's refusal is normally routed here as
                    # ``retrieval_failed``; a command lost before any Worker ran is not.
                    self.d.jobs.update_file(tenant_id, job_id, file.index, {}, clear_wait=True)
                    self.fail(
                        tenant_id,
                        job_id,
                        code="DOWNLOAD_RETRIEVAL_NOT_STARTED",
                        message=(
                            f"{file.archive_path} is still offline and S3 has no retrieval "
                            "in progress for it; the connector could not start one"
                        ),
                    )
                    continue
                if job.get("restore_tier"):
                    tier = RetrievalTier(job["restore_tier"])
                self.d.jobs.update_file(
                    tenant_id,
                    job_id,
                    file.index,
                    {},
                    wait_until=int(now + RECHECK_SECONDS.get(tier, 900)),
                )

        advanced = 0
        for tenant_id, job_id in finished_jobs:
            # Recount rather than decrement: two overlapping sweeps can both see the same
            # due row, and a double decrement would start the zip while a file is still
            # archived — which fails the whole job on the first read of that file.
            files = self._files(tenant_id, job_id)
            pending = sum(
                1
                for f in files
                if f.restore_state
                in (FileRestoreState.REQUIRED.value, FileRestoreState.REQUESTED.value)
            )
            job = self.d.jobs.update_job(
                tenant_id,
                job_id,
                {"restore_pending": pending, "updated_at": int(now)},
                expect_states={JobState.RESTORING.value},
            )
            if job is None or pending > 0:
                continue
            try:
                with self._claimed(tenant_id, job_id, "restore_done") as won:
                    if won:
                        self._after_restore(tenant_id, job)
                        advanced += 1
            except JobGone:
                logger.info("job left RESTORING before it could advance", extra={"job_id": job_id})
            except Exception:
                # Re-arm one file so the next sweep comes back to this job: every wait
                # was just cleared, and nothing else would revisit it.
                logger.warning(
                    "could not advance a restored job", exc_info=True, extra={"job_id": job_id}
                )
                if files:
                    self.d.jobs.update_file(
                        tenant_id, job_id, files[0].index, {}, wait_until=int(now + 60)
                    )

        rechecked = 0
        for job in self.d.jobs.rendering_jobs(int(now - RENDER_RECHECK_SECONDS), limit=50):
            try:
                self._recheck_renders(job, now)
                rechecked += 1
            except JobGone:
                continue
            except Exception:
                logger.warning(
                    "could not recheck a rendering job",
                    exc_info=True,
                    extra={"job_id": job.get("job_id")},
                )

        failed = 0
        for job in self.d.jobs.stale_jobs(int(now - STALE_AFTER_SECONDS), limit=100):
            self.fail(
                job["tenant_id"],
                job["job_id"],
                code="DOWNLOAD_STALLED",
                message="the download stopped making progress",
            )
            failed += 1
        return {
            "checked": len(due),
            "restored": restored,
            "advanced": advanced,
            "renders_rechecked": rechecked,
            "failed": failed,
        }

    # ------------------------------------------------------------------
    # Plan / CRC
    # ------------------------------------------------------------------

    def _write_sidecars(
        self, tenant_id: str, job: dict, files: list[DownloadFile]
    ) -> list[DownloadFile]:
        if not job.get("include_metadata"):
            return []
        existing = {f.archive_path for f in files if f.is_sidecar}
        written: list[DownloadFile] = []
        next_index = max((f.index for f in files), default=-1) + 1
        for spec in job.get("sidecars") or []:
            if spec["path"] in existing:
                continue
            asset_id = spec["asset_id"]
            asset_files = [f for f in files if f.asset_id == asset_id and not f.is_sidecar]
            core = self.d.assets_repo.find_meta_core(tenant_id, asset_id) or {"asset_id": asset_id}
            rep = (
                self.d.assets_repo.get_representation(
                    tenant_id, asset_id, spec["representation_id"]
                )
                if spec.get("representation_id")
                else None
            )
            document = build_sidecar(
                core=core,
                representation=rep,
                files=asset_files,
                metadata_read=resolve_metadata_read(
                    self.d.assets_repo, tenant_id=tenant_id, asset_id=asset_id
                ),
                exported_at=_iso(self._now()),
                exported_by=job.get("owner_user_id", ""),
            )
            body = sidecar_bytes(document)
            key = self.d.target.work_key(tenant_id, job["job_id"], f"sidecars/{next_index}.json")
            etag = self.d.storage.put_object(
                self.d.target.bucket, key, body, content_type="application/json"
            )
            sidecar = DownloadFile(
                index=next_index,
                asset_id=asset_id,
                archive_path=spec["path"],
                bucket=self.d.target.bucket,
                key=key,
                size=len(body),
                content_type="application/json",
                etag=etag,
                last_modified=_iso(self._now()),
                crc32=crc32_of(body),
                crc32_etag=etag,
                is_sidecar=True,
            )
            self.d.jobs.put_file(tenant_id, job["job_id"], sidecar.as_dict())
            written.append(sidecar)
            next_index += 1
        return written

    def _ranges(self, files: list[DownloadFile]) -> list[dict]:
        ranges: list[dict] = []
        for file in files:
            if file.crc32 is not None:
                continue
            if file.size == 0:
                continue
            start, number = 0, 0
            while start < file.size:
                end = min(file.size, start + CRC_RANGE_BYTES)
                ranges.append({"index": file.index, "range": number, "start": start, "end": end})
                start, number = end, number + 1
        return ranges

    def _crc_range(self, file: DownloadFile, start: int, end: int) -> int:
        return self.d.storage.crc32_range(
            file.bucket, file.key, start, end, etag=file.etag, version_id=file.object_version_id
        )

    def plan(self, tenant_id: str, job_id: str, _message: dict) -> None:
        """Write sidecars, then zip in-process (fast tier) or fan the CRC pass out.

        Re-entrant: a redelivered plan message finds the job in HASHING or ASSEMBLING
        (its first delivery got that far before failing) and carries on from there.
        Every step it repeats is idempotent — sidecars by path, CRC ranges and parts by
        their result rows.
        """
        job = self._job(
            tenant_id,
            job_id,
            states={JobState.QUEUED.value, JobState.HASHING.value, JobState.ASSEMBLING.value},
        )
        files = self._files(tenant_id, job_id)
        files += self._write_sidecars(tenant_id, job, files)
        total = sum(f.size for f in files)
        fast = (
            total <= self.d.limits.fast_tier_max_bytes
            and len(files) <= self.d.limits.fast_tier_max_files
        )
        state = job.get("state")
        if not fast and state != JobState.QUEUED.value:
            return  # the fan-out is already running; its own messages carry it on

        ranges = self._ranges(files)
        by_index = {f.index: f for f in files}
        if fast:
            if state == JobState.QUEUED.value:
                self._transition(tenant_id, job_id, JobState.HASHING, {JobState.QUEUED.value})
            if state != JobState.ASSEMBLING.value:
                done = {
                    (int(r["index"]), int(r["range"]))
                    for r in self.d.jobs.list_crcs(tenant_id, job_id)
                }
                todo = [r for r in ranges if (r["index"], r["range"]) not in done]

                def one(r: dict) -> tuple[dict, int]:
                    return r, self._crc_range(by_index[r["index"]], r["start"], r["end"])

                with ThreadPoolExecutor(max_workers=IN_PROCESS_WORKERS) as pool:
                    for r, crc in pool.map(one, todo):
                        self.d.jobs.record_crc(
                            tenant_id, job_id, r["index"], r["range"], crc, r["end"] - r["start"]
                        )
            self._assemble(tenant_id, job_id, in_process=True)
            return

        self._transition(
            tenant_id,
            job_id,
            JobState.HASHING,
            {JobState.QUEUED.value},
            crc_total=len(ranges),
            crc_done=0,
        )
        if not ranges:
            self.d.queue.send_many([{"type": "assemble", "tenant_id": tenant_id, "job_id": job_id}])
            return
        messages = [
            {"type": "crc", "tenant_id": tenant_id, "job_id": job_id, "ranges": batch}
            for batch in _batch_ranges(ranges)
        ]
        try:
            self.d.queue.send_many(messages)
        except Exception:
            # Back to QUEUED so the redelivered plan message re-sends the whole fan-out
            # (duplicate CRC messages are harmless: each range is counted once).
            self.d.jobs.update_job(
                tenant_id,
                job_id,
                {"state": JobState.QUEUED.value, "updated_at": int(self._now())},
                expect_states={JobState.HASHING.value},
            )
            raise

    def crc(self, tenant_id: str, job_id: str, message: dict) -> None:
        job = self._job(tenant_id, job_id, states={JobState.HASHING.value})
        ranges = message.get("ranges") or []
        # Only this message's files: every CRC message reading every FILE row made the
        # fan-out O(files^2) reads on the job's one partition, and DynamoDB throttled a
        # 1,895-file job (found on a test deployment).
        rows = self.d.jobs.get_files(tenant_id, job_id, sorted({int(r["index"]) for r in ranges}))
        by_index = {f.index: f for f in (DownloadFile.from_dict(r) for r in rows)}
        total = int(job.get("crc_total") or 0)
        done = 0

        def one(r: dict) -> tuple[dict, int]:
            return r, self._crc_range(by_index[r["index"]], r["start"], r["end"])

        with ThreadPoolExecutor(max_workers=min(IN_PROCESS_WORKERS, max(1, len(ranges)))) as pool:
            results = [
                {
                    "index": r["index"],
                    "range": r["range"],
                    "crc": value,
                    "length": r["end"] - r["start"],
                }
                for r, value in pool.map(one, ranges)
            ]
        # One META write for the whole message, not one per range (see record_crcs).
        done = self.d.jobs.record_crcs(tenant_id, job_id, results)
        if total and done >= total:
            with self._claimed(tenant_id, job_id, "crc_done") as won:
                if won:
                    self.d.queue.send_many(
                        [{"type": "assemble", "tenant_id": tenant_id, "job_id": job_id}]
                    )

    # ------------------------------------------------------------------
    # Assemble / parts
    # ------------------------------------------------------------------

    def assemble(self, tenant_id: str, job_id: str, _message: dict) -> None:
        self._assemble(tenant_id, job_id, in_process=False)

    def _assemble(self, tenant_id: str, job_id: str, *, in_process: bool) -> None:
        """Lay the archive out and start the uploads, then write (or fan out) the parts.

        A job already ASSEMBLING had its uploads started by an earlier delivery that
        failed afterwards; the parts are dispatched again (each is recorded once).
        """
        job = self._job(
            tenant_id, job_id, states={JobState.HASHING.value, JobState.ASSEMBLING.value}
        )
        if job.get("state") == JobState.HASHING.value:
            with self._claimed(tenant_id, job_id, "assembled") as won:
                if not won:
                    return
                job = self._start_uploads(tenant_id, job)
            if job is None:
                return
        self._dispatch_parts(tenant_id, job, in_process=in_process)

    def _start_uploads(self, tenant_id: str, job: dict) -> dict | None:
        """CRCs → volumes → multipart uploads → ``plan.json`` → ASSEMBLING.

        Uploads started here are aborted if anything after them fails, so a retry
        does not leave orphans behind (the bucket's abort rule is only the backstop).
        """
        job_id = job["job_id"]
        started: list[dict] = []
        try:
            return self._start_uploads_inner(tenant_id, job, started)
        except BaseException:
            for volume in started:
                try:
                    self.d.storage.abort_multipart(
                        self.d.target.bucket, volume["key"], volume["upload_id"]
                    )
                except StorageError:
                    logger.warning(
                        "could not abort an upload after a failed assemble",
                        exc_info=True,
                        extra={"job_id": job_id},
                    )
            raise

    def _start_uploads_inner(self, tenant_id: str, job: dict, started: list[dict]) -> dict | None:
        job_id = job["job_id"]
        files = self._files(tenant_id, job_id)
        ranges_by_file: dict[int, list[dict]] = defaultdict(list)
        for row in self.d.jobs.list_crcs(tenant_id, job_id):
            ranges_by_file[int(row["index"])].append(row)
        for file in files:
            if file.crc32 is not None:
                continue
            if file.size == 0:
                file.crc32 = 0
                continue
            parts = sorted(ranges_by_file[file.index], key=lambda r: int(r["range"]))
            covered = sum(int(r["length"]) for r in parts)
            if covered != file.size:
                raise RuntimeError(
                    f"CRC ranges for file {file.index} cover {covered} of {file.size}"
                )
            file.crc32 = combine_range_crcs([(int(r["crc"]), int(r["length"])) for r in parts])
            self.d.jobs.update_file(tenant_id, job_id, file.index, {"crc32": file.crc32})

        created = job.get("created_at") or self._now()
        entries = [
            ZipEntry(
                name=f.archive_path,
                size=f.size,
                crc32=int(f.crc32 or 0),
                mtime=_mtime(f, float(created)),
                source={"index": f.index},
            )
            for f in files
        ]
        volumes_entries, too_large = split_into_volumes(
            entries, max_archive_bytes=self.d.limits.max_archive_bytes
        )
        if too_large:
            self.fail(
                tenant_id,
                job_id,
                code="FILE_TOO_LARGE_FOR_BROWSER",
                message=(
                    f"{len(too_large)} file(s) exceed the {self.d.limits.max_archive_bytes} byte "
                    "single-download limit; download them with a ranged client instead"
                ),
            )
            return None

        name = job.get("name") or job_id
        volumes: list[dict] = []
        plan_volumes: list[dict] = []
        part_total = 0
        for vol_index, vol_entries in enumerate(volumes_entries):
            vol_name = (
                f"{name}.zip"
                if len(volumes_entries) == 1
                else f"{name}-part{vol_index + 1:03d}.zip"
            )
            key = self.d.target.zip_key(tenant_id, job_id, vol_name)
            layout = build_layout(vol_entries)
            parts = plan_parts(layout, self.d.part_policy)
            upload_id = self.d.storage.create_multipart(
                self.d.target.bucket,
                key,
                content_type="application/zip",
                storage_class=self.d.limits.zip_storage_class,
            )
            started.append({"key": key, "upload_id": upload_id})
            volumes.append(
                {
                    "index": vol_index,
                    "name": vol_name,
                    "key": key,
                    "upload_id": upload_id,
                    "size": layout.total_size,
                    "part_count": len(parts),
                    "file_count": len(vol_entries),
                }
            )
            plan_volumes.append(
                {
                    "index": vol_index,
                    "entries": [
                        {
                            "index": e.source["index"],
                            "name": e.name,
                            "size": e.size,
                            "crc32": e.crc32,
                            "mtime": list(e.mtime),
                        }
                        for e in vol_entries
                    ],
                }
            )
            part_total += len(parts)

        plan = {"volumes": plan_volumes, "files": {str(f.index): f.as_dict() for f in files}}
        self.d.storage.put_object(
            self.d.target.bucket,
            self.d.target.work_key(tenant_id, job_id, "plan.json"),
            json.dumps(plan, separators=(",", ":")).encode("utf-8"),
            content_type="application/json",
        )
        self._plan_cache[job_id] = plan
        return self._transition(
            tenant_id,
            job_id,
            JobState.ASSEMBLING,
            {JobState.HASHING.value},
            volumes=volumes,
            parts_total=part_total,
            parts_done=0,
        )

    def _dispatch_parts(self, tenant_id: str, job: dict, *, in_process: bool) -> None:
        job_id = job["job_id"]
        work = [
            (int(v["index"]), number)
            for v in job.get("volumes") or []
            for number in range(1, int(v["part_count"]) + 1)
        ]
        if in_process:
            self._write_parts(tenant_id, job_id, work)
            return
        messages = [
            {
                "type": "parts",
                "tenant_id": tenant_id,
                "job_id": job_id,
                "parts": [list(p) for p in work[i : i + PARTS_PER_MESSAGE]],
            }
            for i in range(0, len(work), PARTS_PER_MESSAGE)
        ]
        self.d.queue.send_many(messages)

    def _load_plan(self, tenant_id: str, job_id: str) -> dict:
        cached = self._plan_cache.get(job_id)
        if cached is not None:
            return cached
        raw = self.d.storage.get_object(
            self.d.target.bucket, self.d.target.work_key(tenant_id, job_id, "plan.json")
        )
        plan = json.loads(raw)
        if len(self._plan_cache) > 8:
            self._plan_cache.clear()
        self._plan_cache[job_id] = plan
        return plan

    def _volume_parts(self, plan: dict, vol_index: int) -> tuple[list[Part], list[dict]]:
        # Memoised per plan object: a part batch would otherwise rebuild the layout of
        # a volume with thousands of entries once per part.
        memo = plan.setdefault("_parts_memo", {})
        if vol_index in memo:
            return memo[vol_index]
        memo[vol_index] = self._compute_volume_parts(plan, vol_index)
        return memo[vol_index]

    def _compute_volume_parts(self, plan: dict, vol_index: int) -> tuple[list[Part], list[dict]]:
        vol = plan["volumes"][vol_index]
        entries = [
            ZipEntry(
                name=e["name"],
                size=int(e["size"]),
                crc32=int(e["crc32"]),
                mtime=tuple(e["mtime"]),  # type: ignore[arg-type]
                source={"index": e["index"]},
            )
            for e in vol["entries"]
        ]
        return plan_parts(build_layout(entries), self.d.part_policy), vol["entries"]

    def _write_part(self, job: dict, plan: dict, vol_index: int, number: int) -> str:
        parts, entries = self._volume_parts(plan, vol_index)
        part = parts[number - 1]
        volume = next(v for v in job["volumes"] if int(v["index"]) == vol_index)
        files = plan["files"]

        def source_for(segment: SourceRange) -> DownloadFile:
            return DownloadFile.from_dict(files[str(entries[segment.entry_index]["index"])])

        if part.copy:
            segment = part.segments[0]
            assert isinstance(segment, SourceRange)
            src = source_for(segment)
            return self.d.storage.upload_part_copy(
                self.d.target.bucket,
                volume["key"],
                volume["upload_id"],
                number,
                source_bucket=src.bucket,
                source_key=src.key,
                start=segment.start,
                end=segment.end,
                etag=src.etag,
                source_version_id=src.object_version_id,
            )
        chunks: list[bytes] = []
        for segment in part.segments:
            if isinstance(segment, Literal):
                chunks.append(segment.data)
            else:
                src = source_for(segment)
                chunks.append(
                    self.d.storage.get_range(
                        src.bucket,
                        src.key,
                        segment.start,
                        segment.end,
                        etag=src.etag,
                        version_id=src.object_version_id,
                    )
                )
        return self.d.storage.upload_part(
            self.d.target.bucket, volume["key"], volume["upload_id"], number, b"".join(chunks)
        )

    def _write_parts(self, tenant_id: str, job_id: str, work: list[tuple[int, int]]) -> None:
        job = self._job(tenant_id, job_id, states={JobState.ASSEMBLING.value})
        total = int(job.get("parts_total") or 0)
        done = int(job.get("parts_done") or 0)
        # Skip parts an earlier delivery already wrote: re-uploading one after its
        # volume was completed would fail on an upload that no longer exists.
        recorded = {
            (vol, number)
            for vol in {v for v, _ in work}
            for number, _etag in self.d.jobs.list_parts(tenant_id, job_id, vol)
        }
        work = [item for item in work if item not in recorded]
        if not work:
            if total and done >= total:
                self._complete(tenant_id, job_id)
            return
        plan = self._load_plan(tenant_id, job_id)

        def one(item: tuple[int, int]) -> tuple[int, int, str]:
            vol_index, number = item
            return vol_index, number, self._write_part(job, plan, vol_index, number)

        with ThreadPoolExecutor(max_workers=min(IN_PROCESS_WORKERS, max(1, len(work)))) as pool:
            for vol_index, number, etag in pool.map(one, work):
                _new, done = self.d.jobs.record_part(tenant_id, job_id, vol_index, number, etag)
        if total and done >= total:
            self._complete(tenant_id, job_id)

    def parts(self, tenant_id: str, job_id: str, message: dict) -> None:
        work = [(int(v), int(n)) for v, n in message.get("parts") or []]
        self._write_parts(tenant_id, job_id, work)

    def _complete(self, tenant_id: str, job_id: str) -> None:
        with self._claimed(tenant_id, job_id, "completed") as won:
            if won:
                self._complete_inner(tenant_id, job_id)

    def _complete_upload(self, volume: dict, parts: list[tuple[int, str]]) -> None:
        try:
            self.d.storage.complete_multipart(
                self.d.target.bucket, volume["key"], volume["upload_id"], parts
            )
        except UploadGoneError:
            # An earlier attempt completed this volume and failed afterwards: the
            # upload id is gone because the object exists. Anything else is a real loss.
            head = self.d.storage.head(self.d.target.bucket, volume["key"])
            if int(head.get("size") or -1) != int(volume["size"]):
                raise

    def _complete_inner(self, tenant_id: str, job_id: str) -> None:
        job = self._job(tenant_id, job_id, states={JobState.ASSEMBLING.value})
        for volume in job.get("volumes") or []:
            parts = sorted(self.d.jobs.list_parts(tenant_id, job_id, int(volume["index"])))
            if len(parts) != int(volume["part_count"]):
                raise RuntimeError(
                    f"volume {volume['index']} has {len(parts)} of {volume['part_count']} parts"
                )
            self._complete_upload(volume, parts)
        files = self._files(tenant_id, job_id)
        # Cache each computed CRC on its Location so the next zip of the same bytes
        # skips the only pass that reads them.
        for file in files:
            if not file.is_sidecar and file.crc32 is not None and file.crc32_etag != file.etag:
                self._cache_crc(tenant_id, file)
        self._mark_ready(
            tenant_id, job, volumes=job.get("volumes") or [], expect={JobState.ASSEMBLING.value}
        )
        # Scratch goes last: a retry of anything above still needs ``plan.json``.
        self._plan_cache.pop(job_id, None)
        try:
            self.d.storage.delete_prefix(
                self.d.target.bucket, self.d.target.work_key(tenant_id, job_id, "")
            )
        except StorageError:
            logger.warning("could not delete job scratch", exc_info=True, extra={"job_id": job_id})

    def _cache_crc(self, tenant_id: str, file: DownloadFile) -> None:
        if not file.location_id:
            return
        try:
            self.d.assets_repo.update_location(
                tenant_id,
                file.asset_id,
                file.representation_id,
                file.component_id,
                file.location_id,
                {"zip_crc32": int(file.crc32 or 0), "zip_crc32_etag": file.etag},
            )
        except Exception:  # noqa: BLE001 — a cache write never fails the download
            logger.warning(
                "could not cache a CRC-32 on its location",
                exc_info=True,
                extra={"asset_id": file.asset_id, "location_id": file.location_id},
            )

    def _mark_ready(
        self, tenant_id: str, job: dict, *, volumes: list[dict], expect: set[str]
    ) -> None:
        now = self._now()
        expires = now + self.d.limits.zip_retention_days * _DAY
        updated = self._transition(
            tenant_id,
            job["job_id"],
            JobState.READY,
            expect,
            ready_at=int(now),
            expires_at=int(expires),
        )
        self.d.publish(
            DownloadReady(
                tenant_id=tenant_id,
                job_id=job["job_id"],
                owner_user_id=job.get("owner_user_id", ""),
                name=job.get("name", ""),
                kind=job.get("kind", ""),
                file_count=int(job.get("file_count") or 0),
                total_bytes=int(job.get("total_bytes") or 0),
                volume_count=len(volumes),
                expires_at=_iso(int(updated.get("expires_at") or expires)),
            )
        )

    # ------------------------------------------------------------------
    # Failure / cleanup
    # ------------------------------------------------------------------

    def _abort_and_scrub(self, tenant_id: str, job_id: str, job: dict) -> None:
        if job.get("render_total"):
            self._cancel_renders(tenant_id, job_id)
            # A one-clip download renders beside the zips, outside the work prefix.
            for row in self.d.jobs.list_files(tenant_id, job_id):
                key = str(row.get("render_output_key") or "")
                if key and not key.startswith(self.d.target.work_key(tenant_id, job_id, "")):
                    try:
                        self.d.storage.delete_object(self.d.target.bucket, key)
                    except StorageError:
                        logger.warning(
                            "could not delete a rendered clip",
                            exc_info=True,
                            extra={"job_id": job_id},
                        )
        for volume in job.get("volumes") or []:
            try:
                self.d.storage.abort_multipart(
                    self.d.target.bucket, volume["key"], volume["upload_id"]
                )
            except StorageError:
                # The bucket's abort-incomplete-uploads rule is the backstop.
                logger.warning(
                    "could not abort a multipart upload",
                    exc_info=True,
                    extra={"job_id": job_id, "key": volume["key"]},
                )
        try:
            self.d.storage.delete_prefix(
                self.d.target.bucket, self.d.target.work_key(tenant_id, job_id, "")
            )
        except StorageError:
            # The scratch prefix's expiry rule is the backstop.
            logger.warning("could not delete job scratch", exc_info=True, extra={"job_id": job_id})
        self._plan_cache.pop(job_id, None)

    def fail(self, tenant_id: str, job_id: str, *, code: str, message: str) -> None:
        job = self.d.jobs.get_job(tenant_id, job_id)
        if job is None or job.get("state") in (
            JobState.READY.value,
            JobState.FAILED.value,
            JobState.CANCELLED.value,
            JobState.EXPIRED.value,
        ):
            return
        updated = self.d.jobs.update_job(
            tenant_id,
            job_id,
            {
                "state": JobState.FAILED.value,
                "error_code": code,
                "error_message": message[:500],
                "updated_at": int(self._now()),
            },
            expect_states={job["state"]},
        )
        if updated is None:
            return
        self._abort_and_scrub(tenant_id, job_id, job)
        self.d.publish(
            DownloadFailed(
                tenant_id=tenant_id,
                job_id=job_id,
                owner_user_id=job.get("owner_user_id", ""),
                name=job.get("name", ""),
                error_code=code,
                error_message=message[:500],
            )
        )

    def cleanup(self, tenant_id: str, job_id: str, _message: dict) -> None:
        job = self.d.jobs.get_job(tenant_id, job_id)
        if job is None:
            return
        self._abort_and_scrub(tenant_id, job_id, job)
