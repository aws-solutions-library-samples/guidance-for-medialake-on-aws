"""Which engine runs a connector's sync, and what a worker reports while it runs one.

``POST /connectors/{id}/sync`` is one API for every connector type that declares the
``sync`` capability; what runs it follows from the declaration, never the type's name:

* the **batch engine** (``batch``) for the queue shape (S3): S3 Batch Operations lists
  the bucket and feeds the objects through the shared sync queue and consumer;
* the **worker engine** (``worker``) for the poll shape: the connector's own worker is
  asked ``{"action": "sync", "syncId", "sourceRef"?}`` and walks the remote system
  itself (a Box folder tree), reporting progress, failures and the end through
  ``POST /connectors/{id}/sync/{syncId}/report``.

Both write the same ``JOB#`` row and ``FAILED#`` rows in the sync job table and the same
``SYNC#`` history row, so history, progress and the failure list read one shape.

A worker sync has no S3 Batch job to poll, so the completion monitor ends it only when
its reports stop: a job with no report for :data:`WORKER_SYNC_STALE_AFTER` is failed and
its lock released. A first sync of a large tree may run for days; it reports as it goes.

Pure: no AWS.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

__all__ = [
    "BATCH",
    "DEFAULT_SYNC_MODE",
    "MAX_FAILURES_PER_REPORT",
    "REPORT_STATS",
    "RUNNING",
    "SYNC_MODES",
    "TERMINAL",
    "WORKER",
    "WORKER_SYNC_STALE_AFTER",
    "ReportInvalid",
    "SyncModeInvalid",
    "SyncReport",
    "history_stats_of",
    "parse_sync_mode",
    "worker_sync_action",
    "parse_report",
    "platform_schedules_sync",
    "sync_engine",
]

BATCH = "batch"
WORKER = "worker"

#: What a sync does. ``count`` lists the remote system and reports objects and bytes,
#: copying nothing; ``copy`` lists and copies what the catalog lacks. Both run on the
#: worker engine and report through the same route.
SYNC_MODES = ("count", "copy")
DEFAULT_SYNC_MODE = "copy"

RUNNING = "running"
#: How a worker ends a sync.
TERMINAL = frozenset({"completed", "failed"})

#: A worker sync with no report this long is failed by the completion monitor.
WORKER_SYNC_STALE_AFTER = timedelta(hours=6)

#: The ``JOB#`` stats a worker reports, under the batch engine's names.
REPORT_STATS = (
    "total_objects_scanned",
    "total_objects_to_process",
    "total_objects_processed",
    "objects_created",
    "objects_updated",
    "objects_skipped",
    "errors",
    "bytes_copied",
    #: Bytes the listing saw, copied or not: what a ``count`` reports besides its objects.
    "total_bytes_scanned",
)

#: Failures, and retried keys, per report: one ``batch_writer`` round of the rows.
MAX_FAILURES_PER_REPORT = 1000
_MAX_KEY_CHARS = 1024
_MAX_REASON_CHARS = 500
_MAX_MESSAGE_CHARS = 500


def sync_engine(declaration: Any) -> str | None:
    """The engine that runs the type's sync, or ``None`` when it declares no ``sync``."""
    if not declaration.supports("sync"):
        return None
    return WORKER if declaration.supports("poll") else BATCH


class SyncModeInvalid(ValueError):
    """A sync mode the API refuses."""


def parse_sync_mode(value: Any, declaration: Any) -> str:
    """The mode a ``POST /connectors/{id}/sync`` runs in, or :class:`SyncModeInvalid`.

    An absent mode is :data:`DEFAULT_SYNC_MODE`. ``copy`` is what every sync does. ``count``
    is answered by a worker, so it is allowed only for a type on the worker engine; the
    batch engine lists and feeds the bucket in one job and has no way to count alone.
    """
    if value is None:
        return DEFAULT_SYNC_MODE
    if not isinstance(value, str) or value not in SYNC_MODES:
        raise SyncModeInvalid(f"mode must be one of {list(SYNC_MODES)}")
    if value == "count" and sync_engine(declaration) != WORKER:
        raise SyncModeInvalid("mode count is answered by a connector's own worker")
    return value


def worker_sync_action(sync_id: str, mode: str, source_ref: str | None = None) -> dict[str, Any]:
    """The payload a worker is asked to sync with: ``{"action": "sync", "syncId", "mode"}``
    and the ``sourceRef`` when one source is synced."""
    if mode not in SYNC_MODES:
        raise SyncModeInvalid(f"mode must be one of {list(SYNC_MODES)}")
    payload: dict[str, Any] = {"action": "sync", "syncId": sync_id, "mode": mode}
    if source_ref:
        payload["sourceRef"] = source_ref
    return payload


