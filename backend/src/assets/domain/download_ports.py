"""Ports for the download feature — the seams between pure logic and AWS.

The domain modules depend on these protocols only; ``infra/download_storage.py``,
``infra/download_jobs_repository.py`` and ``infra/download_wiring.py`` (the SQS queue)
implement them with boto3. Tests pass in-memory fakes.
"""

from __future__ import annotations

from typing import Any, Protocol


class StorageError(Exception):
    """An S3 call failed. ``permanent`` errors fail the job instead of retrying."""

    permanent: bool = False
    code: str = "STORAGE_ERROR"


class ObjectMissingError(StorageError):
    permanent = True
    code = "OBJECT_MISSING"


class AccessDeniedError(StorageError):
    permanent = True
    code = "ACCESS_DENIED"


class ObjectChangedError(StorageError):
    """The object's ETag no longer matches the one the job planned against."""

    permanent = True
    code = "OBJECT_CHANGED"


class UploadGoneError(StorageError):
    """The multipart upload was aborted (the job was cancelled or failed meanwhile)."""

    permanent = True
    code = "UPLOAD_GONE"


class ObjectArchivedError(StorageError):
    """A read hit an archived object (``InvalidObjectState``)."""

    permanent = True
    code = "OBJECT_ARCHIVED"


class RenderError(Exception):
    """A MediaConvert call failed. ``permanent``: the request itself was refused."""

    permanent: bool = False
    code: str = "RENDER_ERROR"


class RenderRejectedError(RenderError):
    """MediaConvert refused the job (bad settings, unreadable source): retrying won't help."""

    permanent = True
    code = "RENDER_REJECTED"


class RenderStatus:
    SUBMITTED = "SUBMITTED"
    PROGRESSING = "PROGRESSING"
    COMPLETE = "COMPLETE"
    ERROR = "ERROR"
    CANCELED = "CANCELED"

    TERMINAL = frozenset({COMPLETE, ERROR, CANCELED})


class RenderPort(Protocol):
    """MediaConvert, as the download worker uses it."""

    def submit(self, settings: dict, *, token: str, user_metadata: dict[str, str]) -> str:
        """Create the job (idempotent per ``token``); return its id."""
        ...

    def status(self, job_id: str) -> tuple[str, str]:
        """``(status, error message)``."""
        ...

    def cancel(self, job_id: str) -> None:
        """Cancel the job; a job that already finished is not an error."""
        ...


class CutError(Exception):
    """The cutter could not make the file. ``permanent``: the source itself is the problem."""

    permanent: bool = True
    code: str = "CUT_FAILED"


class CutterPort(Protocol):
    """Stills and crops (ffmpeg) and page ranges (pypdf), written straight to S3."""

    def cut(
        self,
        spec: dict,
        *,
        source_bucket: str,
        source_key: str,
        output_bucket: str,
        output_key: str,
        content_type: str,
    ) -> None: ...


