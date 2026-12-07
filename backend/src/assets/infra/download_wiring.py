"""Download wiring: the SQS adapter and the env-driven factories.

The Downloads API and the download workers build their
service objects here, so every function reads the same environment variables the
same way. All clients are lazy: nothing touches AWS at import.
"""

from __future__ import annotations

import os
from collections import defaultdict

from domain.download_jobs import DownloadLimits
from domain.download_service import DownloadService, DownloadTarget
from domain.download_worker import DownloadWorker, WorkerDeps

from shared_utilities.sqs_send import send_message_batch

ENV_TABLE = "DOWNLOAD_JOBS_TABLE_NAME"
ENV_BUCKET = "DOWNLOADS_BUCKET_NAME"
ENV_QUEUE = "DOWNLOADS_QUEUE_URL"
ENV_CUT_QUEUE = "DOWNLOADS_CUT_QUEUE_URL"


class DownloadQueueError(RuntimeError):
    """SQS accepted the batch but refused some entries; the step must be retried."""


class SqsDownloadQueue:
    """``QueuePort`` over SQS, tenant-stamped and failure-checked."""

    def __init__(self, queue_url: str) -> None:
        self._queue_url = queue_url

    def send_many(self, messages: list[dict]) -> None:
        if not messages:
            return
        if not self._queue_url:
            raise DownloadQueueError(f"{ENV_QUEUE} is not configured")
        by_tenant: dict[str, list[dict]] = defaultdict(list)
        for message in messages:
            by_tenant[message["tenant_id"]].append({"body": message})
        for tenant_id, batch in by_tenant.items():
            responses = send_message_batch(self._queue_url, batch, tenant_id=tenant_id)
            failed = sum(len(r.get("Failed") or []) for r in responses)
            if failed:
                # Raising is what makes the caller's step retry; a dropped "parts" message
                # would otherwise leave the job waiting forever for parts nobody writes.
                raise DownloadQueueError(f"{failed} download message(s) were not enqueued")


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def limits_from_env() -> DownloadLimits:
    defaults = DownloadLimits()
    max_bytes = _int("DOWNLOADS_MAX_JOB_BYTES", 0)
    return DownloadLimits(
        max_job_files=_int("DOWNLOADS_MAX_JOB_FILES", defaults.max_job_files),
        max_job_bytes=max_bytes or None,
        max_archive_bytes=_int("DOWNLOADS_MAX_ARCHIVE_BYTES", defaults.max_archive_bytes),
        fast_tier_max_bytes=_int("DOWNLOADS_FAST_TIER_MAX_BYTES", defaults.fast_tier_max_bytes),
        fast_tier_max_files=_int("DOWNLOADS_FAST_TIER_MAX_FILES", defaults.fast_tier_max_files),
        presign_ttl_seconds=_int("DOWNLOADS_PRESIGN_TTL_SECONDS", defaults.presign_ttl_seconds),
        zip_retention_days=_int("DOWNLOADS_ZIP_RETENTION_DAYS", defaults.zip_retention_days),
        zip_storage_class=os.environ.get("DOWNLOADS_ZIP_STORAGE_CLASS", "") or "STANDARD",
        restore_days=_int("DOWNLOADS_RESTORE_DAYS", defaults.restore_days),
        restore_default_tier=os.environ.get(
            "DOWNLOADS_RESTORE_DEFAULT_TIER", defaults.restore_default_tier
        ),
        max_job_segments=_int("DOWNLOADS_MAX_JOB_SEGMENTS", defaults.max_job_segments),
        max_render_seconds=_int("DOWNLOADS_MAX_RENDER_SECONDS", defaults.max_render_seconds),
    )


def target_from_env() -> DownloadTarget:
    return DownloadTarget(bucket=os.environ.get(ENV_BUCKET, ""))


def _jobs():
    from infra.download_jobs_repository import DownloadJobsRepository

    return DownloadJobsRepository(os.environ.get(ENV_TABLE, ""))


def _storage():
    from infra.download_storage import S3DownloadStorage

    return S3DownloadStorage()


def _assets_repo():
    from infra.repositories import AssetRepository

    return AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


_service: DownloadService | None = None
_worker: DownloadWorker | None = None


def download_service() -> DownloadService:
    """The per-container API service (built on first use)."""
    global _service
    if _service is None:
        from shared_utilities.events import publish_event

        _service = DownloadService(
            assets_repo=_assets_repo(),
            jobs=_jobs(),
            storage=_storage(),
            queue=SqsDownloadQueue(os.environ.get(ENV_QUEUE, "")),
            target=target_from_env(),
            limits=limits_from_env(),
            publish=publish_event,
        )
    return _service


def download_worker() -> DownloadWorker:
    """The per-container worker (built on first use)."""
    global _worker
    if _worker is None:
        from shared_utilities.events import publish_event

        _worker = DownloadWorker(
            WorkerDeps(
                jobs=_jobs(),
                storage=_storage(),
                queue=SqsDownloadQueue(os.environ.get(ENV_QUEUE, "")),
                target=target_from_env(),
                limits=limits_from_env(),
                assets_repo=_assets_repo(),
                publish=publish_event,
                render=_render(),
                cut_queue=_cut_queue(),
                retrieval=_retrieval(),
            )
        )
    return _worker


_cut_worker: DownloadWorker | None = None


def download_cut_worker() -> DownloadWorker:
    """The cutter Lambda's worker: the same steps, plus a cutter (ffmpeg, pypdf)."""
    global _cut_worker
    if _cut_worker is None:
        from infra.download_cutter import DownloadCutter

        from shared_utilities.events import publish_event

        _cut_worker = DownloadWorker(
            WorkerDeps(
                jobs=_jobs(),
                storage=_storage(),
                queue=SqsDownloadQueue(os.environ.get(ENV_QUEUE, "")),
                target=target_from_env(),
                limits=limits_from_env(),
                assets_repo=_assets_repo(),
                publish=publish_event,
                cut_queue=_cut_queue(),
                cutter=DownloadCutter(),
            )
        )
    return _cut_worker


def _retrieval():
    from infra.download_retrieval import ConnectorRetrieval

    return ConnectorRetrieval(_assets_repo())


def _cut_queue() -> SqsDownloadQueue | None:
    url = os.environ.get(ENV_CUT_QUEUE, "")
    return SqsDownloadQueue(url) if url else None


def _render():
    from infra.download_render_client import MediaConvertRender

    return MediaConvertRender.from_env()
