"""Copy one file from a ``ByteSource`` into S3 across several short Lambda runs.

Call ``copy_to_s3`` once per Lambda invocation. It copies what it can before a deadline and
answers ``done``, ``running`` (the caller re-queues the same call) or ``failed``. State lives
in a ``CopyLedger``, so a re-run resumes and several runs can work one file side by side.

Memory: each slice holds its whole part in RAM (one ranged read filled into one buffer, then
one ``UploadPart``). ``parallelism`` slices run at once, so the peak is about
``parallelism x part_size`` plus a few MiB: 8 x 128 MiB = 1 GiB for the defaults, so give the
function at least 1.5 GiB. For files so large the part size is raised (over 1.28 TB at 128 MiB),
the part size in the formula is the raised size. A file below one part is read whole for one
``PutObject`` (at most ``part_size``).

Whole-file checksum (sources that supply one: ``sha1``, ``md5`` or ``crc32c``). SHA-1 and MD5
are checked for files under 5 GiB, or any size with ``deep_verify``; CRC32C is checked for
every size. A run that does every part of the file itself hashes the parts in order
as they finish, holding no more than the ``parallelism`` buffers already in memory, and
compares before ``CompleteMultipartUpload``, so a mismatch aborts the upload. Hash state cannot be
saved between runs, so a SHA-1 or MD5 copy that was split across runs or side by side is hashed
by reading the finished object back from S3 once (the "re-read"), and a mismatch there deletes
the object. A re-read must fit in the run's time. CRC32C never re-reads and never waits for
part order: each part's CRC32C is computed as the part is uploaded and stored with the part in
the ledger (any order, any run); at finalize the CRCs are combined in part order
(``crc32c_combine``) and compared before ``CompleteMultipartUpload``, so a mismatch aborts the
upload. Part and total sizes are always checked.

IAM the supplied S3 client needs: s3:PutObject, s3:PutObjectTagging, s3:AbortMultipartUpload,
s3:ListMultipartUploadParts; s3:GetObject and s3:DeleteObject for the re-read.
Never logged: object bytes, credentials, or source error text (only exception type names).
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from ..checksum import CRC32C, crc32c_combine, crc32c_update, digest_of, new_hasher
from .ledger import (
    DONE,
    FAILED,
    FINALIZE_CLAIM,
    CopyLedger,
    CopyState,
    PartRecord,
)
from .planner import DEFAULT_PART_SIZE, GIB, MIB, CopyPlan, plan_copy
from .source import ByteSource, SourceChanged, SourceObject

logger = logging.getLogger(__name__)

SHA1_AUTO_VERIFY_MAX_BYTES = 5 * GIB
DEFAULT_PARALLELISM = 8
DEFAULT_STOP_MARGIN_SECONDS = 300  # stop at 25 of a 30 minute Lambda
SLICE_ATTEMPTS = 3

STATUS_DONE = "done"
STATUS_RUNNING = "running"
STATUS_FAILED = "failed"


@dataclass(frozen=True)
class CopyResult:
    status: str  # done | running | failed
    reason: str = ""
    parts_done: int = 0
    parts_total: int = 0  # 0 for a single PutObject
    bytes_this_run: int = 0
    # "sha1", "sha1_reread", "md5", "md5_reread", "crc32c" or "size" (sizes only)
    verified: str = ""


class _SliceError(Exception):
    pass


def _must_check(obj: SourceObject, deep_verify: bool) -> bool:
    """Whether the whole-file checksum is verified: CRC32C always, SHA-1 and MD5 under
    5 GiB or with ``deep_verify``."""
    found = obj.checksum
    if found is None:
        return False
    return found.algorithm == CRC32C or obj.size < SHA1_AUTO_VERIFY_MAX_BYTES or deep_verify


def _chain_wanted(obj: SourceObject) -> bool:
    """Whether a run that does every part can hash them as they finish: CRC32C at any
    size, SHA-1 and MD5 under 5 GiB (above it they are re-read, with ``deep_verify``)."""
    found = obj.checksum
    if found is None or found.algorithm == CRC32C:  # CRC32C: per-part CRCs, no chain
        return False
    return obj.size < SHA1_AUTO_VERIFY_MAX_BYTES


class _OrderedHash:
    """Feeds parts to a hash in part order; a part waits (holding its buffer) for its turn."""

    def __init__(self, algorithm: str) -> None:
        self._h = new_hasher(algorithm)
        self._next = 1
        self._broken = False
        self._cv = threading.Condition()

    def feed(self, number: int, data: Any) -> None:
        with self._cv:
            while not self._broken and self._next != number:
                self._cv.wait()
            if self._broken:
                return
            self._h.update(data)
            self._next += 1
            self._cv.notify_all()

    def break_chain(self) -> None:
        with self._cv:
            self._broken = True
            self._cv.notify_all()

    def hexdigest_if_complete(self, part_count: int) -> str | None:
        with self._cv:
            if self._broken or self._next != part_count + 1:
                return None
            return self._h.hexdigest()


def _read_range(source: ByteSource, obj: SourceObject, start: int, end: int) -> bytearray:
    buf = bytearray(end - start)
    pos = 0
    for chunk in source.read_range(obj, start, end):
        if pos + len(chunk) > len(buf):
            raise _SliceError("source_overrun")
        buf[pos : pos + len(chunk)] = chunk
        pos += len(chunk)
    if pos != len(buf):
        raise _SliceError("short_read")
    return buf


def _tagging(tags: Mapping[str, str]) -> dict[str, str]:
    return {"Tagging": urlencode(dict(tags))} if tags else {}


def _content_type(content_type: str | None) -> dict[str, str]:
    return {"ContentType": content_type} if content_type else {}


def copy_to_s3(
    source: ByteSource,
    ref: str,
    *,
    s3: Any,
    bucket: str,
    key: str,
    ledger: CopyLedger,
    copy_id: str,
    remaining_seconds: float,
    tags: Mapping[str, str] | None = None,
    content_type: str | None = None,
    parallelism: int = DEFAULT_PARALLELISM,
    part_size: int = DEFAULT_PART_SIZE,
    deep_verify: bool = False,
    stop_margin_seconds: float = DEFAULT_STOP_MARGIN_SECONDS,
    max_run_errors: int = 5,
    owner: str | None = None,
    clock: Callable[[], float] = time.time,
) -> CopyResult:
    """One Lambda run of a copy. ``remaining_seconds`` is the function's remaining time
    (``context.get_remaining_time_in_millis() / 1000``); new slices stop at
    ``remaining_seconds - stop_margin_seconds``. ``copy_id`` names the copy in the ledger;
    use a new one for a new source version."""
    start = clock()
    hard_end = start + remaining_seconds
    stop_at = hard_end - stop_margin_seconds
    owner = owner or uuid.uuid4().hex
    tags = tags or {}

    obj = source.describe(ref)
    plan = plan_copy(obj.size, part_size)
    if not plan.multipart:
        return _put_single(source, obj, s3, bucket, key, tags, content_type)

    state = ledger.get(copy_id)
    if state is None:
        upload = s3.create_multipart_upload(
            Bucket=bucket, Key=key, **_tagging(tags), **_content_type(content_type)
        )
        mine = CopyState(
            copy_id=copy_id,
            upload_id=upload["UploadId"],
            part_size=plan.part_size,
            size=obj.size,
            version_id=obj.version_id,
        )
        if not ledger.init(mine):
            _abort_upload(s3, bucket, key, mine.upload_id)
            state = ledger.get(copy_id)
        else:
            state = mine
    if state is None:  # row expired between init and get
        return CopyResult(STATUS_RUNNING, "ledger_row_missing")
    if state.status == DONE:
        return CopyResult(STATUS_DONE, parts_done=len(state.parts), parts_total=len(state.parts))
    if state.status == FAILED:
        return CopyResult(STATUS_FAILED, state.reason)
    if state.version_id != obj.version_id or state.size != obj.size:
        return _fail(s3, bucket, key, ledger, state, "source_changed")

    plan = CopyPlan(state.size, state.part_size, -(-state.size // state.part_size))
    check = _must_check(obj, deep_verify)
    hasher = (
        _OrderedHash(obj.checksum.algorithm)
        if obj.checksum is not None and _chain_wanted(obj) and not state.parts
        else None
    )
    crc_wanted = obj.checksum is not None and obj.checksum.algorithm == CRC32C
    moved = 0
    moved_lock = threading.Lock()

    def slice_(number: int) -> None:
        nonlocal moved
        begin, end = plan.part_range(number)
        try:
            last: Exception | None = None
            for _ in range(SLICE_ATTEMPTS):
                try:
                    buf = _read_range(source, obj, begin, end)
                    resp = s3.upload_part(
                        Bucket=bucket,
                        Key=key,
                        UploadId=state.upload_id,
                        PartNumber=number,
                        Body=buf,
                        ContentLength=len(buf),
                    )
                    break
                except SourceChanged:
                    raise
                except Exception as exc:
                    last = exc
            else:
                raise _SliceError(type(last).__name__)
            ledger.complete_part(
                copy_id,
                number,
                PartRecord(
                    etag=resp["ETag"].strip('"'),
                    size=len(buf),
                    crc=crc32c_update(buf) if crc_wanted else None,
                ),
            )
            with moved_lock:
                moved += len(buf)
            if hasher:
                hasher.feed(number, buf)
        except BaseException:
            if hasher:
                hasher.break_chain()
            ledger.release(copy_id, number, owner)
            raise

    pending = (n for n in range(1, plan.part_count + 1) if n not in state.parts)
    inflight: dict[Any, int] = {}
    errors: list[str] = []
    changed = False
    exhausted = False
    with ThreadPoolExecutor(max_workers=max(1, parallelism)) as pool:
        while True:
            while (
                not exhausted
                and not errors
                and not changed
                and len(inflight) < parallelism
                and clock() < stop_at
            ):
                number = next(pending, None)
                if number is None:
                    exhausted = True
                    break
                if not ledger.claim(copy_id, number, owner, hard_end):
                    if hasher:
                        hasher.break_chain()  # another run owns a part: no whole-file chain
                    continue
                inflight[pool.submit(slice_, number)] = number
            if not inflight:
                break
            finished, _ = wait(list(inflight), return_when=FIRST_COMPLETED)
            for fut in finished:
                inflight.pop(fut)
                try:
                    fut.result()
                except SourceChanged:
                    changed = True
                except Exception as exc:
                    errors.append(type(exc).__name__)

    if changed:
        return _fail(s3, bucket, key, ledger, state, "source_changed")
    if errors:
        if ledger.record_error(copy_id) > max_run_errors:
            return _fail(s3, bucket, key, ledger, state, f"slice_failed:{errors[0]}")
        return CopyResult(STATUS_RUNNING, f"slice_error:{errors[0]}", bytes_this_run=moved)

    fresh = ledger.get(copy_id)
    if fresh is None:
        return CopyResult(STATUS_RUNNING, "ledger_row_missing", bytes_this_run=moved)
    if fresh.status == DONE:
        return CopyResult(STATUS_DONE, parts_done=len(fresh.parts), parts_total=plan.part_count)
    if fresh.status == FAILED:
        return CopyResult(STATUS_FAILED, fresh.reason)
    logger.info(
        "copy run copy_id=%s parts=%d/%d bytes=%d",
        copy_id,
        len(fresh.parts),
        plan.part_count,
        moved,
    )
    if len(fresh.parts) < plan.part_count or not ledger.claim(
        copy_id, FINALIZE_CLAIM, owner, hard_end
    ):
        return CopyResult(
            STATUS_RUNNING,
            parts_done=len(fresh.parts),
            parts_total=plan.part_count,
            bytes_this_run=moved,
        )
    return _finalize(s3, bucket, key, ledger, fresh, plan, obj, check, hasher, moved)


def _finalize(
    s3: Any,
    bucket: str,
    key: str,
    ledger: CopyLedger,
    state: CopyState,
    plan: CopyPlan,
    obj: SourceObject,
    check: bool,
    hasher: _OrderedHash | None,
    moved: int,
) -> CopyResult:
    total = 0
    for n in range(1, plan.part_count + 1):
        begin, end = plan.part_range(n)
        if state.parts[n].size != end - begin:
            return _fail(s3, bucket, key, ledger, state, f"part_size_mismatch:{n}")
        total += state.parts[n].size
    if total != obj.size:
        return _fail(s3, bucket, key, ledger, state, "size_mismatch")

    expected = obj.checksum.value if obj.checksum else None
    algorithm = obj.checksum.algorithm if obj.checksum else ""
    chained = hasher.hexdigest_if_complete(plan.part_count) if hasher else None
    if chained is not None and chained != expected:
        return _fail(s3, bucket, key, ledger, state, "checksum_mismatch")
    if algorithm == CRC32C:
        # Combine the parts' CRCs in part order: no bytes, no re-read, and a mismatch
        # aborts the upload before CompleteMultipartUpload.
        combined = 0
        for n in range(1, plan.part_count + 1):
            part_crc = state.parts[n].crc
            if part_crc is None:
                return _fail(s3, bucket, key, ledger, state, f"part_crc_missing:{n}")
            combined = crc32c_combine(combined, part_crc, state.parts[n].size)
        if f"{combined:08x}" != expected:
            return _fail(s3, bucket, key, ledger, state, "checksum_mismatch")

    # S3's own part list, not the ledger's, names the ETags: a run that overran its
    # claim and uploaded a part a second time leaves S3 holding the later ETag, and
    # completing with the ledger's would fail with InvalidPart.
    try:
        uploaded = _uploaded_parts(s3, bucket, key, state.upload_id)
    except Exception as exc:
        if _error_code(exc) != "NoSuchUpload":
            raise
        uploaded = None  # another run completed it already: checked by size below
    version_id: str | None = None
    if uploaded is not None:
        for n in range(1, plan.part_count + 1):
            begin, end = plan.part_range(n)
            if uploaded.get(n, (None, -1))[1] != end - begin:
                return _fail(s3, bucket, key, ledger, state, f"part_size_mismatch:{n}")
        parts = [{"PartNumber": n, "ETag": uploaded[n][0]} for n in range(1, plan.part_count + 1)]
        try:
            done = s3.complete_multipart_upload(
                Bucket=bucket, Key=key, UploadId=state.upload_id, MultipartUpload={"Parts": parts}
            )
            version_id = done.get("VersionId")
        except Exception as exc:
            if _error_code(exc) != "NoSuchUpload":
                raise
    head = s3.head_object(Bucket=bucket, Key=key)
    version_id = version_id or head.get("VersionId")
    if head["ContentLength"] != obj.size:
        _delete_copy(s3, bucket, key, version_id)
        return _fail(s3, bucket, key, ledger, state, "size_mismatch", abort=False)

    verified = "size"
    if chained is not None or algorithm == CRC32C:
        verified = algorithm
    elif check:
        h = new_hasher(algorithm)
        body = s3.get_object(Bucket=bucket, Key=key, **_version(version_id))["Body"]
        for chunk in body.iter_chunks(MIB):
            h.update(chunk)
        if h.hexdigest() != expected:
            _delete_copy(s3, bucket, key, version_id)
            return _fail(s3, bucket, key, ledger, state, "checksum_mismatch", abort=False)
        verified = f"{algorithm}_reread"

    ledger.finish(state.copy_id, DONE)
    return CopyResult(
        STATUS_DONE,
        parts_done=plan.part_count,
        parts_total=plan.part_count,
        bytes_this_run=moved,
        verified=verified,
    )


def _error_code(exc: Exception) -> str:
    return str(getattr(exc, "response", {}).get("Error", {}).get("Code") or "")


def _version(version_id: str | None) -> dict[str, str]:
    return {"VersionId": version_id} if version_id else {}


def _uploaded_parts(s3: Any, bucket: str, key: str, upload_id: str) -> dict[int, tuple[str, int]]:
    """``{part number: (ETag, size)}`` as S3 holds them for an open upload, all pages."""
    parts: dict[int, tuple[str, int]] = {}
    kwargs: dict[str, Any] = {"Bucket": bucket, "Key": key, "UploadId": upload_id}
    while True:
        page = s3.list_parts(**kwargs)
        for part in page.get("Parts") or []:
            parts[int(part["PartNumber"])] = (str(part["ETag"]), int(part["Size"]))
        if not page.get("IsTruncated"):
            return parts
        kwargs["PartNumberMarker"] = page["NextPartNumberMarker"]


def _delete_copy(s3: Any, bucket: str, key: str, version_id: str | None) -> None:
    """Remove a copy that failed its check. In a versioned bucket a delete without the
    version id only adds a delete marker and keeps the bad bytes, so delete the version."""
    s3.delete_object(Bucket=bucket, Key=key, **_version(version_id))


def _put_single(
    source: ByteSource,
    obj: SourceObject,
    s3: Any,
    bucket: str,
    key: str,
    tags: Mapping[str, str],
    content_type: str | None,
) -> CopyResult:
    try:
        body = _read_range(source, obj, 0, obj.size)
    except SourceChanged:
        return CopyResult(STATUS_FAILED, "source_changed")
    checksum = obj.checksum
    if checksum is not None and digest_of(checksum.algorithm, body) != checksum.value:
        return CopyResult(STATUS_FAILED, "checksum_mismatch")
    s3.put_object(
        Bucket=bucket, Key=key, Body=body, **_tagging(tags), **_content_type(content_type)
    )
    return CopyResult(
        STATUS_DONE,
        bytes_this_run=obj.size,
        verified=checksum.algorithm if checksum else "size",
    )


def _abort_upload(s3: Any, bucket: str, key: str, upload_id: str) -> None:
    try:
        s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
    except Exception as exc:  # already gone is fine; the bucket lifecycle rule is the backstop
        logger.warning("abort multipart failed: %s", type(exc).__name__)


def _fail(
    s3: Any,
    bucket: str,
    key: str,
    ledger: CopyLedger,
    state: CopyState,
    reason: str,
    *,
    abort: bool = True,
) -> CopyResult:
    if abort:
        _abort_upload(s3, bucket, key, state.upload_id)
    ledger.finish(state.copy_id, FAILED, reason)
    logger.warning("copy failed copy_id=%s reason=%s", state.copy_id, reason)
    return CopyResult(STATUS_FAILED, reason, parts_done=len(state.parts))


__all__ = ["CopyResult", "copy_to_s3"]