class RetrievalRefused(Exception):
    """The file's connector will not retrieve it (permanent: the job fails with ``code``)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class RetrievalPort(Protocol):
    """Ask the file's connector to retrieve offline bytes (``restore_archived``).

    Asynchronous: the connector Worker calls ``RestoreObject`` on its own role, and the
    sweep finds the result with ``HeadObject``. Raises :class:`RetrievalRefused` for a
    refusal that a retry cannot change; any other exception is transient.
    """

    def request(
        self,
        tenant_id: str,
        file: Any,
        *,
        days: int | None,
        retrieval_tier: str,
        request_id: str,
    ) -> None: ...


class StoragePort(Protocol):
    def head(self, bucket: str, key: str, *, version_id: str | None = None) -> dict: ...

    def list_prefix(self, bucket: str, prefix: str, *, limit: int) -> list[dict]:
        """Objects under ``prefix`` (key, size, etag, last_modified, storage_class), at most ``limit``."""
        ...

    def presign_get(
        self,
        bucket: str,
        key: str,
        *,
        filename: str,
        content_type: str,
        ttl_seconds: int,
        version_id: str | None = None,
    ) -> tuple[str, int]: ...

    def get_range(
        self,
        bucket: str,
        key: str,
        start: int,
        end: int,
        *,
        etag: str,
        version_id: str | None = None,
    ) -> bytes: ...

    def get_object(self, bucket: str, key: str) -> bytes: ...

    def crc32_range(
        self,
        bucket: str,
        key: str,
        start: int,
        end: int,
        *,
        etag: str,
        version_id: str | None = None,
    ) -> int: ...

    def put_object(self, bucket: str, key: str, body: bytes, *, content_type: str) -> str: ...

    def delete_object(self, bucket: str, key: str) -> None: ...

    def delete_prefix(self, bucket: str, prefix: str) -> int: ...

    def create_multipart(
        self, bucket: str, key: str, *, content_type: str, storage_class: str = "STANDARD"
    ) -> str: ...

    def upload_part(
        self, bucket: str, key: str, upload_id: str, number: int, body: bytes
    ) -> str: ...

    def upload_part_copy(
        self,
        bucket: str,
        key: str,
        upload_id: str,
        number: int,
        *,
        source_bucket: str,
        source_key: str,
        start: int,
        end: int,
        etag: str,
        source_version_id: str | None = None,
    ) -> str: ...

    def complete_multipart(
        self, bucket: str, key: str, upload_id: str, parts: list[tuple[int, str]]
    ) -> None: ...

    def abort_multipart(self, bucket: str, key: str, upload_id: str) -> None: ...


class JobsPort(Protocol):
    def put_job(self, job: dict, files: list[dict]) -> None: ...

    def get_job(self, tenant_id: str, job_id: str) -> dict | None: ...

    def list_files(self, tenant_id: str, job_id: str) -> list[dict]: ...

    def get_files(self, tenant_id: str, job_id: str, indexes: list[int]) -> list[dict]:
        """Just the named file rows (a fan-out step must not read the whole job)."""
        ...

    def put_file(self, tenant_id: str, job_id: str, file: dict) -> None: ...

    def update_job(
        self,
        tenant_id: str,
        job_id: str,
        updates: dict,
        *,
        expect_states: set[str] | None = None,
        add: dict[str, int] | None = None,
    ) -> dict | None: ...

    def update_file(
        self,
        tenant_id: str,
        job_id: str,
        index: int,
        updates: dict,
        *,
        wait_until: int | None = None,
        clear_wait: bool = False,
    ) -> None: ...

    def record_crc(
        self, tenant_id: str, job_id: str, index: int, range_index: int, crc: int, length: int
    ) -> tuple[bool, int]: ...

    def record_crcs(self, tenant_id: str, job_id: str, results: list[dict]) -> int:
        """Record several ranges ({index, range, crc, length}); return the job's count."""
        ...

    def list_crcs(self, tenant_id: str, job_id: str) -> list[dict]: ...

    def record_part(
        self, tenant_id: str, job_id: str, volume: int, number: int, etag: str
    ) -> tuple[bool, int]: ...

    def list_parts(self, tenant_id: str, job_id: str, volume: int) -> list[tuple[int, str]]: ...

    def claim(self, tenant_id: str, job_id: str, flag: str) -> bool: ...

    def release(self, tenant_id: str, job_id: str, flag: str) -> None: ...

    def list_by_owner(
        self, tenant_id: str, user_id: str, *, limit: int, cursor: str | None
    ) -> tuple[list[dict], str | None]: ...

    def find_ready_by_hash(self, tenant_id: str, user_id: str, selection: str) -> dict | None: ...

    def get_selection_claim(self, tenant_id: str, user_id: str, key: str) -> str | None:
        """The job id that currently answers this owner's selection ``key``, if any."""
        ...

    def claim_selection(
        self,
        tenant_id: str,
        user_id: str,
        key: str,
        job_id: str,
        *,
        expected: str | None,
        expires_at: int,
    ) -> bool:
        """Point ``key`` at ``job_id`` only if it still points at ``expected`` (None:
        unclaimed). False when a concurrent request got there first."""
        ...

    def due_restore_waits(self, now: int, *, limit: int) -> list[dict]: ...

    def stale_jobs(self, before: int, *, limit: int) -> list[dict]: ...

    def rendering_jobs(self, before: int, *, limit: int) -> list[dict]:
        """RENDERING jobs whose ``updated_at`` is older than ``before``."""
        ...

    def record_render(
        self, tenant_id: str, job_id: str, index: int, *, ok: bool
    ) -> tuple[int, int]:
        """Count one finished render once; return ``(render_done, render_failed)``."""
        ...

    def delete_file(self, tenant_id: str, job_id: str, index: int) -> None: ...

    def delete_job(self, tenant_id: str, job_id: str) -> None: ...


class QueuePort(Protocol):
    def send_many(self, messages: list[dict]) -> None: ...


class AssetsPort(Protocol):
    """The subset of ``infra.repositories.AssetRepository`` downloads use."""

    def find_meta_core(self, tenant_id: str, asset_id: str) -> dict | None: ...

    def get_representation(self, tenant_id: str, asset_id: str, rep_id: str) -> dict | None: ...

    def update_location(
        self,
        tenant_id: str,
        asset_id: str,
        rep_id: str,
        comp_id: str,
        loc_id: str,
        updates: dict,
    ) -> Any: ...
