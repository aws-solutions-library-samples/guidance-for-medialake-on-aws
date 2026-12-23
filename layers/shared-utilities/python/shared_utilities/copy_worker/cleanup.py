"""What the connector does when it is deleted.

The platform calls the worker's ``cleanup`` action (a declared capability) before it marks
the connector deleted, and again until the answer is ``done``. Each call is bounded by
``budgetSeconds`` and resumes where the last one stopped, because every step is its own
write and the rows themselves are the progress:

1. the ``STREAM#`` row gets ``closing_until`` (half an hour ahead, renewed by every call),
   and every run that would write state stops while it is in the future: the tick, listings
   and the copy function;
2. each open copy in the ``COPY#`` ledger is marked failed (so a run in flight can claim no
   more parts and cannot finish), its multipart upload is aborted and then listed to prove
   it is gone, and only then is its row removed. An upload that cannot be proven gone keeps
   its row and the answer is not ``done``: nothing is forgotten while it may still cost
   storage. Only a key of the form this connector writes (the object's name, whose SHA-256
   is the ledger row's own file id) is touched; the landing bucket is the connector's own;
3. once no listing has moved for 90 seconds, every other kind of row
   (:data:`~.state.SWEPT_PREFIXES`) is removed, a page at a time;
4. the ``STREAM#`` row stays as a marker until DynamoDB's TTL removes it a day later, so a
   tick that fires between the last call and the deletion of the schedule finds the
   connector closed and writes nothing.

A call that fails part-way leaves the delete retryable: nothing it did has to be undone.
Nothing in the customer's cloud is touched.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from .state import (
    COPY_PREFIX,
    FAILED,
    SWEPT_PREFIXES,
    Rows,
    file_id_of,
    now_iso,
    parse_time,
)

logger = logging.getLogger(__name__)

#: How long a ``cleanup`` call keeps the connector closed; every call renews it.
CLOSING_FOR = timedelta(minutes=30)
#: How long the closing marker outlives the cleanup (its row's TTL).
MARKER_FOR = timedelta(days=1)
#: A listing that has not saved its place for this long is dead, not running.
LISTING_QUIET_AFTER = timedelta(seconds=90)
#: Stored on a ledger row that was stopped, so a later call knows the upload is unproven.
CLOSING_REASON = "connector_closing"
#: Seconds kept back from a call's budget for its last write and its answer.
_MARGIN = 2.0
_RUNNING = "running"


def file_id_of_copy(copy_id: str) -> str:
    """The object's id in a ledger id (``{fileId}-{versionId}[-r{attempt}]``)."""
    return copy_id.split("-", 1)[0]


def _is_missing_upload(exc: Exception) -> bool:
    return getattr(exc, "response", {}).get("Error", {}).get("Code") in (
        "NoSuchUpload",
        "404",
        "NoSuchKey",
    )


def abort_upload(s3: Any, bucket: str, key: str, upload_id: str) -> bool:
    """Abort one multipart upload and answer whether it is proven gone.

    ``NoSuchUpload`` at the abort or at the check is gone. Any other answer, or parts still
    listed after the abort (a part that was in flight when it ran), is not proven: the
    caller keeps its record and aborts again later. A real error (denied, throttled) is
    raised.
    """
    try:
        s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
    except Exception as exc:
        if not _is_missing_upload(exc):
            raise
        return True
    try:
        listed = s3.list_parts(Bucket=bucket, Key=key, UploadId=upload_id, MaxParts=1)
    except Exception as exc:
        if _is_missing_upload(exc):
            return True
        raise
    return not listed.get("Parts")