class ReportInvalid(ValueError):
    """A worker's sync report the API refuses."""


@dataclass(frozen=True)
class SyncReport:
    status: str
    stats: dict[str, int]
    #: ``{key: reason}`` for objects that failed (first failure or a retry's).
    failures: dict[str, str]
    #: Keys a retry copied successfully: their failure rows go.
    succeeded: tuple[str, ...]
    message: str | None

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL


def _key(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_KEY_CHARS:
        raise ReportInvalid(f"{where} must be a key of 1 to {_MAX_KEY_CHARS} characters")
    return value


def parse_report(body: Any) -> SyncReport:
    """The report a worker sent, validated, or :class:`ReportInvalid`."""
    if not isinstance(body, Mapping):
        raise ReportInvalid("the report must be an object")
    status = body.get("status")
    if status != RUNNING and status not in TERMINAL:
        raise ReportInvalid(f"status must be one of {sorted({RUNNING, *TERMINAL})}")
    # ``None`` and absent mean empty; any other wrong type is refused, even an empty one.
    raw_stats = {} if body.get("stats") is None else body["stats"]
    if not isinstance(raw_stats, Mapping):
        raise ReportInvalid("stats must be an object")
    stats: dict[str, int] = {}
    for name, value in raw_stats.items():
        if name not in REPORT_STATS:
            raise ReportInvalid(f"unknown stat {name!r}")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ReportInvalid(f"stats.{name} must be a non-negative integer")
        stats[name] = value
    raw_failures = [] if body.get("failures") is None else body["failures"]
    raw_succeeded = [] if body.get("succeeded") is None else body["succeeded"]
    if not isinstance(raw_failures, list) or not isinstance(raw_succeeded, list):
        raise ReportInvalid("failures and succeeded must be lists")
    if len(raw_failures) + len(raw_succeeded) > MAX_FAILURES_PER_REPORT:
        raise ReportInvalid(
            f"at most {MAX_FAILURES_PER_REPORT} failures and succeeded keys per report"
        )
    failures: dict[str, str] = {}
    for index, item in enumerate(raw_failures):
        if not isinstance(item, Mapping):
            raise ReportInvalid(f"failures[{index}] must be an object")
        key = _key(item.get("key"), f"failures[{index}].key")
        reason = item.get("reason")
        if not isinstance(reason, str) or not reason:
            raise ReportInvalid(f"failures[{index}].reason must be a non-empty string")
        failures[key] = reason[:_MAX_REASON_CHARS]
    succeeded = tuple(_key(k, f"succeeded[{i}]") for i, k in enumerate(raw_succeeded))
    message = body.get("message")
    if message is not None and not isinstance(message, str):
        raise ReportInvalid("message must be a string")
    return SyncReport(
        status=status,
        stats=stats,
        failures=failures,
        succeeded=succeeded,
        message=message[:_MAX_MESSAGE_CHARS] if message else None,
    )


def history_stats_of(job_stats: Mapping[str, Any]) -> dict[str, int]:
    """A ``JOB#`` row's stats in the ``SYNC#`` history row's shape (as the batch
    engine's completion maps them)."""
    return {
        "objects_processed": int(job_stats.get("total_objects_processed", 0) or 0),
        "objects_created": int(job_stats.get("objects_created", 0) or 0),
        "objects_updated": int(job_stats.get("objects_updated", 0) or 0),
        "objects_skipped": int(job_stats.get("objects_skipped", 0) or 0),
        "objects_deleted": 0,
        "bytes_processed": int(job_stats.get("bytes_copied", 0) or 0),
        "errors": int(job_stats.get("errors", 0) or 0),
        **scanned_totals(job_stats),
    }


#: What a ``count`` reports and the web app reads from a history row, under the worker
#: report's own names (they stay snake_case on the wire).
SCANNED_TOTALS = ("total_objects_scanned", "total_bytes_scanned")


def scanned_totals(job_stats: Mapping[str, Any]) -> dict[str, int]:
    """The scanned totals a job row holds; a total the worker never reported is absent."""
    return {
        name: int(job_stats[name] or 0)
        for name in SCANNED_TOTALS
        # DynamoDB hands numbers back as ``Decimal``.
        if isinstance(job_stats.get(name), (int, float, Decimal))
        and not isinstance(job_stats[name], bool)
    }


def platform_schedules_sync(declaration: Any) -> bool:
    """Whether the platform's own scheduled sync (the batch engine's, a cron schedule) serves
    this type. A type whose worker runs its own sync (``poll`` and ``sync``) keeps its own
    schedule under the same setting name, so the platform schedules nothing for it."""
    declared = getattr(declaration, "declared", False) is True
    return not (declared and declaration.supports("poll") and declaration.supports("sync"))