def _stop_ledger_row(rows: Rows, copy_id: str, reason: str) -> None:
    """Mark a running copy failed, so no run can claim a part of it or finish it."""
    from botocore.exceptions import ClientError

    try:
        rows.update(
            f"{COPY_PREFIX}{copy_id}",
            sets={"status": FAILED, "reason": reason},
            condition="#st = :running",
            condition_names={"#st": "status"},
            condition_values={":running": _RUNNING},
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise


def stop_copy(
    rows: Rows, s3: Any, *, bucket: str, ledger_row: Mapping[str, Any], reason: str
) -> str:
    """Stop one copy: mark it, abort its upload and prove it gone.

    Answers ``gone`` (the upload does not exist any more), ``pending`` (it may still exist:
    keep the row) or ``foreign`` (the object's key is unknown or does not hash to the
    ledger's file id: nothing is touched, and nothing can be proven).
    """
    copy_id = str(ledger_row["SK"])[len(COPY_PREFIX) :]
    if ledger_row.get("status") == _RUNNING:
        _stop_ledger_row(rows, copy_id, reason)
    upload_id = str(ledger_row.get("upload_id") or "")
    if not upload_id:
        return "gone"
    file_id = file_id_of_copy(copy_id)
    key = str((rows.file(file_id) or {}).get("key") or "")
    if not key or file_id_of(key) != file_id:
        logger.warning("Open copy has no key of this connector's form", extra={"copy": copy_id})
        return "foreign"
    return "gone" if abort_upload(s3, bucket, key, upload_id) else "pending"


def _needs_abort(ledger_row: Mapping[str, Any]) -> bool:
    """A running copy, or one an earlier call stopped without proving its upload gone."""
    return ledger_row.get("status") == _RUNNING or ledger_row.get("reason") == CLOSING_REASON


def run(
    rows: Rows,
    s3: Any,
    *,
    bucket: str,
    now: Callable[[], datetime],
    budget_seconds: float,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """One bounded ``cleanup`` call. Answers ``{"done", "phase", "removed", "aborted",
    "pending"}``; ``done`` is true only when nothing is left but the closing marker."""
    deadline = clock() + max(0.0, budget_seconds - _MARGIN)
    started = now()
    rows.update_stream({"closing_until": now_iso(started + CLOSING_FOR)})
    out: dict[str, Any] = {"done": False, "phase": "copies", "removed": 0, "aborted": 0}

    pending = _stop_copies(rows, s3, bucket, deadline, clock, out)
    out["pending"] = pending
    if pending is None or pending:
        return out  # out of time, or an upload is not proven gone: the next call goes on

    out["phase"] = "listings"
    if _listing_may_be_running(rows, started):
        return out

    for kind in SWEPT_PREFIXES:
        if kind == COPY_PREFIX:
            continue  # swept with the aborts above
        out["phase"] = kind.rstrip("#").lower()
        if not _sweep(rows, kind, deadline, clock, out):
            return out

    ended = now()
    rows.update_stream(
        {
            "closing_until": now_iso(ended + MARKER_FOR),
            "swept_at": now_iso(ended),
            "ttl": int((ended + MARKER_FOR).astimezone(UTC).timestamp()),
        }
    )
    out.update(done=True, phase="done")
    return out


def _stop_copies(
    rows: Rows,
    s3: Any,
    bucket: str,
    deadline: float,
    clock: Callable[[], float],
    out: dict[str, Any],
) -> int | None:
    """Abort every open copy and remove the ledger. Answers how many uploads are not proven
    gone, or ``None`` when time ran out first."""
    pending = 0
    removable: list[dict[str, str]] = []

    def flush() -> None:
        if removable:
            rows.delete_keys(removable)
            out["removed"] += len(removable)
            removable.clear()

    for row in rows.query(COPY_PREFIX):
        if clock() >= deadline:
            flush()
            return None
        if _needs_abort(row):
            outcome = stop_copy(rows, s3, bucket=bucket, ledger_row=row, reason=CLOSING_REASON)
            if outcome == "pending":
                pending += 1
                continue
            out["aborted"] += 1
        removable.append({"PK": row["PK"], "SK": row["SK"]})
        if len(removable) >= 100:
            flush()
    flush()
    return pending


def _listing_may_be_running(rows: Rows, started: datetime) -> bool:
    """A listing that saved its place in the last 90 seconds may still be running; it stops
    at its next page, because the connector is closing."""
    for job in rows.listings():
        updated = parse_time(job.get("updated_at"))
        if updated is not None and started - updated < LISTING_QUIET_AFTER:
            return True
    return False


def _sweep(
    rows: Rows,
    kind: str,
    deadline: float,
    clock: Callable[[], float],
    out: dict[str, Any],
) -> bool:
    """Remove every row of one kind, a page at a time. False when time ran out first."""
    while True:
        keys = rows.key_page(kind)
        if not keys:
            return True
        rows.delete_keys(keys)
        out["removed"] += len(keys)
        if clock() >= deadline:
            return False  # the next call finds the rest, or nothing
